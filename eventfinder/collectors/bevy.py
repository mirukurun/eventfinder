from __future__ import annotations

from ..models import Event
from ..normalize import has_clock_time, parse_dt
from .base import Collector, register


@register
class BevyCollector(Collector):
    """Bevy is the community platform behind Google Developer Groups, Friends of
    Figma, Startup Grind, CNCF and many vendor user groups. Each Bevy site has a
    public `/api/event/?status=Live` endpoint listing every upcoming event with its
    chapter's city and country; we keep the ones in your locations.

        - { collector: bevy, name: "Friends of Figma", url: "https://friends.figma.com", spheres: [design] }
    """

    name = "bevy"

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        max_pages = int(self.opts.get("max_pages", 5))
        countries = {loc.country for loc in self.locations}
        with self.client(40.0) as client:
            for site in self.items:
                base = str(site.get("url") or "").rstrip("/")
                if not base:
                    continue
                label = str(site.get("name") or base)
                url: str | None = f"{base}/api/event/?status=Live&page_size=500"
                n = 0
                for _ in range(max_pages):
                    if not url:
                        break
                    resp = self.get(client, url, tries=2)
                    if resp is None:
                        break
                    try:
                        data = resp.json()
                    except ValueError:
                        self.log.warning("%s: not a Bevy API (no JSON)", base)
                        break
                    for r in data.get("results") or []:
                        ch = r.get("chapter") or {}
                        if str(ch.get("country") or "").upper() not in countries:
                            continue
                        where = f"{ch.get('city', '')} {ch.get('chapter_location', '')} {ch.get('title', '')}"
                        loc = next((l for l in self.locations if l.country == str(ch.get("country")).upper() and l.matches(where)), None)
                        if loc is None:
                            continue
                        start = parse_dt(r.get("start_date"))
                        if not start or start > self.until or start < self.now:
                            continue
                        ev = Event(
                            title=str(r.get("title") or "").strip(),
                            url=str(r.get("url") or ""),
                            source=f"{self.name}:{label}",
                            start=start,
                            end=parse_dt(r.get("end_date")),
                            time_known=has_clock_time(r.get("start_date")),
                            organizer=f"{label} {ch.get('title') or ''}".strip(),
                            location=loc.id,
                            boost=float(site.get("boost", 0.0)),
                            topic_hint=str(site.get("topic", "")),
                        )
                        if ev.title and ev.url:
                            out.setdefault(ev.url, ev)
                            n += 1
                    url = (data.get("links") or {}).get("next")
                self.log.debug("%s -> %d events in your locations", label, n)
        return list(out.values())
