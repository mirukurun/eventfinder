"""collect -> locate -> enrich -> dedupe -> cheap filters -> skip already sent ->
read event pages -> filters + relevance -> drop closed -> collapse series.

Each location is in one of two modes:
  * first look  - the location was never delivered before (new install, or a city
                  you just added): every on-profile event in the whole horizon
                  (default 90 days) is sent once, as an overview
  * updates     - afterwards: only events not delivered before
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .collectors import REGISTRY
from .config import Context
from .details import fetch_details
from .log import get_logger
from .models import Event, _slug
from .normalize import detect_language, enrich, within_horizon
from .registry import registry_city_pattern
from .score import KeywordScorer
from .store import Store
from .verify import open_only

log = get_logger("pipeline")

_FAR_FUTURE = datetime(2999, 1, 1, tzinfo=timezone.utc)


@dataclass
class Result:
    to_send: list[Event]
    considered: int
    by_source: dict[str, int]
    dropped: dict[str, int]
    first_look: set[str] = field(default_factory=set)     # location ids in first-look mode


def collect(ctx: Context, only: list[str] | None = None) -> tuple[list[Event], dict[str, int]]:
    """Run every enabled collector (in parallel - they hit different sites)."""
    names = [n for n in ctx.enabled if not only or n in only]
    by_source: dict[str, int] = {}

    def run_one(name: str) -> tuple[str, list[Event]]:
        cls = REGISTRY.get(name)
        if not cls:
            log.warning("unknown collector %r", name)
            return name, []
        events = cls(ctx).safe_collect()
        for ev in events:
            ev.collector = name
        return name, events

    raw: list[Event] = []
    with ThreadPoolExecutor(max_workers=int(ctx.get("collector_workers", 4))) as pool:
        for name, events in pool.map(run_one, names):
            by_source[name] = len(events)
            raw.extend(events)
    return raw, by_source


def run(ctx: Context, *, force_first_look: bool = False, suppress_seen: bool = True, verify: bool | None = None,
        min_score: float | None = None, only_collectors: list[str] | None = None) -> Result:
    f = lambda k, d: ctx.get(f"filters.{k}", d)
    horizon = ctx.horizon_days
    langs = ctx.languages
    max_price = float(f("max_price", 30))
    allow_unknown = bool(f("allow_unknown_price", True))
    exclude_online = bool(f("exclude_online", True))
    verify = bool(f("verify_registration", True)) if verify is None else verify
    min_score = float(ctx.get("interests.min_score", 3.5)) if min_score is None else min_score
    workers = int(ctx.get("fetch_workers", 6))
    base_scores = {n: float((ctx.options.get(n) or {}).get("base_score", 0.0)) for n in ctx.options}

    store = Store(ctx.db_path)
    first_look = {loc.id for loc in ctx.locations if force_first_look or not store.bootstrapped(loc.id)}

    # 1. collect, 2. place every event in one of your locations
    raw, by_source = collect(ctx, only_collectors)
    default_loc = ctx.locations[0].id if len(ctx.locations) == 1 else ""
    elsewhere = registry_city_pattern()
    for ev in raw:
        if not ev.location:
            hit = ctx.locate(ev.venue, ev.organizer)
            ev.location = hit.id if hit else default_loc
        _check_city(ctx, ev, elsewhere)
        enrich(ev, ctx)

    # 3. dedupe (keep the higher-quality record: has price, longer description)
    merged: dict[str, Event] = {}
    for ev in raw:
        cur = merged.get(ev.uid)
        if cur is None:
            merged[ev.uid] = ev
            continue
        best, other = (ev, cur) if _quality(ev) > _quality(cur) else (cur, ev)
        # the loser may know something the winner doesn't
        best.boost = max(best.boost, other.boost)
        best.organizer = best.organizer or other.organizer
        best.topic_hint = best.topic_hint or other.topic_hint
        best.location = best.location or other.location
        if best.in_person is None:
            best.in_person = other.in_person
        if best.availability == "unknown":
            best.availability = other.availability
        merged[ev.uid] = best
    events = list(merged.values())
    considered = len(events)

    # 4a. cheap filters - no network needed
    scorer = KeywordScorer(ctx.interests, ctx.topics)
    dropped = {"horizon": 0, "no_location": 0, "online": 0, "language": 0, "price": 0, "score": 0,
               "registration": 0, "already_sent": 0}
    cands: list[Event] = []
    for ev in events:
        if not within_horizon(ev, horizon):
            dropped["horizon"] += 1
        elif not ev.location:
            dropped["no_location"] += 1
        elif exclude_online and _is_online(ev):
            dropped["online"] += 1
        elif scorer.score(ev)[0] < 0:
            dropped["score"] += 1
        elif suppress_seen and store.already_sent(ev.uid):
            dropped["already_sent"] += 1      # nothing to do: it was delivered before
        elif ev.availability in ("full", "closed", "cancelled", "started") or (ev.availability == "waitlist" and _drop_waitlist(ctx)):
            dropped["registration"] += 1      # the listing already says you can't get in
        else:
            cands.append(ev)

    # 4b. read each event's own page (cached): full description, in-person vs
    # online, real price, registration state. Listings that already carry a long
    # description (Eventbrite, city open data) wait for the shortlist.
    if verify:
        fetch_details([e for e in cands if len(e.description) < 300], ctx, store, workers=workers)
        for ev in cands:
            if ev.details_fetched:
                ev.language = detect_language(ev.title, ev.description) or ev.language

    # 4c. filters + relevance, now on complete data
    company_boost = float(ctx.get("company_boost", 1.5))
    companies = _company_patterns(ctx.get("companies") or [])
    kept: list[Event] = []
    for ev in cands:
        ev.host_company = _host_company(ev, companies)
        if exclude_online and (ev.in_person is False or _is_online(ev)):
            dropped["online"] += 1
            continue
        if ev.language and langs and ev.language not in langs:
            dropped["language"] += 1
            continue
        if not _price_ok(ev, max_price, allow_unknown):
            dropped["price"] += 1
            continue
        kw_score, ev.matched_keywords, ev.topic = scorer.score(ev)
        ev.topic = ev.topic or ev.topic_hint
        ev.score = round(kw_score + base_scores.get(ev.collector, 0.0) + ev.boost, 2)
        if ev.host_company and kw_score > 0:
            ev.score = round(ev.score + company_boost, 2)
        # a source boost can't rescue an event the profile actively excludes
        if kw_score < 0 or ev.score < min_score:
            dropped["score"] += 1
            continue
        kept.append(ev)

    # 4d. shortlist: read pages not read yet, re-read cached ones fresh (the
    # registration state may have changed), then drop what you can't get into
    if verify:
        for ev in kept:
            if ev.details_cached:
                ev.details_fetched = False
        fetch_details(kept, ctx, store, workers=workers, use_cache=False)
        kept, closed = open_only(kept, keep_waitlist=not _drop_waitlist(ctx))
        dropped["registration"] += sum(closed.values())
        if closed:
            log.info("not joinable: %s", closed)
        if exclude_online:
            kept = [ev for ev in kept if ev.in_person is not False]

    # 4e. a weekly meetup shouldn't fill the digest with copies of itself
    kept = _collapse_series(kept)
    store.record_seen(kept)
    store.close()

    kept.sort(key=lambda e: (-e.score, e.start or _FAR_FUTURE))
    return Result(to_send=kept, considered=considered, by_source=by_source, dropped=dropped, first_look=first_look)


def _check_city(ctx: Context, ev: Event, elsewhere) -> None:
    """Aggregators and keyword searches pad results with other cities' events.
    If the address names one of your other cities, move the event there; if it
    names a city you didn't configure, unset its location (dropped later)."""
    if not ev.venue or not ev.location:
        return
    loc = ctx.location(ev.location)
    if loc and loc.matches(ev.venue):
        return
    other = ctx.locate(ev.venue)
    if other:
        ev.location = other.id
    elif elsewhere is not None and elsewhere.search(ev.venue):
        ev.location = ""


