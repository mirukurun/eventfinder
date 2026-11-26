from __future__ import annotations

from ..models import Event
from ..normalize import has_clock_time, parse_dt
from .base import Collector, register


def _pick(value, langs: list[str]) -> str:
    """LinkedEvents fields are {fi: .., sv: .., en: ..}; take the first language we have."""
    if isinstance(value, dict):
        for lang in langs:
            if value.get(lang):
                return str(value[lang])
        return next((str(v) for v in value.values() if v), "")
    return str(value or "")


@register
class LinkedEventsCollector(Collector):
    """LinkedEvents - the open event API used by Helsinki (api.hel.fi), and by
    other Finnish cities running the same software. Free, no key.

        - { collector: linkedevents, name: "Helsinki", api: "https://api.hel.fi/linkedevents/v1",
            text: ["startup", "design", "tekoäly"] }       # optional full-text filters

    Without `text`, every event is read (thousands - culture, sports, libraries)
    up to `max_pages`; relevance scoring does the filtering."""

    name = "linkedevents"

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        with self.client(40.0) as client:
            for item in self.items:
                api = str(item.get("api") or "").rstrip("/")
                if not api:
                    continue
                loc = self.item_location(item)
                langs = ["en", *(loc.languages if loc else []), "fi", "sv"]
                queries = [str(t) for t in item.get("text") or []] or [""]
                for q in queries:
                    url: str | None = (
                        f"{api}/event/?start=now&end={self.until.date().isoformat()}"
                        f"&page_size=100&include=location&sort=start_time"
                        + (f"&text={q}" if q else "")
                    )
                    for _ in range(int(item.get("max_pages", self.opts.get("max_pages", 10)))):
                        if not url:
                            break
                        resp = self.get(client, url)
                        if resp is None:
                            break
                        data = resp.json()
                        for row in data.get("data") or []:
                            ev = self._row(row, langs, item)
                            if ev:
                                ev.location = loc.id if loc else ""
                                out.setdefault(ev.url or ev.uid, ev)
                        url = (data.get("meta") or {}).get("next")
        return list(out.values())

    def _row(self, row: dict, langs: list[str], item: dict) -> Event | None:
        title = _pick(row.get("name"), langs).strip()
        if not title or str(row.get("event_status") or "").lower() in ("eventcancelled", "eventpostponed"):
            return None
        place = row.get("location") or {}
        venue = ", ".join(p for p in (_pick(place.get("name"), langs), _pick(place.get("street_address"), langs)) if p)
        offers = row.get("offers") or []
        raw_price, free = None, False
        if offers and isinstance(offers[0], dict):
            free = bool(offers[0].get("is_free"))
            if free:
                raw_price = (0.0, "EUR")
        url = _pick(row.get("info_url"), langs)
        if not url and item.get("web"):           # the city's public event page, e.g. tapahtumat.hel.fi
            url = f"{str(item['web']).rstrip('/')}/{row.get('id')}"
        online = bool(place.get("id", "").endswith(":internet")) if isinstance(place.get("id"), str) else False
        return Event(
            title=title,
            url=url or str(row.get("@id") or ""),
            source=f"{self.name}:{item.get('name') or 'linkedevents'}",
            start=parse_dt(row.get("start_time")),
            end=parse_dt(row.get("end_time")),
            time_known=has_clock_time(row.get("start_time")),
            venue=venue or ("Online" if online else ""),
            description=_pick(row.get("short_description"), langs) + " " + _pick(row.get("description"), langs)[:2500],
            raw_price=raw_price,
            is_free=free,
            organizer=_pick(row.get("provider"), langs),
            in_person=not online,
        )
