"""Read an event's *own* page and fill in what the listing pages leave out:

  * the full description (listings carry none for lu.ma, a stub for Meetup) -
    without it, relevance scoring only ever sees the title
  * whether it is in person or online
  * whether you can actually still get in: open / needs approval / waitlist /
    full / closed / cancelled / already started
  * the real price and, where the page says so, how many spots are left

lu.ma, Meetup and Eventbrite each embed this as JSON in the page; any other site
is read through its schema.org Event data. One request per event, threaded, and
cached in the state database (`details_cache_hours`) so a daily run only reads
pages it hasn't seen. Every failure is soft - a page that won't load leaves the
event as it was, `availability="unknown"`, rather than dropping a good one.
"""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import httpx

from .collectors._jsonld import as_type, iter_jsonld
from .log import get_logger
from .models import Event
from .normalize import parse_dt

if TYPE_CHECKING:
    from .config import Context
    from .store import Store

log = get_logger("details")

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
_NEXT_DATA = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.DOTALL
)
_LUMA_LINK = re.compile(r"https?://(?:lu\.ma|luma\.com)/([A-Za-z0-9_-]{6,})", re.IGNORECASE)
_MEETUP_ID = re.compile(r"/events/(\d+)")

# pages that only show their content to logged-in users - never fetched
_NO_FETCH = ("linkedin.com", "facebook.com", "instagram.com", "x.com/", "twitter.com")

_CLOSED_AVAIL = ("soldout", "sold_out", "outofstock", "out_of_stock", "discontinued")
_CLOSED_STATUS = ("cancelled", "canceled", "postponed")


@dataclass
class PageInfo:
    description: str = ""
    availability: str = "unknown"
    spots_left: int | None = None
    in_person: bool | None = None
    venue: str = ""
    price: tuple[float, str] | None = None     # (amount, ISO currency); 0 == free
    signup_url: str = ""                       # where to actually register, if elsewhere
    title: str = ""
    start: datetime | None = None
    end: datetime | None = None


def is_fetchable(ev: Event) -> bool:
    return ev.url.startswith("http") and not any(h in ev.url for h in _NO_FETCH)


def _info_to_dict(info: PageInfo) -> dict:
    d = asdict(info)
    d["start"] = info.start.isoformat() if info.start else None
    d["end"] = info.end.isoformat() if info.end else None
    return d


def _info_from_dict(d: dict) -> PageInfo:
    d = dict(d)
    d["start"], d["end"] = parse_dt(d.get("start")), parse_dt(d.get("end"))
    if d.get("price") is not None:
        d["price"] = tuple(d["price"])
    return PageInfo(**{k: v for k, v in d.items() if k in PageInfo.__dataclass_fields__})


# ── lu.ma ───────────────────────────────────────────────────────────────────
def parse_luma(html: str, now: datetime) -> PageInfo | None:
    m = _NEXT_DATA.search(html)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))["props"]["pageProps"]["initialData"]["data"]
    except (KeyError, TypeError, json.JSONDecodeError):
        return None
    ev = data.get("event") or {}
    ti = data.get("ticket_info") or {}
    info = PageInfo(title=str(ev.get("name") or ""), start=parse_dt(ev.get("start_at")), end=parse_dt(ev.get("end_at")))

    ld = next((o for o in iter_jsonld(html) if as_type(o, "Event")), {})
    info.description = str(ld.get("description") or "")

    loc_type = str(ev.get("location_type") or "").lower()
    if loc_type:
        info.in_person = loc_type not in ("online", "virtual", "zoom")
    geo = ev.get("geo_address_info") or {}
    if isinstance(geo, dict):
        info.venue = ", ".join(p for p in [geo.get("address"), geo.get("city")] if p)

    price = ti.get("price")
    if ti.get("is_free"):
        info.price = (0.0, "")
    elif isinstance(price, dict) and price.get("cents"):
        info.price = (price["cents"] / 100.0, str(price.get("currency") or "").upper())

    info.spots_left = ti.get("spots_remaining")

    reg = str(data.get("registration_availability") or "").lower()
    status = str(ld.get("eventStatus") or "").lower()
    start = parse_dt(ev.get("start_at"))
    if any(s in status for s in _CLOSED_STATUS):
        info.availability = "cancelled"
    elif start and start < now - timedelta(hours=2):
        info.availability = "started"
    elif reg == "waitlist" or (ti.get("is_sold_out") and data.get("waitlist_active")):
        info.availability = "waitlist"
    elif reg in ("sold-out", "soldout", "sold_out") or ti.get("is_sold_out") or data.get("sold_out"):
        info.availability = "full"
    elif reg and reg != "open":
        info.availability = "closed"
    elif ti.get("require_approval"):
        info.availability = "approval"
    else:
        info.availability = "open"
    return info


