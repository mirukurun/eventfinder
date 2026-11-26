from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

_WS = re.compile(r"\s+")
_NONWORD = re.compile(r"[^\w\s]", re.UNICODE)


def _slug(text: str) -> str:
    text = _NONWORD.sub(" ", (text or "").lower())
    return _WS.sub(" ", text).strip()


@dataclass
class Event:
    """One normalized event, produced by a collector and carried through the pipeline."""

    title: str
    url: str
    source: str
    collector: str = ""
    ext_id: str = ""                          # the source's own id (lu.ma api_id, ...), for API lookups
    location: str = ""                        # Location.id this event belongs to ("de-berlin")
    start: Optional[datetime] = None          # tz-aware
    end: Optional[datetime] = None
    time_known: bool = False                  # did the source give a clock time?
    venue: str = ""
    description: str = ""
    price: Optional[float] = None             # in the user's base currency; 0 == free, None == unknown
    is_free: bool = False
    currency: str = ""                        # currency the source quoted in (before conversion)
    raw_price: Optional[tuple] = None         # (amount, ISO currency) as the source gave it; converted by enrich()
    base_currency: str = "EUR"                # currency `price` is expressed in
    language: str = ""                        # ISO 639-1 code, "" == unknown
    category: str = ""
    image: str = ""
    organizer: str = ""                       # group / calendar / host name
    in_person: Optional[bool] = None          # None == source didn't say
    topic_hint: str = ""                      # topic the source vouches for (used when the keywords don't name one)
    boost: float = 0.0                        # per-source/per-group relevance bonus

    # registration state, filled in from the event's own page (see details.py)
    #   open | approval | waitlist | full | closed | cancelled | started | unknown
    availability: str = "unknown"
    spots_left: Optional[int] = None
    details_fetched: bool = False
    details_cached: bool = False              # details came from the local cache, not a fresh fetch
    host_company: str = ""                    # company that hosts / presents it (see config `companies`)
    more_dates: int = 0                       # later dates of the same recurring event, folded into this one
    folded_uids: list[str] = field(default_factory=list)   # their uids (marked sent with this one)

    # filled in by the pipeline
    score: float = 0.0
    matched_keywords: list[str] = field(default_factory=list)
    topic: str = ""                           # sphere id (ai | marketing | design | ...) or ""

    @property
    def uid(self) -> str:
        """Stable id for dedupe / seen-tracking. Same event from two sources still
        collides on title+day, which is what we want."""
        day = self.start.strftime("%Y-%m-%d") if self.start else "nodate"
        basis = f"{_slug(self.title)}|{day}"
        return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    @property
    def price_label(self) -> str:
        if self.is_free or self.price == 0:
            return "Free"
        if self.price is None:
            return "Price unknown"
        return f"~{self.price:.0f} {self.base_currency}"

    def haystack(self) -> str:
        return " ".join(
            [self.title, self.description, self.category, self.venue, self.organizer]
        ).lower()

    @property
    def can_attend(self) -> bool:
        """False when the event's own page says we can't just sign up."""
        return self.availability not in ("waitlist", "full", "closed", "cancelled", "started")
