from __future__ import annotations

from ..models import Event
from .base import Collector, register
from ._jsonld import as_type, event_from_jsonld, iter_jsonld


@register
class JsonLdPagesCollector(Collector):
    """Any page that server-renders schema.org Events (venues, aggregators,
    organizations' calendars). Every Event on the page is taken, including those
    nested in an ItemList.

        - { collector: jsonld_pages, name: "Nalen", url: "https://www.nalen.com/", free: false }
    """

    name = "jsonld_pages"

    def assign(self, ev: Event, item: dict) -> None:
        """Location, boost, topic and organizer from the source spec."""
        loc = self.item_location(item)
        hit = self.ctx.locate(ev.venue)
        if item.get("filter_city"):
            ev.location = hit.id if hit else ""
        else:
            ev.location = (loc.id if loc else "") or (hit.id if hit else "")
        ev.boost = max(ev.boost, float(item.get("boost", 0.0)))
        ev.topic_hint = ev.topic_hint or str(item.get("topic", ""))
        ev.organizer = ev.organizer or str(item.get("name") or "")

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        with self.client() as client:
            for item in self.items:
                url = str(item.get("url") or "")
                if not url:
                    continue
                label = str(item.get("name") or url)
                resp = self.get(client, url)
                if resp is None:
                    continue
                n = 0
                for obj in iter_jsonld(resp.text):
                    if not as_type(obj, "Event"):
                        continue
                    ev = event_from_jsonld(obj, f"{self.name}:{label}", force_free=bool(item.get("free", False)), fallback_url=url)
                    if not ev:
                        continue
                    self.assign(ev, item)
                    if item.get("filter_city") and not ev.location:
                        continue
                    out.setdefault(f"{ev.url}|{ev.uid}", ev)
                    n += 1
                self.log.debug("%s -> %d events", label, n)
        return list(out.values())
