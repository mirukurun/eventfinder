from __future__ import annotations

import abc
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import httpx

from ..log import get_logger
from ..models import Event

if TYPE_CHECKING:
    from ..config import Context
    from ..registry import Location

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

REGISTRY: dict[str, type["Collector"]] = {}


def register(cls: type["Collector"]) -> type["Collector"]:
    REGISTRY[cls.name] = cls
    return cls


def http_client(timeout: float = 20.0, accept_language: str = "en") -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": UA, "Accept-Language": f"{accept_language},en;q=0.8"},
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
    )


class Collector(abc.ABC):
    """One way of finding events. A collector gets the resolved Context:

      self.locations  every configured Location
      self.items      sources listed for this collector (registry + user `sources.add`);
                      each may carry `_location` (a Location.id) and its own options
      self.opts       collector options (sources/platforms.yaml, then `sources.options`)
      self.search     search terms from the chosen spheres
    """

    name: str = "base"

    def __init__(self, ctx: "Context"):
        self.ctx = ctx
        self.opts = ctx.options.get(self.name, {}) or {}
        self.items = ctx.items.get(self.name, []) or []
        self.search = ctx.search.get(self.name, []) or []
        self.locations = ctx.locations
        self.log = get_logger(f"collectors.{self.name}")
        self.now = datetime.now(timezone.utc)
        self.until = self.now + timedelta(days=ctx.horizon_days)

    def client(self, timeout: float = 20.0) -> httpx.Client:
        return http_client(timeout)

    def get(self, client: httpx.Client, url: str, *, tries: int = 2, **kw) -> httpx.Response | None:
        """GET with a retry; None on failure (logged, never raised)."""
        for attempt in range(1, tries + 1):
            try:
                resp = client.get(url, **kw)
            except httpx.HTTPError as exc:
                self.log.debug("%s: %s (try %d)", url, type(exc).__name__, attempt)
                time.sleep(attempt)
                continue
            if resp.status_code == 200:
                return resp
            if resp.status_code in (404, 410):
                self.log.warning("%s -> HTTP %d", url, resp.status_code)
                return None
            self.log.debug("%s -> HTTP %d (try %d)", url, resp.status_code, attempt)
            time.sleep(attempt)
        return None

    def item_location(self, item: dict) -> "Location | None":
        return self.ctx.location(item.get("_location", "")) if item.get("_location") else None

    @abc.abstractmethod
    def collect(self) -> list[Event]:
        ...

    def safe_collect(self) -> list[Event]:
        t0 = time.time()
        try:
            events = self.collect()
            self.log.info("collected %d events (%.0fs)", len(events), time.time() - t0)
            return events
        except Exception as exc:  # noqa: BLE001 - one bad source must not kill the run
            self.log.warning("failed: %s: %s", type(exc).__name__, exc)
            return []
