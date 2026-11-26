"""SQLite state: what was delivered, which locations already had their first
look ahead, and a cache of event pages so a daily run doesn't re-read hundreds
of pages it read yesterday."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .models import Event

_SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    uid         TEXT PRIMARY KEY,
    title       TEXT,
    url         TEXT,
    source      TEXT,
    start       TEXT,
    score       REAL,
    first_seen  TEXT,
    sent_at     TEXT
);
CREATE TABLE IF NOT EXISTS locations_state (
    location        TEXT PRIMARY KEY,
    bootstrapped_at TEXT
);
CREATE TABLE IF NOT EXISTS details_cache (
    url         TEXT PRIMARY KEY,
    fetched_at  TEXT,
    info        TEXT
);
"""
# columns added after the first release; existing databases are migrated in place
_SEEN_EXTRA = {
    "end_at": "TEXT", "venue": "TEXT", "location": "TEXT", "topic": "TEXT",
    "price_label": "TEXT", "organizer": "TEXT", "keywords": "TEXT",
}


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(_SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(seen)")}
        for col, typ in _SEEN_EXTRA.items():
            if col not in cols:
                self.db.execute(f"ALTER TABLE seen ADD COLUMN {col} {typ}")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── sent / seen ────────────────────────────────────────────────────────
    def already_sent(self, uid: str) -> bool:
        row = self.db.execute("SELECT sent_at FROM seen WHERE uid = ?", (uid,)).fetchone()
        return bool(row and row[0])

    def mark_sent(self, events: Iterable[Event]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for ev in events:
            self.db.execute(
                """
                INSERT INTO seen (uid, title, url, source, start, score, first_seen, sent_at,
                                  end_at, venue, location, topic, price_label, organizer, keywords)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO UPDATE SET
                    sent_at = excluded.sent_at, score = excluded.score, url = excluded.url,
                    end_at = excluded.end_at, venue = excluded.venue, location = excluded.location,
                    topic = excluded.topic, price_label = excluded.price_label,
                    organizer = excluded.organizer, keywords = excluded.keywords
                """,
                (
                    ev.uid, ev.title, ev.url, ev.source,
                    ev.start.isoformat() if ev.start else None,
                    ev.score, now, now,
                    ev.end.isoformat() if ev.end else None,
                    ev.venue, ev.location, ev.topic, ev.price_label, ev.organizer,
                    ", ".join(ev.matched_keywords[:6]),
                ),
            )
            for uid in ev.folded_uids:
                self.db.execute(
                    "INSERT INTO seen (uid, title, url, source, first_seen, sent_at, location) VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(uid) DO UPDATE SET sent_at = excluded.sent_at",
                    (uid, ev.title, ev.url, ev.source, now, now, ev.location),
                )
        self.db.commit()

    def record_seen(self, events: Iterable[Event]) -> None:
        """Log that we encountered these events (not necessarily sent)."""
        now = datetime.now(timezone.utc).isoformat()
        for ev in events:
            self.db.execute(
                """
                INSERT INTO seen (uid, title, url, source, start, score, first_seen, location)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uid) DO NOTHING
                """,
                (ev.uid, ev.title, ev.url, ev.source, ev.start.isoformat() if ev.start else None, ev.score, now, ev.location),
            )
        self.db.commit()

    def upcoming_sent(self, locations: list[str] | None = None) -> list[dict]:
        """Every delivered event that hasn't happened yet - for the calendar / file exports."""
        now = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
        rows = self.db.execute(
            """SELECT uid, title, url, start, end_at, venue, location, topic, price_label, organizer, score, keywords
               FROM seen WHERE sent_at IS NOT NULL AND start >= ? ORDER BY start""",
            (now,),
        ).fetchall()
        keys = ["uid", "title", "url", "start", "end", "venue", "location", "topic", "price_label", "organizer", "score", "keywords"]
        out = [dict(zip(keys, r)) for r in rows]
        if locations:
            out = [r for r in out if (r["location"] or "") in locations or not r["location"]]
        return out

    # ── first look ahead per location ──────────────────────────────────────
    def bootstrapped(self, location: str) -> bool:
        row = self.db.execute("SELECT bootstrapped_at FROM locations_state WHERE location = ?", (location,)).fetchone()
        return bool(row and row[0])

    def mark_bootstrapped(self, locations: Iterable[str]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for loc in locations:
            self.db.execute(
                "INSERT INTO locations_state (location, bootstrapped_at) VALUES (?, ?) "
                "ON CONFLICT(location) DO UPDATE SET bootstrapped_at = excluded.bootstrapped_at",
                (loc, now),
            )
        self.db.commit()

    def reset_location(self, location: str) -> None:
        self.db.execute("DELETE FROM locations_state WHERE location = ?", (location,))
        self.db.commit()

    # ── page cache ─────────────────────────────────────────────────────────
    def cached_details(self, url: str, max_age_hours: float) -> dict | None:
        row = self.db.execute("SELECT fetched_at, info FROM details_cache WHERE url = ?", (url,)).fetchone()
        if not row:
            return None
        try:
            fetched = datetime.fromisoformat(row[0])
        except ValueError:
            return None
        if datetime.now(timezone.utc) - fetched > timedelta(hours=max_age_hours):
            return None
        return json.loads(row[1])

    def cache_details(self, items: Iterable[tuple[str, dict]]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for url, info in items:
            self.db.execute(
                "INSERT INTO details_cache (url, fetched_at, info) VALUES (?, ?, ?) "
                "ON CONFLICT(url) DO UPDATE SET fetched_at = excluded.fetched_at, info = excluded.info",
                (url, now, json.dumps(info, default=str)),
            )
        # keep the cache from growing forever
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        self.db.execute("DELETE FROM details_cache WHERE fetched_at < ?", (cutoff,))
        self.db.commit()
