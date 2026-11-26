"""Load the user's config.yaml and resolve it against the shared registry into a
`Context`: the locations, the chosen interest spheres, and, per collector, the
list of sources to read and the options to read them with.

User config lookup order: $EVENTFINDER_CONFIG, ./config.yaml, config.example.yaml.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .log import get_logger
from .registry import ROOT, Location, Sphere, list_spheres, load_platforms, resolve_locations, slugify

log = get_logger("config")

# Rough static rates: 1 unit of currency = N EUR. Only used to compare a listed
# price with your max_price; set `filters.currency_rates` to override.
RATES_TO_EUR: dict[str, float] = {
    "EUR": 1.0, "USD": 0.92, "GBP": 1.17, "CHF": 1.05, "SEK": 0.087, "NOK": 0.085,
    "DKK": 0.134, "ISK": 0.0067, "PLN": 0.23, "CZK": 0.040, "HUF": 0.0025,
    "RON": 0.20, "BGN": 0.51, "RSD": 0.0085, "UAH": 0.022, "TRY": 0.026,
    "MDL": 0.052, "ALL": 0.010, "MKD": 0.016, "BAM": 0.51, "GEL": 0.34,
}

# Every collector the pipeline knows, in the order they run.
COLLECTORS = [
    "luma", "meetup", "eventbrite", "allevents", "foundercal", "bevy", "confs_tech", "web_search",
    "linkedevents", "opendatasoft", "wp_events", "linked_pages", "jsonld_pages", "ics", "event_urls",
]
# Collectors that search a platform for every location (vs. reading listed sources only).
PLATFORM_COLLECTORS = {"luma", "meetup", "eventbrite", "allevents", "foundercal", "bevy", "confs_tech", "web_search"}

# Sources added by `run.py add` / an AI agent. Kept apart from config.yaml so that
# file's comments survive; merged into `sources.add`.
MY_SOURCES = ROOT / "my_sources.yaml"


def load_my_sources() -> list[dict]:
    if not MY_SOURCES.exists():
        return []
    data = yaml.safe_load(MY_SOURCES.read_text(encoding="utf-8")) or {}
    return [dict(x) for x in (data.get("sources") or []) if isinstance(x, dict)]


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (no dependency). Does not override existing env vars."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def config_path() -> Path:
    env = os.environ.get("EVENTFINDER_CONFIG")
    if env:
        return Path(env).expanduser().resolve()
    for p in (ROOT / "config.yaml", ROOT / "config.example.yaml"):
        if p.exists():
            return p
    return ROOT / "config.yaml"


@dataclass
class Context:
    raw: dict[str, Any]
    path: Path
    locations: list[Location]
    spheres: list[Sphere]                       # the ones the user picked, in order
    all_spheres: dict[str, Sphere]
    interests: list[tuple[str, float, str]]     # (keyword, weight, group)
    topics: dict[str, str]                      # group -> topic (sphere id)
    topic_order: list[str]
    items: dict[str, list[dict]] = field(default_factory=dict)       # collector -> sources
    options: dict[str, dict] = field(default_factory=dict)           # collector -> options
    search: dict[str, list[str]] = field(default_factory=dict)       # collector -> search terms
    enabled: list[str] = field(default_factory=list)
    db_path: Path = ROOT / "data" / "events.db"
    output_dir: Path = ROOT / "output"

    # ── convenience ────────────────────────────────────────────────────────
    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def base_currency(self) -> str:
        return str(self.get("filters.currency", "EUR")).upper()

    @property
    def rates(self) -> dict[str, float]:
        return {**RATES_TO_EUR, **{k.upper(): float(v) for k, v in (self.get("filters.currency_rates") or {}).items()}}

    def to_base(self, amount: float, currency: str) -> float:
        rates = self.rates
        cur = (currency or self.base_currency).upper()
        return amount * rates.get(cur, 1.0) / rates.get(self.base_currency, 1.0)

    @property
    def horizon_days(self) -> int:
        return int(self.get("filters.horizon_days", 90))

    def location(self, loc_id: str) -> Location | None:
        return next((l for l in self.locations if l.id == loc_id), None)

    def locate(self, *texts: str) -> Location | None:
        """The configured location a free-text address / city name points to."""
        hay = " ".join(t for t in texts if t)
        if not hay:
            return None
        return next((l for l in self.locations if l.matches(hay)), None)

    @property
    def languages(self) -> set[str]:
        """Languages to keep. Empty in config = English + the local languages of
        every configured location."""
        want = [str(x).lower() for x in (self.get("filters.languages") or [])]
        if want:
            return set(want)
        out = {"en"}
        for loc in self.locations:
            out.update(loc.languages)
        return out

    def sphere_label(self, topic: str) -> str:
        sp = self.all_spheres.get(topic)
        if sp:
            return sp.label
        return topic.replace("_", " ").title() if topic else "✨ Other"


def _load_interest_file(path: Path) -> dict:
    if not path.exists():
        log.warning("interests profile %s not found", path)
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _flatten_groups(groups: dict[str, dict], topic: str | None, prefix: str = "") -> tuple[list, dict]:
    triples: list[tuple[str, float, str]] = []
    topics: dict[str, str] = {}
    for gname, spec in groups.items():
        if not isinstance(spec, dict):
            continue
        name = f"{prefix}{gname}"
        weight = float(spec.get("weight", 1.0))
        t = spec.get("topic", topic)
        if t and weight > 0:
            topics[name] = str(t)
        for kw in spec.get("keywords", []) or []:
            triples.append((str(kw).lower().strip(), weight, name))
    return triples, topics


def load_context(path: Path | None = None) -> Context:
    _load_dotenv(ROOT / ".env")
    path = path or config_path()
    if path.name == "config.example.yaml":
        log.warning("no config.yaml - using config.example.yaml. Copy it to config.yaml and edit.")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    locations = resolve_locations(raw.get("locations") or [])
    if not locations:
        raise SystemExit("config: `locations:` is empty - add at least one city (see config.example.yaml)")

    # ── interests ──────────────────────────────────────────────────────────
    all_spheres = list_spheres()
    chosen_ids = [str(s) for s in (raw.get("interests") or {}).get("spheres") or []]
    unknown = [s for s in chosen_ids if s not in all_spheres]
    if unknown:
        log.warning("unknown spheres %s - available: %s", unknown, [s for s in all_spheres if not s.startswith("_")])
    chosen = [all_spheres[s] for s in chosen_ids if s in all_spheres]

    triples: list[tuple[str, float, str]] = []
    topics: dict[str, str] = {}
    # spheres always decide what is searched; `sphere_keywords: false` leaves the
    # scoring to your own profile alone
    score_with_spheres = (raw.get("interests") or {}).get("sphere_keywords", True)
    for sp in (chosen if score_with_spheres else []):
        t, tp = _flatten_groups(sp.groups, sp.id, prefix=f"{sp.id}.")
        triples += t
        topics.update(tp)
    if (raw.get("interests") or {}).get("common", True) and "_common" in all_spheres:
        t, _ = _flatten_groups(all_spheres["_common"].groups, None, prefix="_common.")
        triples += t
    profile_order: list[str] = []
    prof = (raw.get("interests") or {}).get("profile")
    if prof:
        ppath = (ROOT / prof) if not Path(prof).is_absolute() else Path(prof)
        groups = _load_interest_file(ppath)
        t, tp = _flatten_groups(groups, None, prefix="profile.")
        triples += t
        topics.update(tp)
        profile_order = list(dict.fromkeys(tp.values()))
    topic_order = (raw.get("digest") or {}).get("topic_order") or list(
        dict.fromkeys([sp.id for sp in chosen] + profile_order)
    )

    ctx = Context(
        raw=raw,
        path=path,
        locations=locations,
        spheres=chosen,
        all_spheres=all_spheres,
        interests=triples,
        topics=topics,
        topic_order=[str(t) for t in topic_order],
    )
    if raw.get("state_dir"):
        ctx.db_path = (ROOT / raw["state_dir"] / "events.db").resolve()
    if (raw.get("delivery") or {}).get("files", {}).get("dir"):
        ctx.output_dir = (ROOT / raw["delivery"]["files"]["dir"]).resolve()

    _resolve_sources(ctx)

    return ctx


def _resolve_sources(ctx: Context) -> None:
    """Fill ctx.items / ctx.options / ctx.search / ctx.enabled."""
    platforms = load_platforms()
    user_sources = ctx.raw.get("sources") or {}
    disabled = {str(x).lower() for x in user_sources.get("disable") or []}
    chosen_ids = {sp.id for sp in ctx.spheres}

    def sphere_ok(item: dict) -> bool:
        want = item.get("spheres")
        # a source tagged with spheres only runs if you picked one of them; with no
        # spheres chosen at all (a hand-written profile) every source runs
        return not want or not chosen_ids or bool(chosen_ids & {str(s) for s in want})

    def item_disabled(item: dict) -> bool:
        keys = {str(item.get(k, "")).lower() for k in ("id", "name", "url", "calendar", "group")}
        return bool(keys & disabled)

    # options: platform defaults, then user overrides
    for name in COLLECTORS:
        opts = dict(platforms.get(name) or {})
        opts.pop("items", None)
        opts.update((user_sources.get("options") or {}).get(name) or {})
        ctx.options[name] = opts
        ctx.items[name] = []

    # items: platform-level lists (e.g. Bevy sites), then each location's local
    # sources, then the user's own `sources.add`
    for name in COLLECTORS:
        for item in (platforms.get(name) or {}).get("items") or []:
            if sphere_ok(item) and not item_disabled(item):
                ctx.items[name].append(dict(item))
    for loc in ctx.locations:
        for src in loc.sources:
            coll = str(src.get("collector") or "")
            if coll not in ctx.items:
                log.warning("%s: unknown collector %r in registry source %r", loc.id, coll, src.get("name"))
                continue
            if sphere_ok(src) and not item_disabled(src):
                ctx.items[coll].append({**src, "_location": loc.id, "_from": "registry"})
    for src in [*(user_sources.get("add") or []), *load_my_sources()]:
        coll = str(src.get("collector") or "")
        if coll not in ctx.items:
            log.warning("sources.add: unknown collector %r (known: %s)", coll, ", ".join(COLLECTORS))
            continue
        item = {**src, "_from": "user"}
        if src.get("location"):
            loc = _match_location(ctx, str(src["location"]))
            if loc is None:
                log.warning("sources.add: %r names location %r, which is not in `locations:`", src.get("name") or src.get("url"), src["location"])
                continue
            item["_location"] = loc.id
        elif len(ctx.locations) == 1:
            item["_location"] = ctx.locations[0].id
        ctx.items[coll].append(item)

    # search terms: union over the chosen spheres, plus user extras
    for name in COLLECTORS:
        terms: list[str] = []
        for sp in ctx.spheres:
            terms += [str(t) for t in sp.search.get(name) or []]
        terms += [str(t) for t in (ctx.options[name].get("search") or [])]
        ctx.search[name] = list(dict.fromkeys(terms))

    # which collectors run
    for name in COLLECTORS:
        opts = ctx.options[name]
        if name in disabled or opts.get("enabled") is False:
            continue
        if name in PLATFORM_COLLECTORS or ctx.items[name]:
            ctx.enabled.append(name)


def _match_location(ctx: Context, value: str) -> Location | None:
    v = slugify(value)
    for loc in ctx.locations:
        if v in (loc.id, slugify(loc.city), *(slugify(a) for a in loc.aliases)):
            return loc
    return None
