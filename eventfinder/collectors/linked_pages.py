from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from ..models import Event
from ._jsonld import as_type, event_from_jsonld, iter_jsonld
from .base import register
from .jsonld_pages import JsonLdPagesCollector


@register
class LinkedPagesCollector(JsonLdPagesCollector):
    """For sites whose *list* page carries no structured data but whose *event*
    pages do: fetch the list page, pick out event links with a regex, open each,
    and read its schema.org Event.

        - collector: linked_pages
          name: "Stockholms Handelskammare"
          url: "https://stockholmshandelskammare.se/events/"
          link_regex: 'https://stockholmshandelskammare\\.se/events/[\\w\\-]+/'
          boost: 0.5
          workers: 2          # go gently on sites that rate-limit
    """

    name = "linked_pages"

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        with self.client() as client:
            for item in self.list_items():
                for ev in self.read_site(client, item):
                    out.setdefault(ev.url, ev)
        return list(out.values())

    def list_items(self) -> list[dict]:
        return self.items

    def read_site(self, client, item: dict) -> list[Event]:
        url, rx = item.get("url"), item.get("link_regex")
        if not url or not rx:
            return []
        label = str(item.get("name") or url)
        resp = self.get(client, url, tries=1)
        if resp is None:
            return []
        links = list(dict.fromkeys(re.findall(rx, resp.text)))[: int(item.get("max_links", self.opts.get("max_links", 80)))]

        def one(link: str) -> Event | None:
            page = self.get(client, link, tries=1)
            if page is None:
                return None
            for obj in iter_jsonld(page.text):
                if as_type(obj, "Event"):
                    return event_from_jsonld(obj, f"{self.name}:{label}", force_free=bool(item.get("free", False)), fallback_url=link)
            return None

        found: list[Event] = []
        workers = int(item.get("workers", self.opts.get("workers", 4)))
        with ThreadPoolExecutor(max_workers=max(workers, 1)) as pool:
            for ev in pool.map(one, links):
                if not ev:
                    continue
                if ev.start and ev.start > self.until:
                    continue
                self.assign(ev, item)
                if item.get("filter_city") and not ev.location:
                    continue
                found.append(ev)
        self.log.debug("%s -> %d events", label, len(found))
        return found