def _prosemirror_text(node) -> str:
    if isinstance(node, dict):
        if node.get("type") == "text":
            return str(node.get("text") or "")
        inner = "".join(_prosemirror_text(c) for c in node.get("content") or [])
        return inner + ("\n" if node.get("type") in ("paragraph", "heading", "listItem") else "")
    if isinstance(node, list):
        return "".join(_prosemirror_text(c) for c in node)
    return ""


def parse_luma_api(data: dict, now: datetime) -> PageInfo:
    """lu.ma's event API (api.lu.ma/event/get) - same facts as the page, and it
    isn't rate-limited as hard as the HTML pages."""
    ev = data.get("event") or {}
    ti = data.get("ticket_info") or {}
    info = PageInfo(
        title=str(ev.get("name") or ""),
        start=parse_dt(ev.get("start_at")),
        end=parse_dt(ev.get("end_at")),
        description=_prosemirror_text(data.get("description_mirror") or {}).strip(),
    )
    loc_type = str(ev.get("location_type") or "").lower()
    if loc_type:
        info.in_person = loc_type not in ("online", "virtual", "zoom")
    geo = ev.get("geo_address_info") or {}
    if isinstance(geo, dict):
        info.venue = str(geo.get("full_address") or ", ".join(p for p in [geo.get("address"), geo.get("city")] if p))
    price = ti.get("price")
    if ti.get("is_free"):
        info.price = (0.0, "")
    elif isinstance(price, dict) and price.get("cents"):
        info.price = (price["cents"] / 100.0, str(price.get("currency") or "").upper())
    info.spots_left = ti.get("spots_remaining") if ti.get("is_near_capacity") else None
    reg = str(data.get("registration_availability") or "").lower()
    start = info.start
    if start and start < now - timedelta(hours=2):
        info.availability = "started"
    elif reg == "waitlist" or (ti.get("is_sold_out") and data.get("waitlist_active")):
        info.availability = "waitlist"
    elif ti.get("is_sold_out") or reg in ("sold-out", "sold_out", "soldout"):
        info.availability = "full"
    elif reg and reg != "open":
        info.availability = "closed"
    elif ti.get("require_approval"):
        info.availability = "approval"
    else:
        info.availability = "open"
    return info


# ── Meetup ──────────────────────────────────────────────────────────────────
def _rsvp_count(event: dict, status: str) -> int | None:
    for key, val in event.items():
        if key.startswith("rsvps(") and f'"{status}"' in key and isinstance(val, dict):
            return val.get("totalCount")
    return None


def meetup_event_from_state(state: dict, event_id: str | None = None) -> dict | None:
    for v in state.values():
        if isinstance(v, dict) and v.get("__typename") == "Event" and (
            event_id is None or str(v.get("id")) == event_id
        ):
            return v
    return None


def parse_meetup_event(state: dict, e: dict, now: datetime) -> PageInfo:
    info = PageInfo(
        description=str(e.get("description") or ""),
        title=str(e.get("title") or ""),
        start=parse_dt(e.get("dateTime")),
        end=parse_dt(e.get("endTime")),
    )
    etype = str(e.get("eventType") or "").upper()
    if etype:
        info.in_person = etype != "ONLINE"
    venue = state.get((e.get("venue") or {}).get("__ref", ""), {})
    if venue:
        info.venue = ", ".join(p for p in [venue.get("name"), venue.get("address")] if p)

    fee = e.get("feeSettings")
    if isinstance(fee, dict) and fee.get("amount") is not None:
        info.price = (float(fee["amount"]), str(fee.get("currency") or "").upper())
    elif fee is None:
        info.price = (0.0, "")   # Meetup events without feeSettings are free

    limit = e.get("maxTickets") or 0
    going = _rsvp_count(e, "YES")
    waiting = _rsvp_count(e, "WAITLIST") or 0
    if limit and going is not None:
        info.spots_left = max(limit - going, 0)

    # Some groups register on lu.ma instead (the Meetup page is only a pointer).
    m = _LUMA_LINK.search(info.description)
    if m:
        info.signup_url = m.group(0)

    settings = e.get("rsvpSettings") or {}
    close = parse_dt(settings.get("rsvpCloseTime"))
    start = parse_dt(e.get("dateTime"))
    status = str(e.get("status") or "").upper()
    if status in ("CANCELLED", "CANCELED"):
        info.availability = "cancelled"
    elif status not in ("ACTIVE", ""):
        info.availability = "closed"          # PAST / DRAFT / ...
    elif start and start < now - timedelta(hours=2):
        info.availability = "started"
    elif "Closed" in str(settings.get("__typename", "")) or (close and close < now):
        info.availability = "closed"
    elif limit and going is not None and going >= limit:
        info.availability = "waitlist"
    else:
        info.availability = "open"
    return info


