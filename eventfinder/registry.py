"""The shared, community-maintained part of the configuration:

  sources/platforms.yaml        platform collectors run for every location
                                (lu.ma, Meetup, Eventbrite, AllEvents, Bevy, ...)
  sources/countries/<CC>.yaml   one file per country: currency, time zone,
                                languages, cities (coordinates, platform slugs)
                                and local sources (city calendars, venues, ...)
  spheres/<id>.yaml             interest packs: keywords for scoring plus the
                                search terms each platform is queried with

A user's config.yaml only names locations and spheres; everything else is
looked up here, so adding a city gives you its local sources automatically.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .log import get_logger

log = get_logger("registry")

ROOT = Path(__file__).resolve().parent.parent
SOURCES_DIR = ROOT / "sources"
COUNTRIES_DIR = SOURCES_DIR / "countries"
SPHERES_DIR = ROOT / "spheres"


def slugify(text: str) -> str:
    """'München' -> 'munchen', 'Den Haag' -> 'den-haag'."""
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")


def _read_yaml(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


# ── locations ───────────────────────────────────────────────────────────────
@dataclass
class Location:
    id: str                         # "de-berlin"
    city: str                       # display name ("Berlin")
    country: str                    # ISO 3166-1 alpha-2, upper case ("DE")
    country_name: str = ""
    lat: float | None = None
    lon: float | None = None
    timezone: str = "UTC"
    currency: str = "EUR"
    languages: list[str] = field(default_factory=list)   # local languages (ISO 639-1)
    aliases: list[str] = field(default_factory=list)     # other spellings, for matching venues
    # platform-specific slugs; missing ones are derived from the city name
    luma: str = ""                  # lu.ma place slug, only used for display / fallback
    meetup: str = ""                # Meetup `location=` value, e.g. "de--Berlin"
    eventbrite: str = ""            # Eventbrite path, e.g. "germany--berlin"
    allevents: str = ""             # allevents.in city slug, e.g. "berlin"
    foundercal: str = ""            # foundercal.com city slug (only cities it covers)
    sources: list[dict] = field(default_factory=list)    # local sources (resolved from the registry + user)

    @property
    def names(self) -> list[str]:
        """Lower-case names this city goes by, for matching free-text venues."""
        out = [self.city, *self.aliases]
        return list(dict.fromkeys(n.lower() for n in out if n))

    def matches(self, text: str) -> bool:
        text = (text or "").lower()
        return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text) for n in self.names)


def _countries() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not COUNTRIES_DIR.exists():
        return out
    for path in sorted(COUNTRIES_DIR.glob("*.yaml")):
        data = _read_yaml(path)
        code = str(data.get("code") or path.stem).upper()
        data["code"] = code
        out[code] = data
    return out


def list_countries() -> dict[str, dict]:
    return _countries()


# City names that are also ordinary words - never used to call a venue "elsewhere".
_AMBIGUOUS = {"nice", "split", "cork", "bath", "reading", "malta", "luxembourg", "valencia"}


def registry_city_pattern():
    """One regex matching any city (or alias) the registry knows - to spot events
    whose address is in a city you didn't configure."""
    names: set[str] = set()
    for c in _countries().values():
        for city in c.get("cities") or []:
            for n in [city.get("name"), city.get("local_name"), *(city.get("aliases") or [])]:
                if n and n.lower() not in _AMBIGUOUS and len(n) > 3:
                    names.add(n.lower())
    if not names:
        return None
    alt = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alt})(?!\w)", re.IGNORECASE)


def _find_country(countries: dict[str, dict], value: str) -> dict | None:
    if not value:
        return None
    v = value.strip()
    if v.upper() in countries:
        return countries[v.upper()]
    for c in countries.values():
        if slugify(c.get("name", "")) == slugify(v) or slugify(v) in (slugify(a) for a in c.get("aliases") or []):
            return c
    return None


def _find_city(country: dict, name: str) -> dict | None:
    want = slugify(name)
    for city in country.get("cities") or []:
        names = [city.get("name", ""), city.get("local_name", ""), *(city.get("aliases") or [])]
        if want in (slugify(n) for n in names if n):
            return city
    return None


