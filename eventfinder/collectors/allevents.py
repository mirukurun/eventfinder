from __future__ import annotations

import re

from ..models import Event
from .base import register
from .linked_pages import LinkedPagesCollector


@register
class AllEventsCollector(LinkedPagesCollector):
    """allevents.in - a broad aggregator that covers most European cities. For each
    location it reads `allevents.in/<city>/<category>` for the `allevents` search
    terms of your spheres (business, technology, marketing, ...) and opens each
    event page for its schema.org data. It rate-limits (HTTP 429), so it runs
    with few workers and a cap on links per page."""

    name = "allevents"

    def list_items(self) -> list[dict]:
        items: list[dict] = []
        for loc in self.locations:
            slug = re.escape(loc.allevents)
            for cat in self.search or ["business"]:
                items.append({
                    "name": f"AllEvents {loc.city} · {cat}",
                    "url": f"https://allevents.in/{loc.allevents}/{cat}",
                    "link_regex": rf"https://allevents\.in/{slug}/[\w\-]+/\d{{6,}}",
                    "workers": int(self.opts.get("workers", 2)),
                    "max_links": int(self.opts.get("max_links", 40)),
                    "_location": loc.id,
                })
        return items + list(self.items)

    def collect(self) -> list[Event]:
        return super().collect()
