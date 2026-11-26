"""Command line. `python run.py --help` for the run options, `python run.py <command> --help`
for the others:

    run.py                      find events and deliver them (default)
    run.py doctor               check config, keys, which sources will run
    run.py sources              list every source that runs, per location
    run.py spheres              list the interest spheres you can pick
    run.py locations [CC]       list the cities the registry knows
    run.py probe URL            work out how a page can be read; prints a config snippet
    run.py add URL              add an event (or, with --as, a source) to my_sources.yaml
    run.py queries              print the web-search queries (for an AI agent to run)
    run.py reset [CITY]         send the "first look" for a location again next run
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import yaml

from .log import get_logger

log = get_logger("cli")

COMMANDS = ("doctor", "sources", "spheres", "locations", "probe", "add", "queries", "reset", "run")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv and argv[0] in COMMANDS else "run"
    if argv and argv[0] in COMMANDS:
        argv = argv[1:]
    return {
        "run": cmd_run, "doctor": cmd_doctor, "sources": cmd_sources, "spheres": cmd_spheres,
        "locations": cmd_locations, "probe": cmd_probe, "add": cmd_add, "queries": cmd_queries, "reset": cmd_reset,
    }[cmd](argv)


# ── run ─────────────────────────────────────────────────────────────────────
def cmd_run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="run.py", description="Find events and deliver them.")
    ap.add_argument("--dry-run", action="store_true", help="print the digest; send nothing, mark nothing")
    ap.add_argument("--all", action="store_true", help="include events already delivered")
    ap.add_argument("--first-look", "--overview", "--month", dest="first_look", action="store_true",
                    help="send the full overview of the horizon for every location, as on the first run")
    ap.add_argument("--horizon", type=int, help="days ahead to look (default: filters.horizon_days, 90)")
    ap.add_argument("--min-score", type=float, help="relevance threshold for this run")
    ap.add_argument("--no-verify", action="store_true", help="don't open event pages (fast, shallow)")
    ap.add_argument("--limit", type=int, help="max events in the digest")
    ap.add_argument("--only", nargs="+", metavar="COLLECTOR", help="run only these collectors")
    ap.add_argument("--no-mark", action="store_true", help="deliver, but don't remember what was delivered")
    args = ap.parse_args(argv)

    from .config import load_context
    from .delivery import digest as digest_mod
    from .delivery import files, plugins
    from .pipeline import run as run_pipeline
    from .store import Store

    ctx = load_context()
    if args.horizon:
        ctx.raw.setdefault("filters", {})["horizon_days"] = args.horizon

    result = run_pipeline(
        ctx,
        force_first_look=args.first_look,
        suppress_seen=not args.all,
        verify=False if args.no_verify else None,
        min_score=args.min_score,
        only_collectors=args.only,
    )
    log.info("sources=%s considered=%d dropped=%s -> %d on-profile (first look: %s)",
             result.by_source, result.considered, result.dropped, len(result.to_send), sorted(result.first_look) or "-")

    digest = digest_mod.build(ctx, result.to_send, result.first_look, limit=args.limit)
    files_on = (ctx.get("delivery.files") or {}).get("enabled", True)
    if args.dry_run:
        print(files.render_markdown(ctx, digest))
    if files_on:
        log.info("wrote %s", files.write_latest(ctx, digest))

    # local delivery plugins (plugins/*.py - a chat bot, e-mail, ...). Nothing
    # to deliver: plugins still run, so they can decide whether to say so.
    results = plugins.deliver_all(ctx, digest, dry_run=args.dry_run)
    if args.dry_run or args.no_mark:
        return 0
    failed = [n for n, r in results.items() if r is False]
    delivered = any(r is True for r in results.values())
    if failed and digest.events:
        log.error("delivery failed (%s) - nothing marked as sent, the next run tries again", ", ".join(failed))
        return 1
    if not delivered and not files_on:
        log.warning("no delivery configured (no plugin delivered, files off) - nothing marked as sent")
        return 0

    with Store(ctx.db_path) as store:
        shown = digest.events
        shown_ids = {e.uid for e in shown}
        store.mark_sent(shown)
        # first look: events beyond the overview's cap are counted as delivered too
        # (they are in output/upcoming.md and events.ics) - otherwise they would
        # trickle in later as "new"
        rest = [e for e in result.to_send if e.location in result.first_look and e.uid not in shown_ids]
        store.mark_sent(rest)
        store.mark_bootstrapped(result.first_look)
    if files_on:
        files.write_upcoming(ctx)
    log.info("marked %d events as delivered (via %s)", len(digest.events),
             ", ".join([n for n, r in results.items() if r] + (["files"] if files_on else [])))
    return 0


# ── doctor / sources / spheres / locations ──────────────────────────────────
def cmd_doctor(argv: list[str]) -> int:
    import os

    from .collectors.web_search import WebSearchCollector
    from .config import load_context

    ctx = load_context()
    print(f"config:      {ctx.path}")
    print(f"state:       {ctx.db_path}")
    print(f"locations:   " + ", ".join(f"{l.city} ({l.id}{'' if l.lat is not None else ', NO lat/lon'})" for l in ctx.locations))
    print(f"spheres:     {', '.join(s.id for s in ctx.spheres) or '(none - profile only)'}")
    print(f"keywords:    {len(ctx.interests)} in {len(set(g for _, _, g in ctx.interests))} groups")
    print(f"horizon:     {ctx.horizon_days} days · max price {ctx.get('filters.max_price', 30)} {ctx.base_currency} · languages {sorted(ctx.languages)}")
    print(f"collectors:  {', '.join(ctx.enabled)}")
    backend = WebSearchCollector(ctx).backend()
    print(f"web search:  {backend or 'off (no BRAVE_API_KEY / GOOGLE_API_KEY+GOOGLE_CSE_ID / SERPER_API_KEY / SEARXNG_URL)'}")
    from .delivery import plugins

    found = plugins.discover()
    on = plugins.enabled(ctx)
    print(f"plugins:     {', '.join(f'{n}' + ('' if n in on else ' (disabled)') for n in found) or 'none (plugins/*.py - see docs/telegram-bot.md)'}")
    print(f"files:       {ctx.output_dir if (ctx.get('delivery.files') or {}).get('enabled', True) else 'off'}")
    from .store import Store

    with Store(ctx.db_path) as store:
        for l in ctx.locations:
            print(f"  {l.id:<22} {'updates only' if store.bootstrapped(l.id) else 'FIRST LOOK on next run'}")
    return 0


def cmd_sources(argv: list[str]) -> int:
    from .config import load_context

    ctx = load_context()
    for name in ctx.enabled:
        items = ctx.items.get(name) or []
        terms = ctx.search.get(name) or []
        line = f"■ {name}"
        if terms:
            line += f"  search: {', '.join(terms[:12])}{' …' if len(terms) > 12 else ''}"
        print(line)
        for it in items:
            label = it.get("name") or it.get("calendar") or it.get("group") or it.get("url") or it.get("api") or it.get("portal")
            print(f"    - {label}  [{it.get('_location') or 'all'} · {it.get('_from', 'platform')}]")
    off = [n for n in ctx.options if n not in ctx.enabled]
    print(f"\nnot running: {', '.join(off)}")
    return 0


def cmd_spheres(argv: list[str]) -> int:
    from .registry import list_spheres

    for sid, sp in list_spheres().items():
        if sp.internal:
            continue
        n = sum(len(g.get("keywords") or []) for g in sp.groups.values())
        print(f"{sid:<16} {sp.label}  ({n} keywords) - {sp.description}")
    return 0


def cmd_locations(argv: list[str]) -> int:
    from .registry import list_countries

    want = argv[0].upper() if argv else ""
    for code, c in list_countries().items():
        if want and code != want:
            continue
        cities = c.get("cities") or []
        local = sum(len(ci.get("sources") or []) for ci in cities) + len(c.get("sources") or [])
        print(f"{code} {c.get('name')}: {', '.join(ci['name'] for ci in cities)}  [{local} local sources]")
    return 0


# ── probe / add ─────────────────────────────────────────────────────────────
def probe(url: str) -> tuple[str, dict, str]:
    """(collector, config entry, explanation) for a URL."""
    from .collectors._jsonld import as_type, iter_jsonld
    from .collectors.base import http_client
    from .details import fetch_info

    p = urlparse(url)
    host = p.netloc.lower()
    origin = f"{p.scheme}://{p.netloc}"
    now = datetime.now(timezone.utc)
    with http_client(20.0) as c:
        if "linkedin.com" in host:
            return "event_urls", {"collector": "event_urls", "url": url, "title": "…", "date": "YYYY-MM-DD HH:MM"}, \
                "LinkedIn pages need a login, so the finder can't read them: give title and date yourself."
        if host.endswith("meetup.com"):
            parts = [x for x in p.path.split("/") if x]
            if len(parts) >= 3 and parts[1] == "events":
                return "event_urls", {"collector": "event_urls", "url": url}, "a Meetup event"
            if parts:
                return "meetup", {"collector": "meetup", "group": parts[0], "boost": 1.5}, "a Meetup group: every upcoming event of it"
        if host in ("lu.ma", "luma.com", "www.luma.com"):
            info = fetch_info(c, url, now)
            if info and info.title:
                return "event_urls", {"collector": "event_urls", "url": url}, f"a lu.ma event: {info.title}"
            slug = p.path.strip("/")
            return "luma", {"collector": "luma", "calendar": slug, "boost": 1.5}, "a lu.ma calendar (add filter_city: true if it is global)"
        try:
            r = c.get(url)
        except Exception as exc:  # noqa: BLE001
            return "", {}, f"could not load: {exc}"
        ctype = r.headers.get("content-type", "")
        if "calendar" in ctype or url.endswith(".ics") or r.text.lstrip().startswith("BEGIN:VCALENDAR"):
            return "ics", {"collector": "ics", "name": host, "url": url}, "an iCalendar feed"
        try:
            t = c.get(f"{origin}/wp-json/tribe/events/v1/events?per_page=1")
            if t.status_code == 200 and "events" in t.json():
                return "wp_events", {"collector": "wp_events", "name": host, "url": origin}, "a WordPress site with The Events Calendar API"
        except Exception:  # noqa: BLE001
            pass
        try:
            b = c.get(f"{origin}/api/event/?status=Live&page_size=1")
            if b.status_code == 200 and "results" in b.json():
                return "bevy", {"collector": "bevy", "name": host, "url": origin}, "a Bevy community site (events filtered to your cities)"
        except Exception:  # noqa: BLE001
            pass
        events = [o for o in iter_jsonld(r.text) if as_type(o, "Event")]
        if len(events) == 1:
            return "event_urls", {"collector": "event_urls", "url": url}, f"one event with structured data: {events[0].get('name')}"
        if len(events) > 1:
            return "jsonld_pages", {"collector": "jsonld_pages", "name": host, "url": url}, f"a listing page with {len(events)} structured events"
        # links to event pages on the same site?
        links = sorted(set(re.findall(rf"https?://{re.escape(p.netloc)}/[^\s\"'<>#?]*event[^\s\"'<>#?]*/?[\w\-]+/?", r.text, re.I)))
        links = [l for l in links if l.rstrip("/") != url.rstrip("/")]
        if len(links) >= 2:
            sample = links[0]
            try:
                ok = any(as_type(o, "Event") for o in iter_jsonld(c.get(sample).text))
            except Exception:  # noqa: BLE001
                ok = False
            if ok:
                prefix = re.match(r"(https?://[^/]+/(?:[^/]+/)*?[^/]*event[^/]*/)", sample, re.I)
                rx = re.escape(prefix.group(1)) + r"[\w\-/]+" if prefix else re.escape(sample)
                return "linked_pages", {"collector": "linked_pages", "name": host, "url": url, "link_regex": rx}, \
                    f"a list page whose {len(links)} event links carry structured data"
        return "", {}, "no machine-readable events found. Add single events with title + date via `add`, or ask for a collector."


def cmd_probe(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="run.py probe")
    ap.add_argument("url")
    args = ap.parse_args(argv)
    coll, entry, why = probe(args.url)
    print(f"→ {why}")
    if entry:
        print("\nAdd to config.yaml under sources.add (or: run.py add URL" + (f" --as {coll}" if coll != "event_urls" else "") + "):\n")
        print(yaml.safe_dump([entry], allow_unicode=True, sort_keys=False).rstrip())
    return 0 if entry else 1


def cmd_add(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="run.py add", description="Append an event or a source to my_sources.yaml.")
    ap.add_argument("url")
    ap.add_argument("--as", dest="collector", help="add as a source of this collector (default: detect)")
    ap.add_argument("--location", help="which of your locations it belongs to")
    ap.add_argument("--title")
    ap.add_argument("--date", help="'YYYY-MM-DD HH:MM' (needed for pages the finder can't read, e.g. LinkedIn)")
    ap.add_argument("--venue")
    ap.add_argument("--price", help="'free' or a number")
    ap.add_argument("--topic", help="sphere id, e.g. marketing")
    ap.add_argument("--boost", type=float)
    ap.add_argument("--note", help="why it was added (kept in the file)")
    args = ap.parse_args(argv)

    from .config import MY_SOURCES

    if args.collector:
        coll, entry, _why = probe(args.url)
        if coll != args.collector or not entry:      # probe saw it differently: trust the user
            entry = {"collector": args.collector, "url": args.url}
            coll = args.collector
    else:
        coll, entry, why = probe(args.url)
        if not entry:
            if not (args.title and args.date):
                print(f"✗ {why}\n  Pass --title and --date to add it as a hand-picked event.")
                return 1
            coll, entry = "event_urls", {"collector": "event_urls", "url": args.url}
        print(f"→ {coll}: {why if entry else ''}")
    for k in ("location", "title", "date", "venue", "price", "topic", "boost", "note"):
        v = getattr(args, k)
        if v is not None:
            entry[k] = v
    if entry.get("title") == "…":
        if not args.title or not args.date:
            print("✗ this page can't be read automatically: pass --title and --date")
            return 1

    data = yaml.safe_load(MY_SOURCES.read_text(encoding="utf-8")) if MY_SOURCES.exists() else None
    data = data or {"sources": []}
    existing = {(s.get("collector"), s.get("url") or s.get("calendar") or s.get("group")) for s in data["sources"]}
    key = (entry.get("collector"), entry.get("url") or entry.get("calendar") or entry.get("group"))
    if key in existing:
        print("already in my_sources.yaml")
        return 0
    entry["added"] = datetime.now(timezone.utc).date().isoformat()
    data["sources"].append(entry)
    header = "# Added by `run.py add` (you or an AI agent). Same format as sources.add in config.yaml.\n"
    MY_SOURCES.write_text(header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    print(f"✓ added to {MY_SOURCES.name}: {json.dumps(entry, ensure_ascii=False)}")
    return 0


# ── queries / reset ─────────────────────────────────────────────────────────
def cmd_queries(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="run.py queries", description="Web-search queries for your locations and spheres.")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--all", action="store_true", help="every query, not just today's rotating slice")
    args = ap.parse_args(argv)
    from .collectors.web_search import LINKEDIN_TEMPLATES, DEFAULT_TEMPLATES, WebSearchCollector, build_queries
    from .config import load_context

    ctx = load_context()
    ws = WebSearchCollector(ctx)
    qs = build_queries(ctx, ws.search, ws.opts.get("templates") or DEFAULT_TEMPLATES,
                       ws.opts.get("linkedin_templates") or LINKEDIN_TEMPLATES) if args.all else ws.queries()
    if args.json:
        print(json.dumps([{"query": q, "location": l} for q, l in qs], ensure_ascii=False, indent=1))
    else:
        for q, l in qs:
            print(f"{l}\t{q}")
    return 0


def cmd_reset(argv: list[str]) -> int:
    from .config import load_context
    from .registry import slugify
    from .store import Store

    ctx = load_context()
    want = {slugify(a) for a in argv}
    with Store(ctx.db_path) as store:
        for loc in ctx.locations:
            if not want or loc.id in want or slugify(loc.city) in want:
                store.reset_location(loc.id)
                print(f"{loc.id}: first look again on the next run")
    return 0