def _drop_waitlist(ctx: Context) -> bool:
    return not bool(ctx.get("filters.keep_waitlist", False))


_ONLINE_MARKERS = ("online", "webinar", "virtual", "livestream", "live stream", "zoom", "på nätet", "distans", "en ligne", "digital event")


def _is_online(ev: Event) -> bool:
    hay = f"{ev.venue} {ev.title}".lower()
    return any(m in hay for m in _ONLINE_MARKERS)


def _company_patterns(names: list[str]) -> list[tuple[str, re.Pattern, re.Pattern]]:
    """For each company: (name, a pattern for where it names itself - organizer,
    venue, title - and a stricter one for description cues like 'hosted by X')."""
    out = []
    for name in names:
        esc = re.escape(str(name))
        bare = re.compile(rf"(?<!\w){esc}(?!\w)")                      # case-sensitive on purpose
        cue = re.compile(
            rf"(?:hosted (?:by|at)|presented by|welcome to|join us at|visit us at|at|@)\s+(?:the\s+)?{esc}(?:['’]s)?\b"
            rf"|(?<!\w){esc}(?:['’]s)?\s+(?:office|offices|hq|headquarters|campus)\b",
            re.IGNORECASE,
        )
        out.append((str(name), bare, cue))
    return out


def _host_company(ev: Event, patterns: list[tuple[str, re.Pattern, re.Pattern]]) -> str:
    named = f"{ev.organizer} | {ev.venue} | {ev.title}"
    for name, bare, _ in patterns:
        if bare.search(named):
            return name
    for name, _, cue in patterns:
        if cue.search(ev.description[:1500]):
            return name
    return ""


def _collapse_series(events: list[Event]) -> list[Event]:
    """Keep only the next date of events that repeat under the same title and
    organizer; the rest are counted in `more_dates`."""
    by_key: dict[tuple[str, str, str], list[Event]] = {}
    for ev in events:
        key = (_slug(ev.title), ev.organizer.lower(), ev.location)
        by_key.setdefault(key, []).append(ev)
    out: list[Event] = []
    for group in by_key.values():
        group.sort(key=lambda e: e.start or _FAR_FUTURE)
        head = group[0]
        head.more_dates = len(group) - 1
        # later dates count as delivered together with the first one, so a weekly
        # meetup doesn't come back as "new" every week
        head.folded_uids = [e.uid for e in group[1:]]
        out.append(head)
    return out


def _quality(ev: Event) -> tuple:
    return (ev.price is not None, ev.availability != "unknown", len(ev.description), bool(ev.start), bool(ev.venue))


def _price_ok(ev: Event, max_price: float, allow_unknown: bool) -> bool:
    if ev.is_free or ev.price == 0:
        return True
    if ev.price is None:
        return allow_unknown
    return ev.price <= max_price
