from __future__ import annotations

from datetime import datetime, timezone

from ..models import Event
from ..normalize import has_clock_time, parse_dt
from .base import Collector, register


@register
class EventUrlsCollector(Collector):
    """Hand-picked events: paste a URL and the finder does the rest. Also what
    `run.py add <url>` and AI agents append to (see AGENTS.md).

    For lu.ma, Meetup, Eventbrite and any page with schema.org JSON-LD the title,
    date, venue, price and registration status are read from the page itself. For
    pages that carry no structured data (company microsites, association
    calendars) give `title` and `date` yourself.

        sources:
          add:
            - { collector: event_urls, url: "https://luma.com/5jtaikcx" }
            - { collector: event_urls, url: "https://example.com/e", title: "Brand breakfast",
                date: "2026-10-14 08:30", venue: "Sergelkonferensen", price: free, location: Stockholm }

    Curated entries get `boost` (option, default 4.0) so they clear min_score.
    """

    name = "event_urls"

    def collect(self) -> list[Event]:
        from ..details import fetch_info  # lazy: details imports this package

        now = datetime.now(timezone.utc)
        default_boost = float(self.opts.get("boost", 4.0))
        out: list[Event] = []
        with self.client() as client:
            for spec in self.items:
                url = str(spec.get("url") or "")
                if not url:
                    continue
                try:
                    info = fetch_info(client, url, now)
                except Exception as exc:  # noqa: BLE001
                    self.log.debug("%s: %s", url, exc)
                    info = None
                title = str(spec.get("title") or (info.title if info else "")).strip()
                start = parse_dt(spec["date"]) if spec.get("date") else (info.start if info else None)
                if not title or not start:
                    self.log.warning("%s: couldn't read a title/date - add `title:` and `date:` to the entry", url)
                    continue
                price = str(spec.get("price", "")).strip().lower()
                free = price in ("free", "gratis", "0")
                loc = self.item_location(spec) or self.ctx.locate(str(spec.get("venue") or ""), info.venue if info else "")
                ev = Event(
                    title=title,
                    url=url,
                    source=self.name,
                    start=start,
                    end=info.end if info else None,
                    time_known=has_clock_time(spec.get("date")) if spec.get("date") else bool(info and info.start),
                    venue=str(spec.get("venue") or (info.venue if info else "")),
                    description=str(spec.get("note") or "") + " " + (info.description[:1500] if info else ""),
                    raw_price=(0.0, "") if free else ((float(price), str(spec.get("currency") or "")) if price.replace(".", "").isdigit() else None),
                    is_free=free,
                    organizer=str(spec.get("organizer") or ""),
                    in_person=info.in_person if info else None,
                    boost=float(spec.get("boost", default_boost)),
                    topic_hint=str(spec.get("topic", "")),
                    location=loc.id if loc else "",
                )
                if info:
                    ev.availability = info.availability
                out.append(ev)
        return out
