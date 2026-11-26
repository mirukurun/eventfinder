"""Search-engine discovery, including LinkedIn events.

Builds queries from your locations x the `web_search` terms of your spheres
("AI meetup Berlin December", "site:linkedin.com/events marketing Berlin"),
sends them to a search API, and turns the results into events:

  * any result page that carries schema.org Event data -> read from the page
  * linkedin.com/events/... results -> LinkedIn shows event pages only to
    logged-in users, so the event is built from the search result itself
    (title + the date in the snippet). You open the link in your own browser,
    where you are logged in. Nothing logs in to LinkedIn on your behalf.

Backends (the first one with credentials is used, or set `backend:`):
    brave       BRAVE_API_KEY            https://api.search.brave.com (free tier)
    google      GOOGLE_API_KEY + GOOGLE_CSE_ID   Programmable Search (100 queries/day free)
    serper      SERPER_API_KEY           https://serper.dev (free credits)
    searxng     SEARXNG_URL              your own SearXNG instance (JSON format enabled)

Without any of these the collector is skipped. AI agents can run the same
queries with their own web search instead: `run.py queries` prints them and
`run.py add <url>` stores what they find (see AGENTS.md).
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from dateutil import parser as dateparser

from ..models import Event
from ..normalize import local_tz
from ..registry import registry_city_pattern
from .base import Collector, register
from ._jsonld import as_type, event_from_jsonld, iter_jsonld

_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_DATE_PATTERNS = [
    re.compile(rf"\b(\d{{1,2}})\.?\s+({_MONTHS})[a-z]*\.?,?\s+(20\d\d)\b", re.I),          # 9 Dec 2026
    re.compile(rf"\b({_MONTHS})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I),  # Dec 9, 2026
    re.compile(r"\b(20\d\d)-(\d{2})-(\d{2})\b"),                                            # 2026-12-09
]
_TIME = re.compile(r"\b(\d{1,2}):(\d{2})\s*(am|pm)?\b", re.I)
_LI_EVENT = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/events/[^\s?#]+", re.I)

DEFAULT_TEMPLATES = ["{term} {city} {month} {year}", "{term} {city}"]
LINKEDIN_TEMPLATES = ["site:linkedin.com/events {term} {city}"]


def build_queries(ctx, terms: list[str], templates: list[str], linkedin_templates: list[str], months: int = 3) -> list[tuple[str, str]]:
    """(query, location id) for every location x term x template."""
    now = datetime.now(timezone.utc)
    month_names = [(now + timedelta(days=30 * i)).strftime("%B %Y").split() for i in range(months)]
    out: list[tuple[str, str]] = []
    for loc in ctx.locations:
        for term in terms:
            for tpl in templates:
                if "{month}" in tpl:
                    for mname, year in month_names:
                        out.append((tpl.format(term=term, city=loc.city, month=mname, year=year, country=loc.country_name), loc.id))
                else:
                    out.append((tpl.format(term=term, city=loc.city, month="", year="", country=loc.country_name).strip(), loc.id))
            for tpl in linkedin_templates:
                out.append((tpl.format(term=term, city=loc.city, country=loc.country_name), loc.id))
    return list(dict.fromkeys(out))


def find_date(text: str, now: datetime) -> tuple[datetime | None, bool]:
    """A date (and whether a clock time came with it) written somewhere in a snippet."""
    for rx in _DATE_PATTERNS:
        m = rx.search(text or "")
        if not m:
            continue
        try:
            day = dateparser.parse(m.group(0), fuzzy=True)
        except (ValueError, OverflowError):
            continue
        t = _TIME.search(text[m.end(): m.end() + 40])
        time_known = False
        if t:
            hour, minute = int(t.group(1)), int(t.group(2))
            if t.group(3) and t.group(3).lower() == "pm" and hour < 12:
                hour += 12
            if hour < 24:
                day = day.replace(hour=hour, minute=minute)
                time_known = True
        return day.replace(tzinfo=day.tzinfo or timezone.utc), time_known
    return None, False


@register
class WebSearchCollector(Collector):
    name = "web_search"

    # ── backends ────────────────────────────────────────────────────────────
    def backend(self) -> str:
        want = str(self.opts.get("backend", "auto"))
        have = {
            "brave": bool(os.environ.get("BRAVE_API_KEY")),
            "google": bool(os.environ.get("GOOGLE_API_KEY") and os.environ.get("GOOGLE_CSE_ID")),
            "serper": bool(os.environ.get("SERPER_API_KEY")),
            "searxng": bool(os.environ.get("SEARXNG_URL")),
        }
        if want != "auto":
            return want if have.get(want) else ""
        return next((b for b, ok in have.items() if ok), "")

    def search_api(self, client, backend: str, query: str) -> list[dict]:
        """[{url, title, snippet}] for one query."""
        n = int(self.opts.get("results_per_query", 10))
        try:
            if backend == "brave":
                r = client.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    params={"q": query, "count": n},
                    headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"], "Accept": "application/json"},
                )
                rows = (r.json().get("web") or {}).get("results") or []
                return [{"url": x.get("url"), "title": x.get("title"), "snippet": x.get("description", "")} for x in rows]
            if backend == "google":
                r = client.get(
                    "https://www.googleapis.com/customsearch/v1",
                    params={"key": os.environ["GOOGLE_API_KEY"], "cx": os.environ["GOOGLE_CSE_ID"], "q": query, "num": min(n, 10)},
                )
                return [{"url": x.get("link"), "title": x.get("title"), "snippet": x.get("snippet", "")} for x in r.json().get("items") or []]
            if backend == "serper":
                r = client.post(
                    "https://google.serper.dev/search",
                    json={"q": query, "num": n},
                    headers={"X-API-KEY": os.environ["SERPER_API_KEY"]},
                )
                return [{"url": x.get("link"), "title": x.get("title"), "snippet": x.get("snippet", "")} for x in r.json().get("organic") or []]
            if backend == "searxng":
                r = client.get(f"{os.environ['SEARXNG_URL'].rstrip('/')}/search", params={"q": query, "format": "json"})
                return [{"url": x.get("url"), "title": x.get("title"), "snippet": x.get("content", "")} for x in (r.json().get("results") or [])[:n]]
        except Exception as exc:  # noqa: BLE001
            self.log.warning("%s search failed for %r: %s", backend, query, exc)
        return []

    # ── collect ─────────────────────────────────────────────────────────────
    def queries(self) -> list[tuple[str, str]]:
        templates = self.opts.get("templates") or DEFAULT_TEMPLATES
        li = (self.opts.get("linkedin_templates") or LINKEDIN_TEMPLATES) if self.opts.get("linkedin", True) else []
        all_q = build_queries(self.ctx, self.search, templates, li)
        # Search APIs have small free quotas: run a rotating slice per day, so a
        # week of daily runs still covers every query.
        cap = int(self.opts.get("max_queries", 25))
        if len(all_q) <= cap:
            return all_q
        offset = (self.now.timetuple().tm_yday * cap) % len(all_q)
        return (all_q[offset:] + all_q[:offset])[:cap]

    def collect(self) -> list[Event]:
        backend = self.backend()
        if not backend:
            self.log.info("no search API key set (BRAVE_API_KEY / GOOGLE_API_KEY+GOOGLE_CSE_ID / SERPER_API_KEY / SEARXNG_URL) - skipped")
            return []
        queries = self.queries()
        out: dict[str, Event] = {}
        to_open: dict[str, str] = {}             # url -> location id
        with self.client(25.0) as client:
            for q, loc_id in queries:
                for hit in self.search_api(client, backend, q):
                    url = str(hit.get("url") or "")
                    if not url.startswith("http"):
                        continue
                    if _LI_EVENT.match(url):
                        ev = self.from_linkedin(hit, loc_id)
                        if ev:
                            out.setdefault(ev.url, ev)
                    elif not any(s in url for s in self.opts.get("skip_hosts") or []):
                        to_open.setdefault(url, loc_id)
            max_open = int(self.opts.get("max_pages_to_open", 40))
            elsewhere = registry_city_pattern()

            def read(item: tuple[str, str]) -> list[Event]:
                url, loc_id = item
                resp = self.get(client, url, tries=1)
                if resp is None or "html" not in resp.headers.get("content-type", ""):
                    return []
                found = []
                for obj in iter_jsonld(resp.text):
                    if as_type(obj, "Event"):
                        ev = event_from_jsonld(obj, f"{self.name}:{backend}", fallback_url=url)
                        if ev and ev.start and self.now - timedelta(hours=12) <= ev.start <= self.until:
                            hit = self.ctx.locate(ev.venue)
                            # a page listing events everywhere: drop those whose address
                            # names a city you didn't configure
                            if hit is None and elsewhere is not None and elsewhere.search(ev.venue or ""):
                                continue
                            ev.location = hit.id if hit else loc_id
                            found.append(ev)
                return found

            with ThreadPoolExecutor(max_workers=int(self.opts.get("workers", 6))) as pool:
                for evs in pool.map(read, list(to_open.items())[:max_open]):
                    for ev in evs:
                        out.setdefault(ev.url or ev.uid, ev)
        self.log.info("%s: %d queries, %d result pages opened", backend, len(queries), min(len(to_open), int(self.opts.get("max_pages_to_open", 40))))
        return list(out.values())

    def from_linkedin(self, hit: dict, loc_id: str) -> Event | None:
        title = re.sub(r"\s*[|\-–]\s*LinkedIn\s*$", "", str(hit.get("title") or "")).strip()
        snippet = str(hit.get("snippet") or "")
        start, time_known = find_date(f"{title} {snippet}", self.now)
        loc = self.ctx.location(loc_id)
        if start is not None and loc:
            start = start.replace(tzinfo=local_tz(loc.timezone))   # snippet times are local
        if not title or start is None or not (self.now - timedelta(hours=12) <= start <= self.until):
            return None
        online = bool(re.search(r"\bonline\b|\bvirtual\b|\bwebinar\b", f"{title} {snippet}", re.I))
        return Event(
            title=title,
            url=_LI_EVENT.match(str(hit["url"])).group(0),
            source="linkedin",
            start=start,
            time_known=time_known,
            venue="Online" if online else "",
            description=snippet,
            location=loc_id,
            in_person=False if online else None,
            category="linkedin",
        )
