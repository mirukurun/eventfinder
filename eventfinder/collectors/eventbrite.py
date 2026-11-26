from __future__ import annotations

import re

from ..models import Event
from .base import Collector, register
from ._jsonld import as_type, event_from_jsonld, iter_jsonld


@register
class EventbriteCollector(Collector):
    """Eventbrite killed its public search API, so we read the server-rendered
    JSON-LD on its public listing pages. Per location it reads
    `/d/<country>--<city>/<category>/` for every category in `always` (default:
    free--events) plus the `eventbrite` search terms of your spheres. Extra pages
    go in `items`:

        - { collector: eventbrite, url: "https://www.eventbrite.com/o/berghs-123", boost: 3.5, match: "berghs" }

    `match` (a regex) limits the boost to events whose text matches - Eventbrite
    pads keyword pages with unrelated events."""

    name = "eventbrite"

    def collect(self) -> list[Event]:
        pages = int(self.opts.get("pages", 2))
        host = str(self.opts.get("host", "https://www.eventbrite.com")).rstrip("/")
        listings: list[dict] = []
        for loc in self.locations:
            for cat in [*(self.opts.get("always") or ["free--events"]), *self.search]:
                listings.append({"url": f"{host}/d/{loc.eventbrite}/{cat.strip('/')}/", "_location": loc.id})
        listings += self.items

        out: dict[str, Event] = {}
        with self.client(30.0) as client:
            for spec in listings:
                base = str(spec.get("url") or "")
                if not base:
                    continue
                boost = float(spec.get("boost", 0.0))
                topic = str(spec.get("topic", ""))
                match = re.compile(spec["match"], re.IGNORECASE) if spec.get("match") else None
                listing_is_free = "free--events" in base
                loc = self.item_location(spec)
                for page in range(1, pages + 1):
                    sep = "&" if "?" in base else "?"
                    url = base if page == 1 else f"{base}{sep}page={page}"
                    resp = self.get(client, url, tries=1)
                    if resp is None:
                        break
                    found = 0
                    for obj in iter_jsonld(resp.text):
                        if not as_type(obj, "Event"):
                            continue
                        ev = event_from_jsonld(obj, self.name)
                        if not ev or not ev.url:
                            continue
                        if ev.start and ev.start > self.until:
                            continue
                        hit = self.ctx.locate(ev.venue)
                        ev.location = (hit.id if hit else "") or (loc.id if loc else "")
                        if listing_is_free and ev.raw_price is None:
                            ev.raw_price, ev.is_free = (0.0, ""), True
                        if boost and (match is None or match.search(f"{ev.title} {ev.venue} {ev.description}")):
                            ev.boost = max(ev.boost, boost)
                            ev.topic_hint = ev.topic_hint or topic
                        # the same event shows up on several listing pages; keep the
                        # highest boost any of them gave it
                        prev = out.setdefault(ev.url, ev)
                        prev.boost = max(prev.boost, ev.boost)
                        prev.topic_hint = prev.topic_hint or ev.topic_hint
                        found += 1
                    self.log.debug("%s page %d -> %d events", base, page, found)
                    if not found:
                        break
        return list(out.values())