def parse_meetup(html: str, url: str, now: datetime) -> PageInfo | None:
    m = _NEXT_DATA.search(html)
    if not m:
        return None
    try:
        state = json.loads(m.group(1))["props"]["pageProps"]["__APOLLO_STATE__"]
    except (KeyError, TypeError, json.JSONDecodeError):
        return None
    idm = _MEETUP_ID.search(url)
    e = meetup_event_from_state(state, idm.group(1) if idm else None)
    return parse_meetup_event(state, e, now) if e else None


# ── generic schema.org (Eventbrite, anything else) ──────────────────────────
def parse_jsonld(html: str, now: datetime) -> PageInfo | None:
    objs = [o for o in iter_jsonld(html) if as_type(o, "Event")]
    if not objs:
        return None
    obj = objs[0]
    info = PageInfo(
        description=str(obj.get("description") or ""),
        title=str(obj.get("name") or ""),
        start=parse_dt(obj.get("startDate")),
        end=parse_dt(obj.get("endDate")),
    )
    mode = str(obj.get("eventAttendanceMode") or "").lower()
    if mode:
        info.in_person = "online" not in mode or "mixed" in mode
    from .collectors._jsonld import event_from_jsonld

    parsed = event_from_jsonld(obj, "page")
    if parsed is not None:
        info.venue = parsed.venue
        if parsed.raw_price is not None:
            info.price = parsed.raw_price
    info.availability = "open"

    if any(s in str(obj.get("eventStatus") or "").lower() for s in _CLOSED_STATUS):
        info.availability = "cancelled"
        return info
    offers = obj.get("offers") or []
    if isinstance(offers, dict):
        offers = [offers]
    for off in offers:
        if not isinstance(off, dict):
            continue
        if any(a in str(off.get("availability") or "").lower() for a in _CLOSED_AVAIL):
            info.availability = "full"
        for key in ("validThrough", "availabilityEnds"):
            deadline = parse_dt(off.get(key))
            if deadline and deadline < now:
                info.availability = "closed"
    start = parse_dt(obj.get("startDate"))
    if start and start < now - timedelta(hours=2):
        info.availability = "started"
    elif info.availability == "open":
        # Eventbrite's JSON-LD carries no stock; its embedded state does.
        sales = _EB_SALES.search(html)
        if sales:
            info.availability = _EB_STATUS.get(sales.group(1), "open")
    return info


_EB_SALES = re.compile(r'"salesStatus":\{"salesStatus":"(\w+)"')
_EB_STATUS = {"sold_out": "full", "sales_ended": "closed", "cancelled": "cancelled", "unavailable": "closed"}


# ── fetch + apply ───────────────────────────────────────────────────────────
_HOST_SLOTS: dict[str, threading.Semaphore] = {}
_SLOTS_LOCK = threading.Lock()


def _slot(url: str) -> threading.Semaphore:
    """At most 3 requests in flight per site, whatever fetch_workers is."""
    host = urlparse(url).netloc.lower().removeprefix("www.")
    with _SLOTS_LOCK:
        return _HOST_SLOTS.setdefault(host, threading.Semaphore(3))


def _get(client: httpx.Client, url: str) -> httpx.Response | None:
    for attempt in (1, 2, 3):
        try:
            with _slot(url):
                resp = client.get(url)
        except httpx.HTTPError as exc:
            log.debug("details %s: %s (try %d)", url, type(exc).__name__, attempt)
            time.sleep(0.5 * attempt)
            continue
        if resp.status_code == 429:          # rate-limited: back off, then retry
            wait = resp.headers.get("retry-after", "")
            time.sleep(min(float(wait), 20.0) if wait.replace(".", "").isdigit() else 3.0 * attempt)
            continue
        return resp
    log.debug("details %s: gave up", url)
    return None


