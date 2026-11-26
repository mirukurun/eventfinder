from __future__ import annotations

from ..models import Event
from ..normalize import parse_dt
from .base import Collector, register

_RAW = "https://raw.githubusercontent.com/tech-conferences/conference-data/main/conferences/{year}/{topic}.json"


@register
class ConfsTechCollector(Collector):
    """confs.tech - an open, community-maintained list of tech conferences
    (github.com/tech-conferences/conference-data), one JSON file per topic and
    year: ux, product, data, javascript, devops, security, general, ...

    Topics come from the `confs_tech` search terms of your spheres. Conferences
    in your cities are kept; with `scope: country` (option) also the rest of the
    country."""

    name = "confs_tech"

    def collect(self) -> list[Event]:
        topics = self.search or []
        if not topics:
            return []
        scope = str(self.opts.get("scope", "city"))
        years = sorted({self.now.year, self.until.year})
        out: dict[str, Event] = {}
        with self.client() as client:
            for year in years:
                for topic in topics:
                    resp = self.get(client, _RAW.format(year=year, topic=topic), tries=1)
                    if resp is None:
                        continue
                    try:
                        rows = resp.json()
                    except ValueError:
                        continue
                    for row in rows if isinstance(rows, list) else []:
                        ev = self._row(row, topic, scope)
                        if ev:
                            out.setdefault(ev.url or ev.uid, ev)
        return list(out.values())

    def _row(self, row: dict, topic: str, scope: str) -> Event | None:
        if row.get("online") and not row.get("city"):
            return None
        start = parse_dt(row.get("startDate"))
        if not start or start > self.until or start < self.now:
            return None
        city, country = str(row.get("city") or ""), str(row.get("country") or "")
        loc = next((l for l in self.locations if l.matches(city)), None)
        if loc is None and scope == "country":
            loc = next((l for l in self.locations if country and country.lower() in (l.country_name.lower(), l.country.lower())), None)
        if loc is None:
            return None
        return Event(
            title=str(row.get("name") or "").strip(),
            url=str(row.get("url") or ""),
            source=self.name,
            start=start,
            end=parse_dt(row.get("endDate")),
            time_known=False,
            venue=", ".join(p for p in (city, country) if p),
            description=f"{topic} conference. {row.get('locales') or ''}",
            category="conference",
            location=loc.id,
            in_person=True,
        )
