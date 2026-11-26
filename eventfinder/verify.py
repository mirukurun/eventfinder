"""Drop events the page itself says you can't join: waitlist-only, sold out,
registration closed, cancelled/postponed, already started.

The page-level reading is done by `details.py` (one request per event, which
also supplies the full description used for scoring). This module only decides
what to do with the result.
"""
from __future__ import annotations

from .log import get_logger
from .models import Event

log = get_logger("verify")

_LABEL = {
    "waitlist": "waitlist only",
    "full": "sold out",
    "closed": "registration closed",
    "cancelled": "cancelled/postponed",
    "started": "already started",
}


def open_only(events: list[Event], *, keep_waitlist: bool = False) -> tuple[list[Event], dict[str, int]]:
    """Keep events you can still sign up for. `unknown` (page didn't load or isn't
    a source we can read) is kept: better a false positive than a missed event.
    `keep_waitlist` (config filters.keep_waitlist) keeps waitlist-only events."""
    kept: list[Event] = []
    dropped: dict[str, int] = {}
    for ev in events:
        if ev.can_attend or (keep_waitlist and ev.availability == "waitlist"):
            kept.append(ev)
            continue
        reason = _LABEL.get(ev.availability, ev.availability)
        dropped[reason] = dropped.get(reason, 0) + 1
        log.info("drop (%s): %s", reason, ev.title[:70])
    return kept, dropped
