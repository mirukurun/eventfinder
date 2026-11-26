from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from ..models import Event
from ._jsonld import as_type, event_from_jsonld, iter_jsonld
from .base import Collector, register


@register
class FoundercalCollector(Collector):
    """foundercal.com curates startup / tech events per city (about 30 European
    cities) and puts each in schema.org JSON-LD, including the URL of the
    *original* listing - lu.ma calendars, Meetup groups, organizers' own sites.
    The original URL is handed on, so the registration check reads that page.

    Runs for locations whose registry entry has `foundercal: <slug>`."""

    name = "foundercal"

    _SECTIONS = ["", "meetups", "workshops", "conferences", "dinners"]

    def collect(self) -> list[Event]:
        workers = int(self.opts.get("workers", 5))
        sections = self.opts.get("sections") or self._SECTIONS
        out: dict[str, Event] = {}
        with self.client() as client:
            for loc in self.locations:
                if not loc.foundercal:
                    continue
                item_urls: dict[str, None] = {}
                for sec in sections:
                    page = f"https://foundercal.com/cities/{loc.foundercal}/{sec}".rstrip("/") + ("/" if not sec else "")
                    resp = self.get(client, page, tries=1)
                    if resp is None:
                        continue
                    for obj in iter_jsonld(resp.text):
                        url = obj.get("url") if isinstance(obj, dict) else None
                        if url and "/events/" in str(url):
                            item_urls.setdefault(str(url), None)

                def one(url: str) -> Event | None:
                    resp = self.get(client, url, tries=1)
                    if resp is None:
                        return None
                    for obj in iter_jsonld(resp.text):
                        if as_type(obj, "Event"):
                            return event_from_jsonld(obj, self.name, fallback_url=url)
                    return None

                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for ev in pool.map(one, list(item_urls)):
                        if ev and ev.url and not (ev.start and ev.start > self.until):
                            ev.location = loc.id
                            out.setdefault(ev.url, ev)
        return list(out.values())
