from __future__ import annotations

import re
from collections import defaultdict

from .models import Event

# Extra hits inside one group add only a little: a long description that
# mentions "networking" five times is not five times as relevant.
_EXTRA_HIT = 0.25
_MAX_EXTRA_HITS = 3
# What the event is mostly about decides its score; other topics it also touches
# count for a third. Without this, a long description that name-drops "founder",
# "AI" and "networking" outranks a short, on-point marketing seminar.
_OTHER_TOPICS = 0.35
# A keyword in the *title* says what the event is about; one in the body may be
# incidental.
_TITLE_BONUS = 1.0


class KeywordScorer:
    """Relevance from interest keywords found in the event's text.

    Per group: the first hit counts in full, each further hit adds a quarter
    (max 3). Across groups: the strongest group counts in full, the rest at
    `_OTHER_TOPICS`. Negative groups (exclude / code_heavy) apply once each.
    Multi-word keywords match as phrases; single words match on word boundaries
    so 'ai' doesn't fire inside 'chair'."""

    def __init__(self, triples: list[tuple[str, float, str]], topics: dict[str, str] | None = None):
        self.topics = topics or {}
        self.matchers: list[tuple[re.Pattern[str], float, str, str]] = []
        for kw, weight, group in triples:
            kw = kw.strip().lower()
            if not kw:
                continue
            pattern = re.compile(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", re.IGNORECASE)
            self.matchers.append((pattern, weight, kw, group))

    def score(self, ev: Event) -> tuple[float, list[str], str]:
        text = ev.haystack()
        title = ev.title.lower()
        by_group: dict[str, list[tuple[float, str]]] = defaultdict(list)
        title_hits: list[str] = []
        for pattern, weight, kw, group in self.matchers:
            if pattern.search(text):
                by_group[group].append((weight, kw))
                if weight > 0 and pattern.search(title):
                    title_hits.append(kw)

        penalty = 0.0
        strengths: dict[str, float] = {}
        hits: list[tuple[float, str]] = []
        for group, group_hits in by_group.items():
            weight = group_hits[0][0]
            if weight < 0:
                penalty += weight
                continue
            extra = min(len(group_hits) - 1, _MAX_EXTRA_HITS)
            strengths[group] = weight * (1 + _EXTRA_HIT * extra)
            hits.extend(group_hits)

        total = penalty
        topic = ""
        if strengths:
            best = max(strengths, key=strengths.get)
            total += strengths[best] + _OTHER_TOPICS * (sum(strengths.values()) - strengths[best])
            topic = self.topics.get(best, "")
        if title_hits:
            total += _TITLE_BONUS

        hits.sort(key=lambda h: (h[1] not in title_hits, -h[0]))
        return round(total, 2), [kw for _, kw in hits], topic

    def apply(self, events: list[Event]) -> list[Event]:
        for ev in events:
            ev.score, ev.matched_keywords, ev.topic = self.score(ev)
        return events
