"""Collectors register themselves in base.REGISTRY on import."""

from . import (  # noqa: F401
    allevents,
    bevy,
    confs_tech,
    event_urls,
    eventbrite,
    foundercal,
    ics,
    jsonld_pages,
    linked_pages,
    linkedevents,
    luma,
    meetup,
    opendatasoft,
    web_search,
    wp_events,
)
from .base import REGISTRY, Collector

__all__ = ["REGISTRY", "Collector"]
