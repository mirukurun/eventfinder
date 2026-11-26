"""Turn a pipeline Result into a digest: a list of sections, each a heading and
its events. Renderers (files.py, your plugins/*.py) only format it.

  first look (per new location):  ⭐ Top N, then the rest by month / week
  updates:                         🆕 new events, one section per topic
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..config import Context
from ..models import Event
from ..normalize import local_tz

_FAR_FUTURE = datetime(2999, 1, 1, tzinfo=timezone.utc)
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


@dataclass
class Section:
    heading: str
    events: list[Event]
    level: int = 2            # 1 = part heading (a location's first look), 2 = section


@dataclass
class Digest:
    title: str
    subtitle: str
    sections: list[Section] = field(default_factory=list)
    multi_location: bool = False

    @property
    def events(self) -> list[Event]:
        return [ev for s in self.sections for ev in s.events]


def when(ev: Event, ctx: Context) -> str:
    if not ev.start:
        return "date TBA"
    loc = ctx.location(ev.location)
    local = ev.start.astimezone(local_tz(loc.timezone)) if loc else ev.start.astimezone()
    day = f"{WEEKDAYS[local.weekday()]} {local.day} {local:%b}"
    return f"{day}, {local:%H:%M}" if ev.time_known else day


def access(ev: Event) -> str:
    """One short phrase on whether you can actually get in."""
    left = ev.spots_left
    if ev.availability == "open":
        if left is not None and left <= 10:
            return f"⚡ only {left} spots left"
        return "✅ registration open"
    if ev.availability == "approval":
        return "📝 apply (host approves)"
    if ev.availability == "waitlist":
        return "⏳ waitlist"
    if ev.source == "linkedin":
        return "🔗 LinkedIn (log in to register)"
    return ""


def _top_per_topic(events: list[Event], per_topic: int) -> list[Event]:
    """`events` arrive best-first; keep the first `per_topic` of each topic."""
    seen: dict[str, int] = {}
    out = []
    for ev in events:
        if seen.get(ev.topic, 0) >= per_topic:
            continue
        seen[ev.topic] = seen.get(ev.topic, 0) + 1
        out.append(ev)
    return out


def _month_sections(events: list[Event], ctx: Context, now: datetime) -> list[Section]:
    """Soon-ish events by week, later ones by month."""
    buckets: dict[tuple[int, str], list[Event]] = {}
    for ev in events:
        if not ev.start:
            key = (999, "🗓 Date TBA")
        else:
            days = (ev.start.date() - now.date()).days
            if days < 7:
                key = (0, "📍 This week")
            elif days < 14:
                key = (1, "📅 Next week")
            else:
                key = (10 + ev.start.year * 12 + ev.start.month, f"🗓 {ev.start:%B %Y}")
        buckets.setdefault(key, []).append(ev)
    return [
        Section(heading=label, events=sorted(evs, key=lambda e: e.start or _FAR_FUTURE))
        for (_, label), evs in sorted(buckets.items())
    ]


def build(ctx: Context, events: list[Event], first_look: set[str], *, limit: int | None = None) -> Digest:
    now = datetime.now(timezone.utc)
    multi = len(ctx.locations) > 1
    first_cfg = ctx.get("first_look") or {}
    upd_cfg = ctx.get("updates") or {}
    top_n = int(first_cfg.get("top", 20))
    first_max = int(first_cfg.get("max_events", 150))
    per_topic = int(upd_cfg.get("max_per_topic", 8))
    upd_max = int(upd_cfg.get("max_events", 60))

    sections: list[Section] = []
    new_locs = [l for l in ctx.locations if l.id in first_look]
    for loc in new_locs:
        evs = [e for e in events if e.location == loc.id][: limit or first_max]
        if not evs:
            continue
        top = evs[:top_n]
        top_ids = {e.uid for e in top}
        rest = [e for e in evs if e.uid not in top_ids]
        sections.append(Section(
            heading=f"🗓 First look · {loc.city} · next {ctx.horizon_days} days · {len(evs)} events",
            events=[], level=1,
        ))
        sections.append(Section(heading=f"⭐ Top {len(top)} picks", events=top))
        sections.extend(_month_sections(rest, ctx, now))

    updates = [e for e in events if e.location not in first_look]
    updates = _top_per_topic(updates, per_topic)[: limit or upd_max]
    if updates:
        if new_locs:
            sections.append(Section(heading="🆕 New elsewhere", events=[], level=1))
        by_topic: dict[str, list[Event]] = {}
        for ev in updates:
            by_topic.setdefault(ev.topic, []).append(ev)
        order = [t for t in ctx.topic_order if t in by_topic] + [t for t in by_topic if t not in ctx.topic_order and t] + ([""] if "" in by_topic else [])
        for topic in order:
            sections.append(Section(heading=ctx.sphere_label(topic), events=by_topic[topic]))

    cities = " · ".join(l.city for l in ctx.locations)
    today = now.astimezone(local_tz(ctx.locations[0].timezone)).strftime("%a %d %b")
    n_new = len(updates)
    n_first = sum(len(s.events) for s in sections) - n_new
    bits = []
    if n_first:
        bits.append(f"{n_first} in your first look")
    if n_new:
        bits.append(f"{n_new} new")
    return Digest(
        title=f"🎟 Events · {cities}",
        subtitle=f"{today} · " + (", ".join(bits) if bits else "nothing new"),
        sections=sections,
        multi_location=multi,
    )
