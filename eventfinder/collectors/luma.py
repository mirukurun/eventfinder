from __future__ import annotations

import json
import re
from urllib.parse import quote

from ..models import Event
from ..normalize import parse_dt
from .base import Collector, register

_NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.DOTALL)
_API = "https://api.lu.ma"


@register
class LumaCollector(Collector):
    """lu.ma (luma.com) - the default platform for tech / startup / AI / design /
    community events across Europe.

    Two ways in:
      * discovery around each location's coordinates (the public API behind the
        lu.ma city pages, paginated: hundreds of events per big city, vs. ~20 on
        the city page itself). Needs `lat`/`lon` on the location.
      * calendars (`items`): niche communities, by slug or URL. A calendar that is
        global (not city-bound) gets `filter_city: true`, which keeps only events in
        one of your locations.

        - { collector: luma, calendar: AIEngineeringInStockholm, boost: 3.0 }
        - { collector: luma, calendar: "https://luma.com/calendar/cal-XXXX", filter_city: true }

    Listings already say whether registration is open, the price and whether
    it is online, so only the description is read from each event page later.
    """

    name = "luma"

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        max_pages = int(self.opts.get("max_pages", 20))
        with self.client(30.0) as client:
            if self.opts.get("discover", True):
                for loc in self.locations:
                    if loc.lat is None or loc.lon is None:
                        self.log.warning("%s: no lat/lon - lu.ma discovery skipped (add them to the location)", loc.id)
                        continue
                    n = 0
                    for entry in self._paginate(client, f"{_API}/discover/get-paginated-events?latitude={loc.lat}&longitude={loc.lon}", max_pages):
                        ev = self._from_entry(entry)
                        if not ev:
                            continue
                        geo = self._geo_text(entry.get("event") or {})
                        # discovery is radius-based: keep the city (and its aliases / suburbs listed)
                        if geo and not loc.matches(geo) and not self.opts.get("include_nearby", True):
                            continue
                        ev.location = loc.id
                        self._keep(out, ev)
                        n += 1
                    self.log.debug("%s discovery -> %d", loc.id, n)

            for item in self.items:
                self._calendar(client, item, out, max_pages)
        return list(out.values())

    # ── calendars ───────────────────────────────────────────────────────────
    def _calendar(self, client, item: dict, out: dict[str, Event], max_pages: int) -> None:
        ref = str(item.get("calendar") or item.get("slug") or item.get("url") or "")
        if not ref:
            return
        url = ref if ref.startswith("http") else f"https://lu.ma/{ref.lstrip('/')}"
        boost = float(item.get("boost", 0.0))
        topic = str(item.get("topic", ""))
        label = str(item.get("name", ""))
        loc = self.item_location(item)
        filter_city = bool(item.get("filter_city") or item.get("city"))

        entries: list[dict] = []
        resp = self.get(client, url)
        cal_id = ""
        if resp is not None:
            m = _NEXT_DATA.search(resp.text)
            if m:
                try:
                    blob = json.loads(m.group(1))
                except json.JSONDecodeError:
                    blob = {}
                data = (((blob.get("props") or {}).get("pageProps") or {}).get("initialData") or {}).get("data") or {}
                cal_id = str((data.get("calendar") or {}).get("api_id") or "")
                entries += self._walk(blob)
        m = re.search(r"(cal-[A-Za-z0-9]+)", url)
        cal_id = cal_id or (m.group(1) if m else "")
        if cal_id:
            entries += list(self._paginate(client, f"{_API}/calendar/get-items?calendar_api_id={quote(cal_id)}&period=future", max_pages))

        n = 0
        for entry in entries:
            ev = self._from_entry(entry)
            if not ev:
                continue
            geo = f"{ev.venue} {self._geo_text(entry.get('event', entry))}"
            if filter_city or loc is None:
                hit = self.ctx.locate(geo)
                if hit is None:
                    if filter_city or len(self.locations) > 1:
                        continue
                    hit = self.locations[0]
                ev.location = hit.id
            else:
                ev.location = loc.id
            ev.boost = max(ev.boost, boost)
            ev.topic_hint = ev.topic_hint or topic
            ev.organizer = ev.organizer or label
            self._keep(out, ev)
            n += 1
        self.log.debug("calendar %s -> %d", label or url, n)

    # ── API helpers ─────────────────────────────────────────────────────────
    def _paginate(self, client, base: str, max_pages: int):
        cursor = None
        for _ in range(max_pages):
            url = f"{base}&pagination_limit=50" + (f"&pagination_cursor={quote(cursor)}" if cursor else "")
            resp = self.get(client, url)
            if resp is None:
                return
            try:
                data = resp.json()
            except ValueError:
                return
            entries = data.get("entries") or []
            stop = False
            for e in entries:
                start = parse_dt((e.get("event") or {}).get("start_at"))
                if start and start > self.until:
                    stop = True          # results are date-ordered: past the horizon, done
                    continue
                yield e
            if stop or not data.get("has_more") or not data.get("next_cursor"):
                return
            cursor = data["next_cursor"]

    @staticmethod
    def _walk(blob) -> list[dict]:
        """Event-shaped dicts anywhere in a page's __NEXT_DATA__."""
        found: list[dict] = []

        def walk(node):
            if isinstance(node, dict):
                ev = node.get("event") if isinstance(node.get("event"), dict) else None
                if ev and "start_at" in ev and "url" in ev:
                    found.append(node)
                    return
                if "start_at" in node and "name" in node and "url" in node:
                    found.append({"event": node})
                    return
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(blob)
        return found

    @staticmethod
    def _geo_text(ev: dict) -> str:
        geo = ev.get("geo_address_info") or {}
        if not isinstance(geo, dict):
            return ""
        return " ".join(str(geo.get(k) or "") for k in ("city", "city_state", "region", "full_address", "address"))

    @staticmethod
    def _keep(out: dict[str, Event], ev: Event) -> None:
        prev = out.get(ev.url)
        if prev is None:
            out[ev.url] = ev
            return
        prev.boost = max(prev.boost, ev.boost)
        prev.topic_hint = prev.topic_hint or ev.topic_hint
        prev.organizer = prev.organizer or ev.organizer

    def _from_entry(self, entry: dict) -> Event | None:
        ev = entry.get("event", entry) if isinstance(entry, dict) else None
        if not isinstance(ev, dict):
            return None
        name = str(ev.get("name") or "").strip()
        slug = str(ev.get("url") or "")
        if not name or not slug:
            return None
        url = slug if slug.startswith("http") else f"https://lu.ma/{slug}"
        start = parse_dt(ev.get("start_at"))
        if start and start > self.until:
            return None

        geo = ev.get("geo_address_info") or {}
        venue = ""
        if isinstance(geo, dict):
            venue = geo.get("full_address") or ", ".join(
                str(p) for p in [geo.get("address"), geo.get("sublocality"), geo.get("city")] if p
            )
        loc_type = str(ev.get("location_type") or "").lower()
        online = loc_type in ("online", "virtual", "zoom")

        cal = entry.get("calendar") or {}
        hosts = entry.get("hosts") or []
        organizer = str(cal.get("name") or "") if isinstance(cal, dict) else ""
        if not organizer and hosts and isinstance(hosts[0], dict):
            organizer = str(hosts[0].get("name") or "")

        out = Event(
            title=name,
            url=url,
            source=self.name,
            start=start,
            end=parse_dt(ev.get("end_at")),
            time_known=bool(ev.get("start_at")),
            venue=venue or ("Online" if online else ""),
            organizer=organizer,
            in_person=(not online) if loc_type else None,
            ext_id=str(ev.get("api_id") or ""),
        )
        # discovery / calendar listings carry the registration state
        ti = entry.get("ticket_info") or {}
        if isinstance(ti, dict) and ti:
            price = ti.get("price") or {}
            if ti.get("is_free"):
                out.raw_price, out.is_free = (0.0, ""), True
            elif isinstance(price, dict) and price.get("cents"):
                out.raw_price = (price["cents"] / 100.0, str(price.get("currency") or "").upper())
            out.spots_left = ti.get("spots_remaining") if ti.get("is_near_capacity") else None
            reg = str(entry.get("registration_availability") or "").lower()
            if reg == "waitlist" or (ti.get("is_sold_out") and entry.get("waitlist_active")):
                out.availability = "waitlist"
            elif ti.get("is_sold_out") or reg in ("sold-out", "sold_out", "soldout"):
                out.availability = "full"
            elif reg and reg != "open":
                out.availability = "closed"
            elif ti.get("require_approval"):
                out.availability = "approval"
            elif reg == "open":
                out.availability = "open"
        return out
