from __future__ import annotations

from urllib.parse import quote

from ..models import Event
from ..normalize import has_clock_time, parse_dt
from .base import Collector, register

# Field names of Paris' "Que faire à Paris" dataset - the default mapping.
_DEFAULT_FIELDS = {
    "title": "title", "url": "url", "start": "date_start", "end": "date_end",
    "description": "lead_text", "venue": "address_name", "address": "address_street",
    "price_type": "price_type", "organizer": "contact_organisation_name", "category": "qfap_tags",
}
_FREE_VALUES = ("gratuit", "free", "gratis", "kostenlos", "gratuito")


@register
class OpenDataSoftCollector(Collector):
    """OpenDataSoft - the open-data portal software many European cities and
    regions run (Paris, Brussels, Bordeaux, Toulouse, Geneva, ...). Point it at an
    event dataset and map its field names:

        - collector: opendatasoft
          name: "Que faire à Paris"
          portal: "https://opendata.paris.fr"
          dataset: "que-faire-a-paris-"
          fields: { title: title, start: date_start, url: url }   # optional, Paris defaults
          where: "price_type = 'gratuit'"                          # optional ODSQL filter
    """

    name = "opendatasoft"

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        with self.client(40.0) as client:
            for item in self.items:
                portal, dataset = str(item.get("portal") or "").rstrip("/"), str(item.get("dataset") or "")
                if not portal or not dataset:
                    continue
                f = {**_DEFAULT_FIELDS, **(item.get("fields") or {})}
                loc = self.item_location(item)
                where = f"{f['start']} >= now() AND {f['start']} <= '{self.until.date().isoformat()}'"
                if item.get("where"):
                    where += f" AND ({item['where']})"
                limit = 100
                for page in range(int(item.get("max_pages", self.opts.get("max_pages", 10)))):
                    url = (
                        f"{portal}/api/explore/v2.1/catalog/datasets/{dataset}/records"
                        f"?limit={limit}&offset={page * limit}&order_by={f['start']}&where={quote(where)}"
                    )
                    resp = self.get(client, url, tries=1)
                    if resp is None:
                        break
                    rows = resp.json().get("results") or []
                    for row in rows:
                        ev = self._row(row, f, item)
                        if ev:
                            ev.location = loc.id if loc else ""
                            out.setdefault(ev.url or ev.uid, ev)
                    if len(rows) < limit:
                        break
        return list(out.values())

    def _row(self, row: dict, f: dict, item: dict) -> Event | None:
        g = lambda k: row.get(f.get(k, ""), "") if f.get(k) else ""
        title = str(g("title") or "").strip()
        if not title:
            return None
        price_type = str(g("price_type") or "").lower()
        free = any(v in price_type for v in _FREE_VALUES)
        return Event(
            title=title,
            url=str(g("url") or ""),
            source=f"{self.name}:{item.get('name') or item.get('dataset')}",
            start=parse_dt(g("start")),
            end=parse_dt(g("end")),
            time_known=has_clock_time(g("start")),
            venue=", ".join(str(p) for p in (g("venue"), g("address")) if p),
            description=str(g("description") or "")[:3000],
            raw_price=(0.0, "") if free else None,
            is_free=free,
            organizer=str(g("organizer") or ""),
            category=str(g("category") or ""),
            boost=float(item.get("boost", 0.0)),
        )
