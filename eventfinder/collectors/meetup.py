from __future__ import annotations

import json
import re
from datetime import timedelta
from urllib.parse import quote, quote_plus

from ..models import Event
from ..normalize import has_clock_time, local_tz, parse_dt
from .base import Collector, register
from ._jsonld import as_type, deep_find_events, iter_jsonld

_NEXT_DATA = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.DOTALL
)


@register
class MeetupCollector(Collector):
    """Meetup's API is paywalled, but every public page embeds the data it renders
    from (Apollo state in __NEXT_DATA__): event type (in person / online), venue,
    fee, RSVP limit. Per location:

      * the in-person "find events" page, walked in date windows
        (`window_days`, default 21) so the whole horizon is covered, not just
        the next few days
      * keyword searches - the `meetup` search terms of your spheres - over the
        whole horizon. Noisy; everything still has to clear min_score
      * groups (`items`): niche communities read directly; these rarely rank in
        a generic search.  - { collector: meetup, group: stockholm-mlops-community, boost: 2.5 }
    """

    name = "meetup"

    def collect(self) -> list[Event]:
        out: dict[str, Event] = {}
        window = max(int(self.opts.get("window_days", 21)), 1)
        with self.client(30.0) as client:
            for loc in self.locations:
                tz = local_tz(loc.timezone)
                base = f"https://www.meetup.com/find/?location={quote(loc.meetup)}&source=EVENTS&eventType=inPerson"
                cursor = self.now
                while cursor < self.until:
                    stop = min(cursor + timedelta(days=window), self.until)
                    self._page(client, base + _range(cursor, stop, tz), out, boost=0.0, organizer="", location=loc.id)
                    cursor = stop
                for kw in self.search:
                    url = f"{base}&keywords={quote_plus(str(kw))}" + _range(self.now, self.until, tz)
                    self._page(client, url, out, boost=0.0, organizer="", location=loc.id)
            for g in self.items:
                name = str(g.get("group") or g.get("name") or "").strip("/")
                if not name:
                    continue
                loc = self.item_location(g)
                self._page(
                    client,
                    f"https://www.meetup.com/{name}/events/",
                    out,
                    boost=float(g.get("boost", 0.0)),
                    organizer=str(g.get("label", "")),
                    only_group=name,   # the page also lists other groups' events
                    topic=str(g.get("topic", "")),
                    location=loc.id if loc else "",
                )
        return list(out.values())

    # ── fetching ────────────────────────────────────────────────────────────
    def _page(
        self,
        client,
        url: str,
        out: dict[str, Event],
        *,
        boost: float,
        organizer: str,
        only_group: str = "",
        topic: str = "",
        location: str = "",
    ):
        html = self._get(client, url)
        if html is None:
            return
        # Meetup answers a missing/renamed group with HTTP 200, so a wrong urlname
        # would otherwise look like "no events coming up" forever.
        if only_group and ("Group not found" in html or "group you're looking for doesn't exist" in html):
            self.log.warning("meetup group %r not found (renamed or deleted?) - fix its urlname in config", only_group)
            return
        found: list[Event] = []
        state = self._apollo(html)
        if state:
            found = self._from_state(state, organizer, only_group)
        # The fallbacks can't tell one group's events from the "also nearby" ones a
        # group page lists, so a group with nothing coming up stays empty.
        if not found and not only_group:
            found = self._fallback(html)
        for ev in found:
            if ev.start and ev.start > self.until:
                continue
            ev.location = location or (self.ctx.locate(ev.venue).id if self.ctx.locate(ev.venue) else "")
            ev.boost = max(ev.boost, boost)
            ev.topic_hint = ev.topic_hint or topic
            prev = out.get(ev.url)
            if prev is None or ev.boost > prev.boost:
                out[ev.url] = ev
        self.log.debug("%s -> %d events", url, len(found))

    def _fallback(self, html: str) -> list[Event]:
        """No Apollo state: try schema.org JSON-LD, then any event-shaped JSON."""
        found = [
            ev
            for obj in iter_jsonld(html)
            if as_type(obj, "Event") and (ev := self._from_jsonld(obj))
        ]
        if found:
            return found
        m = _NEXT_DATA.search(html)
        if not m:
            return []
        try:
            blob = json.loads(m.group(1))
        except json.JSONDecodeError:
            return []
        return [ev for node in deep_find_events(blob) if (ev := self._from_loose(node))]

    def _get(self, client, url: str) -> str | None:
        resp = self.get(client, url, tries=3)
        return resp.text if resp is not None else None

    # ── parsing ─────────────────────────────────────────────────────────────
    @staticmethod
    def _apollo(html: str) -> dict | None:
        m = _NEXT_DATA.search(html)
        if not m:
            return None
        try:
            return json.loads(m.group(1))["props"]["pageProps"]["__APOLLO_STATE__"]
        except (KeyError, TypeError, json.JSONDecodeError):
            return None

    def _from_state(self, state: dict, organizer: str, only_group: str = "") -> list[Event]:
        from datetime import datetime, timezone

        from ..details import parse_meetup_event  # lazy: details imports this package

        now = datetime.now(timezone.utc)
        events: list[Event] = []
        for e in state.values():
            if not (isinstance(e, dict) and e.get("__typename") == "Event"):
                continue
            title = str(e.get("title") or "").strip()
            url = str(e.get("eventUrl") or "")
            if not title or not url or str(e.get("status") or "ACTIVE").upper() != "ACTIVE":
                continue
            group = state.get((e.get("group") or {}).get("__ref", ""), {})
            if only_group and str(group.get("urlname") or "").lower() != only_group.lower():
                continue
            info = parse_meetup_event(state, e, now)
            raw_start = e.get("dateTime")
            ev = Event(
                title=title,
                url=url,
                source=self.name,
                start=parse_dt(raw_start),
                end=parse_dt(e.get("endTime")),
                time_known=has_clock_time(raw_start),
                venue=info.venue,
                description=info.description[:1500],
                category="meetup",
                organizer=organizer or str(group.get("name") or ""),
                in_person=info.in_person,
            )
            if info.price is not None:
                ev.raw_price = info.price
                ev.is_free = info.price[0] == 0
            ev.availability = info.availability
            events.append(ev)
        return events

    def _from_jsonld(self, obj: dict) -> Event | None:
        url = obj.get("url") or ""
        name = (obj.get("name") or "").strip()
        if not url or not name:
            return None
        loc = obj.get("location") or {}
        if isinstance(loc, list):
            loc = loc[0] if loc else {}
        venue = loc.get("name", "") if isinstance(loc, dict) else ""
        desc = obj.get("description") or ""
        return Event(
            title=name,
            url=url,
            source=self.name,
            start=parse_dt(obj.get("startDate")),
            end=parse_dt(obj.get("endDate")),
            time_known=has_clock_time(obj.get("startDate")),
            venue=str(venue),
            description=str(desc)[:1500],
            category="meetup",
        )

    def _from_loose(self, node: dict) -> Event | None:
        def pick(*names):
            for n in names:
                for k, v in node.items():
                    if k.lower() == n and v:
                        return v
            return None

        name = pick("title", "name")
        url = pick("eventurl", "url", "link")
        if not name or not url:
            return None
        if isinstance(url, str) and url.startswith("/"):
            url = "https://www.meetup.com" + url
        group = pick("groupname", "group")
        if isinstance(group, dict):
            group = group.get("name", "")
        raw_start = pick("datetime", "starttime", "startdate", "date")
        return Event(
            title=str(name).strip(),
            url=str(url),
            source=self.name,
            start=parse_dt(raw_start),
            time_known=has_clock_time(raw_start) or str(raw_start or "").isdigit(),
            venue=str(group or ""),
            description=str(pick("description") or "")[:1500],
            category="meetup",
        )


def _range(start, stop, tz) -> str:
    fmt = lambda d: quote(d.astimezone(tz).replace(microsecond=0).isoformat())
    return f"&dateRange=custom&customStartDate={fmt(start)}&customEndDate={fmt(stop)}"
