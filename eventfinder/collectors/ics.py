from __future__ import annotations

from datetime import date, datetime

from icalendar import Calendar

from ..models import Event
from ..normalize import parse_dt
from .base import Collector, register


@register
class IcsCollector(Collector):
    """iCalendar (.ics) feeds - universities, museums, libraries, civic calendars,
    lu.ma and Google calendars all publish them. WordPress "The Events Calendar"
    sites have one at /?ical=1 (but prefer `wp_events` there).

        - { collector: ics, name: "KTH", url: "https://.../calendar.ics", free: true }
    """

    name = "ics"

    def collect(self) -> list[Event]:
        out: list[Event] = []
        with self.client() as client:
            for feed in self.items:
                url = str(feed.get("url") or "")
                if not url:
                    continue
                label = str(feed.get("name", ""))
                assume_free = bool(feed.get("free", False))
                loc = self.item_location(feed)
                try:
                    resp = client.get(url)
                    resp.raise_for_status()
                    cal = Calendar.from_ical(resp.content)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("feed %s failed: %s", url, exc)
                    continue
                n = 0
                for comp in cal.walk("VEVENT"):
                    ev = self._from_vevent(comp, label or url, assume_free)
                    if ev and not (ev.start and ev.start > self.until):
                        hit = self.ctx.locate(ev.venue)
                        ev.location = (loc.id if loc else "") or (hit.id if hit else "")
                        ev.boost = float(feed.get("boost", 0.0))
                        ev.topic_hint = str(feed.get("topic", ""))
                        out.append(ev)
                        n += 1
                self.log.debug("%s -> %d events", label or url, n)
        return out

    def _from_vevent(self, comp, label: str, assume_free: bool) -> Event | None:
        title = str(comp.get("SUMMARY", "")).strip()
        if not title:
            return None
        label_is_url = label.startswith("http")
        url = str(comp.get("URL", "")).strip() or (label if label_is_url else "")
        source = "ics" if (not label or label_is_url) else f"ics:{label}"
        dtstart = comp.get("DTSTART")
        raw = getattr(dtstart, "dt", dtstart)
        return Event(
            title=title,
            url=url,
            source=source,
            start=_dt(dtstart),
            end=_dt(comp.get("DTEND")),
            time_known=isinstance(raw, datetime),
            venue=str(comp.get("LOCATION", "")).strip(),
            description=str(comp.get("DESCRIPTION", "")).strip()[:1500],
            raw_price=(0.0, "") if assume_free else None,
            is_free=assume_free,
            category=str(comp.get("CATEGORIES", "")).strip(),
        )


def _dt(value) -> datetime | None:
    if value is None:
        return None
    raw = getattr(value, "dt", value)
    if isinstance(raw, datetime):
        return parse_dt(raw)
    if isinstance(raw, date):
        return parse_dt(datetime(raw.year, raw.month, raw.day))
    return parse_dt(str(raw))