def resolve_locations(entries: list[Any]) -> list[Location]:
    """Turn the user's `locations:` list into Location objects, filling in what
    the registry knows. Anything given in config.yaml wins over the registry, so a
    city the registry doesn't list works as long as you give lat/lon."""
    countries = _countries()
    out: list[Location] = []
    for raw in entries or []:
        spec = {"city": raw} if isinstance(raw, str) else dict(raw)
        city_name = str(spec.get("city") or "").strip()
        if not city_name:
            log.warning("location without a city: %r", raw)
            continue
        country = _find_country(countries, str(spec.get("country") or ""))
        city: dict | None = None
        if country is None and not spec.get("country"):
            # no country given: look the city up everywhere
            for c in countries.values():
                city = _find_city(c, city_name)
                if city:
                    country = c
                    break
        elif country is not None:
            city = _find_city(country, city_name)
        if country is None:
            log.warning(
                "location %r: country %r is not in sources/countries/ - only the fields you give in config.yaml are used",
                city_name, spec.get("country"),
            )
            country = {"code": str(spec.get("country") or "XX").upper(), "name": str(spec.get("country") or "")}
        if city is None:
            log.info("location %r is not in the %s registry; using config values (add lat/lon for lu.ma)", city_name, country["code"])
            city = {"name": city_name}

        merged = {**city, **{k: v for k, v in spec.items() if k not in ("city", "country", "sources")}}
        name = str(merged.get("name") or city_name)
        code = country["code"]
        cc = code.lower()
        loc = Location(
            id=f"{cc}-{slugify(name)}",
            city=name,
            country=code,
            country_name=str(country.get("name") or ""),
            lat=_float(merged.get("lat")),
            lon=_float(merged.get("lon")),
            timezone=str(merged.get("timezone") or country.get("timezone") or "UTC"),
            currency=str(merged.get("currency") or country.get("currency") or "EUR").upper(),
            languages=[str(x).lower() for x in (merged.get("languages") or country.get("languages") or [])],
            aliases=[str(a) for a in [merged.get("local_name"), *(merged.get("aliases") or [])] if a],
            luma=str(merged.get("luma") or slugify(name)),
            meetup=str(merged.get("meetup") or f"{cc}--{merged.get('local_name') or name}"),
            eventbrite=str(merged.get("eventbrite") or f"{country.get('eventbrite') or slugify(country.get('name', cc))}--{slugify(name)}"),
            allevents=str(merged.get("allevents") or slugify(name)),
            foundercal=str(merged.get("foundercal") or ""),
        )
        # local sources: country-wide ones (optionally limited to some cities) + the city's own
        for src in country.get("sources") or []:
            only = [slugify(c) for c in src.get("cities") or []]
            if not only or slugify(name) in only:
                loc.sources.append(dict(src))
        loc.sources.extend(dict(s) for s in city.get("sources") or [])
        out.append(loc)
    # the same city listed twice would double every request
    uniq: dict[str, Location] = {}
    for loc in out:
        uniq.setdefault(loc.id, loc)
    return list(uniq.values())


def _float(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ── platforms ───────────────────────────────────────────────────────────────
def load_platforms() -> dict[str, dict]:
    path = SOURCES_DIR / "platforms.yaml"
    return _read_yaml(path) if path.exists() else {}


# ── spheres ─────────────────────────────────────────────────────────────────
@dataclass
class Sphere:
    id: str
    label: str
    description: str = ""
    groups: dict[str, dict] = field(default_factory=dict)   # name -> {weight, keywords}
    search: dict[str, list] = field(default_factory=dict)   # collector -> search terms
    internal: bool = False                                   # _common.yaml: no topic, no section


def list_spheres() -> dict[str, Sphere]:
    out: dict[str, Sphere] = {}
    if not SPHERES_DIR.exists():
        return out
    for path in sorted(SPHERES_DIR.glob("*.yaml")):
        data = _read_yaml(path)
        sid = str(data.get("id") or path.stem)
        out[sid] = Sphere(
            id=sid,
            label=str(data.get("label") or sid.title()),
            description=str(data.get("description") or ""),
            groups={str(k): v for k, v in (data.get("groups") or {}).items() if isinstance(v, dict)},
            search={str(k): list(v or []) for k, v in (data.get("search") or {}).items()},
            internal=sid.startswith("_"),
        )
    return out
