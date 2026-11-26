from __future__ import annotations

import json
from typing import Any, Iterator

from bs4 import BeautifulSoup

from ..models import Event
from ..normalize import has_clock_time, parse_dt


def iter_jsonld(html: str) -> Iterator[dict[str, Any]]:
    """Yield every JSON-LD object embedded in the page, flattening arrays and @graph."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all("script", type="application/ld+json"):
        raw = (tag.string or tag.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        yield from _flatten(data)


def _flatten(data: Any) -> Iterator[dict[str, Any]]:
    if isinstance(data, list):
        for item in data:
            yield from _flatten(item)
    elif isinstance(data, dict):
        if isinstance(data.get("@graph"), list):
            for item in data["@graph"]:
                yield from _flatten(item)
        elif isinstance(data.get("itemListElement"), list):
            for el in data["itemListElement"]:
                if isinstance(el, dict) and isinstance(el.get("item"), dict):
                    yield from _flatten(el["item"])
                else:
                    yield from _flatten(el)
        else:
            yield data


def as_type(obj: dict[str, Any], *wanted: str) -> bool:
    """True if the object's @type is one of `wanted`. Asking for "Event" also
    accepts schema.org's subtypes (SocialEvent, BusinessEvent, EducationEvent, ...)."""
    t = obj.get("@type", "")
    types = {t} if isinstance(t, str) else set(t or [])
    if types & set(wanted):
        return True
    return "Event" in wanted and any(isinstance(x, str) and x.endswith("Event") for x in types)


def first(*values: Any) -> Any:
    for v in values:
        if v:
            return v
    return None


def _text(v: Any) -> str:
    if isinstance(v, dict):
        return str(v.get("value") or v.get("name") or v.get("@value") or "")
    if isinstance(v, list):
        return _text(v[0]) if v else ""
    return str(v or "")


def jsonld_venue(obj: dict) -> tuple[str, str]:
    """(venue text, city) from a schema.org Event's `location`."""
    loc = obj.get("location") or {}
    if isinstance(loc, list):
        loc = next((l for l in loc if isinstance(l, dict) and l.get("@type") != "VirtualLocation"), loc[0] if loc else {})
    if not isinstance(loc, dict):
        return str(loc or ""), ""
    addr = loc.get("address")
    city = ""
    if isinstance(addr, dict):
        city = str(addr.get("addressLocality") or "")
        addr_str = ", ".join(str(addr[k]) for k in ("streetAddress", "addressLocality") if addr.get(k))
    else:
        addr_str = str(addr or "")
    venue = ", ".join(p for p in [str(loc.get("name") or ""), addr_str] if p and p != "None")
    return venue, city


def event_from_jsonld(obj: dict, source: str, *, force_free: bool = False, fallback_url: str = "") -> Event | None:
    """A schema.org Event as an Event. The price stays in the source's currency
    (`raw_price`); the pipeline converts it."""
    name = _text(obj.get("name")).strip()
    if not name:
        return None
    url = _text(obj.get("url")) or fallback_url
    venue, _city = jsonld_venue(obj)

    offers = obj.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    raw_price = None
    is_free = force_free or obj.get("isAccessibleForFree") in (True, "true", "True")
    if isinstance(offers, dict):
        raw = offers.get("price", offers.get("lowPrice"))
        try:
            amount = float(str(raw).replace(",", ".")) if raw not in (None, "") else None
        except (TypeError, ValueError):
            amount = None
        if str(raw).lower() in ("free", "gratis"):
            amount = 0.0
        if amount is not None:
            raw_price = (amount, str(offers.get("priceCurrency") or "").upper())
            is_free = is_free or amount == 0

    mode = str(obj.get("eventAttendanceMode") or "").lower()
    in_person = None
    if mode:
        in_person = "online" not in mode or "mixed" in mode
    org = obj.get("organizer")
    if isinstance(org, list):
        org = org[0] if org else None
    organizer = org.get("name", "") if isinstance(org, dict) else str(org or "")

    image = obj.get("image")
    if isinstance(image, list):
        image = image[0] if image else ""
    if isinstance(image, dict):
        image = image.get("url", "")

    raw_start = first(obj.get("startDate"), obj.get("startTime"))
    return Event(
        title=name,
        url=url,
        source=source,
        start=parse_dt(raw_start),
        end=parse_dt(first(obj.get("endDate"), obj.get("endTime"))),
        time_known=has_clock_time(raw_start),
        venue=venue,
        description=_text(obj.get("description"))[:3000],
        raw_price=(0.0, "") if (is_free and raw_price is None) else raw_price,
        is_free=is_free,
        organizer=str(organizer or ""),
        in_person=in_person,
        image=str(image or ""),
    )


def deep_find_events(node: Any, key_hints: tuple[str, ...] = ("title", "name")) -> Iterator[dict]:
    """Walk an arbitrary JSON blob (e.g. Next.js __NEXT_DATA__) and yield dicts
    that plausibly describe an event: has a title/name plus a date-ish field."""
    if isinstance(node, dict):
        keys = {k.lower() for k in node.keys()}
        has_name = any(h in keys for h in key_hints)
        has_date = any("date" in k or k in ("start", "starttime", "datetime") for k in keys)
        has_url = any("url" in k or k == "link" for k in keys)
        if has_name and has_date and has_url:
            yield node
        for v in node.values():
            yield from deep_find_events(v, key_hints)
    elif isinstance(node, list):
        for item in node:
            yield from deep_find_events(item, key_hints)