def fetch_info(client: httpx.Client, url: str, now: datetime, ext_id: str = "") -> PageInfo | None:
    if ext_id.startswith("evt-"):
        resp = _get(client, f"https://api.lu.ma/event/get?event_api_id={ext_id}")
        if resp is not None and resp.status_code == 200:
            try:
                return parse_luma_api(resp.json(), now)
            except ValueError:
                pass
    resp = _get(client, url)
    if resp is None:
        return None
    if resp.status_code in (404, 410):
        return PageInfo(availability="closed")
    if resp.status_code != 200:
        return None
    if "meetup.com" in url:
        info = parse_meetup(resp.text, url, now)
        if info and info.signup_url:           # registration lives on lu.ma
            other = fetch_info(client, info.signup_url, now)
            if other and other.availability != "unknown":
                info.availability = other.availability
                info.spots_left = other.spots_left
        return info
    # a page that loaded but says nothing we can read is still worth caching
    if "lu.ma" in url or "luma.com" in url:
        return parse_luma(resp.text, now) or PageInfo()
    return parse_jsonld(resp.text, now) or PageInfo()


def apply_info(ev: Event, info: PageInfo, ctx: "Context") -> None:
    ev.details_fetched = True
    if len(info.description) > len(ev.description):
        ev.description = info.description[:4000]
    if info.availability != "unknown" or ev.availability == "unknown":
        ev.availability = info.availability
    ev.spots_left = info.spots_left if info.spots_left is not None else ev.spots_left
    if info.in_person is not None:
        ev.in_person = info.in_person
    if info.venue and (not ev.venue or ev.venue == ev.organizer):
        ev.venue = info.venue
    if info.signup_url:
        ev.url = info.signup_url
    if info.start and not ev.start:
        ev.start = info.start
    if info.price is not None:
        amount, cur = info.price
        loc = ctx.location(ev.location)
        cur = cur or (loc.currency if loc else ctx.base_currency)
        ev.currency = cur
        ev.price = 0.0 if amount == 0 else ctx.to_base(float(amount), cur)
        ev.is_free = amount == 0


def fetch_details(
    events: list[Event],
    ctx: "Context",
    store: "Store | None" = None,
    *,
    workers: int = 6,
    use_cache: bool = True,
) -> dict[str, int]:
    """Fill in page-level details for every fetchable, not-yet-fetched event.
    With `use_cache`, pages read in the last `details_cache_hours` come from the
    state database instead of the network (and the event is marked
    `details_cached`, so the shortlist can be re-checked fresh)."""
    todo = [ev for ev in events if is_fetchable(ev) and not ev.details_fetched]
    if not todo:
        return {}
    max_age = float(ctx.get("details_cache_hours", 72))
    fresh: list[Event] = []
    hits = 0
    for ev in todo:
        cached = store.cached_details(ev.url, max_age) if (store and use_cache) else None
        if cached is not None:
            apply_info(ev, _info_from_dict(cached), ctx)
            ev.details_cached = True
            hits += 1
        else:
            fresh.append(ev)
    now = datetime.now(timezone.utc)
    failed = 0
    results: list[PageInfo | None] = []
    if fresh:
        with httpx.Client(
            headers={"User-Agent": _UA, "Accept-Language": "en;q=0.9,*;q=0.5"},
            timeout=httpx.Timeout(15.0),
            follow_redirects=True,
        ) as client:
            def one(ev: Event) -> PageInfo | None:
                try:
                    return fetch_info(client, ev.url, now, ev.ext_id)
                except Exception as exc:  # noqa: BLE001 - never let one page sink the run
                    log.debug("details %s failed: %s", ev.url, exc)
                    return None

            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(one, fresh))
    to_cache = []
    for ev, info in zip(fresh, results):
        if info is None:
            failed += 1
            continue
        url = ev.url
        apply_info(ev, info, ctx)
        ev.details_cached = False
        to_cache.append((url, _info_to_dict(info)))
    if store and to_cache:
        store.cache_details(to_cache)
    log.info("details: %d pages read, %d from cache, %d failed", len(fresh), hits, failed)
    return {"fetched": len(fresh), "cached": hits, "failed": failed}
