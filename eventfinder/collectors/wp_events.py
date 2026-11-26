from __future__ import annotations

import html
import re

from ..models import Event
from ..normalize import has_clock_time, parse_dt
from .base import Collector, register

_TAGS = re.compile(r"<[^>]+>")


@register
class WpEventsCollector(Collector):
    """WordPress sites running "The Events Calendar" (a very common plugin among
    venues, coworkings, chambers of commerce, universities, NGOs) expose a REST
    API at /wp-json/tribe/events/v1/events. `run.py probe <url>` tells you whether
    a site has it.

        - { collector: wp_events, name: "Impact Hub", url: "https://example.org", boost: 1.0 }
    """

    name = "wp_events"

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        with self.client(30.0) as client:
            for item in self.items:
                base = str(item.get("url") or "").rstrip("/")
                if not base:
                    continue
                label = str(item.get("name") or base)
                loc = self.item_location(item)
                url: str | None = (
                    f"{base}/wp-json/tribe/events/v1/events?per_page=50"
                    f"&start_date={self.now:%Y-%m-%d}&end_date={self.until:%Y-%m-%d}"
                )
                for _ in range(int(self.opts.get("max_pages", 6))):
                    if not url:
                        break
                    resp = self.get(client, url, tries=1)
                    if resp is None:
                        break
                    try:
                        data = resp.json()
                    except ValueError:
                        self.log.warning("%s: no Events Calendar API here", base)
                        break
                    for row in data.get("events") or []:
                        ev = self._row(row, label)
                        if not ev:
                            continue
                        hit = self.ctx.locate(ev.venue)
                        ev.location = (loc.id if loc else "") or (hit.id if hit else "")
                        ev.boost = float(item.get("boost", 0.0))
                        ev.topic_hint = str(item.get("topic", ""))
                        out.setdefault(ev.url, ev)
                    url = data.get("next_rest_url")
        return list(out.values())

    def _row(self, row: dict, label: str) -> Event | None:
        title = html.unescape(str(row.get("title") or "")).strip()
        url = str(row.get("url") or "")
        if not title or not url:
            return None
        venue = row.get("venue") or {}
        venue_txt = ""
        if isinstance(venue, dict):
            venue_txt = ", ".join(str(venue.get(k)) for k in ("venue", "address", "city") if venue.get(k))
        cost = str(row.get("cost") or "")
        values = (row.get("cost_details") or {}).get("values") or []
        raw_price = None
        if cost.lower() in ("free", "gratis", "0") or values == ["0"]:
            raw_price = (0.0, "")
        elif values:
            try:
                raw_price = (min(float(v) for v in values), str((row.get("cost_details") or {}).get("currency_code") or ""))
            except ValueError:
                raw_price = None
        start = row.get("utc_start_date") or row.get("start_date")
        org = row.get("organizer") or []
        organizer = org[0].get("organizer", "") if isinstance(org, list) and org and isinstance(org[0], dict) else ""
        return Event(
            title=title,
            url=url,
            source=f"{self.name}:{label}",
            start=parse_dt(f"{row['utc_start_date']}Z") if row.get("utc_start_date") else parse_dt(start),
            end=parse_dt(f"{row['utc_end_date']}Z") if row.get("utc_end_date") else None,
            time_known=not row.get("all_day") and has_clock_time(start),
            venue=venue_txt,
            description=html.unescape(_TAGS.sub(" ", str(row.get("description") or "")))[:3000],
            raw_price=raw_price,
            is_free=bool(raw_price and raw_price[0] == 0),
            organizer=html.unescape(organizer) or label,
        )
