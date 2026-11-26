"""File outputs, for people and for AI agents:

  output/latest.md     this run's digest
  output/upcoming.md   every delivered event that is still ahead
  output/events.ics    the same as a calendar (import / subscribe to the file)
  output/events.json   the same, machine-readable
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from icalendar import Calendar
from icalendar import Event as VEvent

from ..config import Context
from ..log import get_logger
from ..normalize import parse_dt
from ..store import Store
from .digest import Digest, access, when

log = get_logger("delivery.files")


def _md_event(ev, n: int, ctx: Context, multi: bool) -> str:
    loc = ctx.location(ev.location)
    bits = [when(ev, ctx), ev.price_label]
    if multi and loc:
        bits.append(loc.city)
    if ev.venue and not (loc and ev.venue.strip().lower() == loc.city.lower()):
        bits.append(ev.venue[:80])
    meta = " · ".join(b for b in (access(ev), ev.organizer[:50] if ev.organizer else "", f"🔁 +{ev.more_dates} dates" if ev.more_dates else "") if b)
    lines = [f"{n}. **[{ev.title}]({ev.url})**", f"   {' · '.join(bits)}"]
    if meta:
        lines.append(f"   {meta}")
    if ev.matched_keywords:
        lines.append(f"   _{', '.join(ev.matched_keywords[:5])}_ · score {ev.score}")
    return "\n".join(lines)


def render_markdown(ctx: Context, digest: Digest) -> str:
    parts = [f"# {digest.title}", f"_{digest.subtitle}_", ""]
    for sec in digest.sections:
        parts.append(f"{'#' * (sec.level + 1)} {sec.heading}")
        parts.append("")
        parts += [_md_event(ev, n, ctx, digest.multi_location) for n, ev in enumerate(sec.events, start=1)]
        parts.append("")
    if not digest.events:
        parts.append("Nothing new.")
    return "\n".join(parts)


def write_latest(ctx: Context, digest: Digest) -> Path:
    out = ctx.output_dir / "latest.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(ctx, digest), encoding="utf-8")
    return out


def write_upcoming(ctx: Context) -> list[Path]:
    with Store(ctx.db_path) as store:
        rows = store.upcoming_sent([l.id for l in ctx.locations])
    d = ctx.output_dir
    d.mkdir(parents=True, exist_ok=True)

    # JSON
    (d / "events.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    # Markdown, by month
    lines = [f"# Upcoming events · {' · '.join(l.city for l in ctx.locations)}", ""]
    month = ""
    for r in rows:
        start = parse_dt(r["start"])
        m = start.strftime("%B %Y") if start else "Date TBA"
        if m != month:
            lines += ["", f"## {m}", ""]
            month = m
        loc = ctx.location(r["location"] or "")
        day = start.strftime("%a %d %b %H:%M") if start else ""
        where = " · ".join(x for x in (loc.city if loc and len(ctx.locations) > 1 else "", r["venue"] or "") if x)
        lines.append(f"- {day} — **[{r['title']}]({r['url']})** · {r['price_label'] or ''}" + (f" · {where}" if where else ""))
    (d / "upcoming.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ICS
    cal = Calendar()
    cal.add("prodid", "-//eventfinder//EN")
    cal.add("version", "2.0")
    cal.add("x-wr-calname", "Event finder")
    for r in rows:
        start = parse_dt(r["start"])
        if not start:
            continue
        ve = VEvent()
        ve.add("uid", f"{r['uid']}@eventfinder")
        ve.add("summary", r["title"])
        ve.add("dtstart", start)
        ve.add("dtend", parse_dt(r["end"]) or start + timedelta(hours=2))
        ve.add("dtstamp", datetime.now(timezone.utc))
        if r["venue"]:
            ve.add("location", r["venue"])
        if r["url"]:
            ve.add("url", r["url"])
        ve.add("description", " · ".join(x for x in (r["price_label"], r["organizer"], r["keywords"], r["url"]) if x))
        cal.add_component(ve)
    (d / "events.ics").write_bytes(cal.to_ical())
    return [d / "events.json", d / "upcoming.md", d / "events.ics"]
