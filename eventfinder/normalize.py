from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from dateutil import parser as dateparser

from .models import Event

if TYPE_CHECKING:
    from .config import Context

# ── language ────────────────────────────────────────────────────────────────
# Small stop-word lists are enough to tell European languages apart in an event
# title + description. Only words that are frequent *and* fairly specific to one
# language; shared ones ("de", "en", "in") are left out on purpose.
_STOPWORDS: dict[str, set[str]] = {
    "en": {"the", "and", "with", "for", "this", "you", "your", "join", "about", "will", "our", "we", "are", "from", "how", "what", "event", "free"},
    "de": {"und", "der", "die", "das", "mit", "für", "ist", "nicht", "ein", "eine", "wir", "auf", "bei", "uhr", "veranstaltung", "anmeldung", "kostenlos", "sich", "auch"},
    "fr": {"le", "la", "les", "et", "des", "du", "pour", "avec", "est", "une", "dans", "sur", "nous", "vous", "inscription", "gratuit", "soirée", "rencontre"},
    "es": {"el", "los", "las", "del", "para", "con", "una", "por", "que", "es", "nuestro", "evento", "gratis", "inscripción", "cómo"},
    "it": {"il", "lo", "gli", "della", "per", "con", "una", "che", "sono", "evento", "gratuito", "iscrizione", "incontro", "nella"},
    "pt": {"não", "uma", "com", "dos", "das", "você", "são", "evento", "gratuito", "inscrição", "nós"},
    "nl": {"het", "een", "en", "van", "voor", "met", "zijn", "wij", "niet", "ook", "op", "bij", "gratis", "aanmelden", "evenement"},
    "sv": {"och", "att", "det", "som", "ett", "på", "är", "för", "med", "av", "till", "den", "här", "från", "kväll", "föreläsning", "anmälan", "vi"},
    "da": {"og", "at", "det", "som", "et", "på", "er", "for", "med", "af", "til", "den", "her", "fra", "tilmelding", "vi", "ikke"},
    "no": {"og", "at", "det", "som", "et", "på", "er", "for", "med", "av", "til", "den", "her", "fra", "påmelding", "vi", "ikke"},
    "fi": {"ja", "että", "ei", "tapahtuma", "ilmainen", "ilmoittautuminen", "klo", "kanssa", "tervetuloa"},
    "pl": {"się", "nie", "jest", "dla", "oraz", "wydarzenie", "bezpłatne", "rejestracja", "spotkanie"},
    "cs": {"jsou", "nebo", "jako", "akce", "zdarma", "registrace", "setkání"},
    "uk": {"та", "на", "для", "не", "це", "подія", "безкоштовно", "реєстрація"},
}
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)


def detect_language(*texts: str) -> str:
    """Best-guess ISO 639-1 code, or "" when the text doesn't say clearly enough.
    Unknown is always kept by the language filter - better a stray event than a
    missed one."""
    text = " ".join(t for t in texts if t).lower()
    words = _WORD.findall(text)
    if len(words) < 4:
        return ""
    counts: dict[str, int] = {}
    for w in words:
        for lang, stops in _STOPWORDS.items():
            if w in stops:
                counts[lang] = counts.get(lang, 0) + 1
    if not counts:
        return ""
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    best, n = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if n >= 3 and n >= 1.5 * second:
        return best
    return ""


# ── price ───────────────────────────────────────────────────────────────────
_FREE_WORDS = re.compile(
    r"\b(free|gratis|kostnadsfri|kostenlos|kostenfrei|gratuit|gratuite|gratuito|gratuita|"
    r"ilmainen|darmowe|bezpłatn\w*|zdarma|ingyenes|fri entré|fritt inträde|eintritt frei|"
    r"entrée libre|entrada libre|ingresso libero|no charge|free admission)\b",
    re.IGNORECASE,
)
_CUR_TOKENS = {
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR",
    "$": "USD", "usd": "USD", "£": "GBP", "gbp": "GBP",
    "chf": "CHF", "sek": "SEK", "nok": "NOK", "dkk": "DKK", "kr": "", "kr.": "", "kronor": "SEK",
    "pln": "PLN", "zł": "PLN", "zl": "PLN", "czk": "CZK", "kč": "CZK", "huf": "HUF", "ft": "HUF",
    "ron": "RON", "lei": "RON", "bgn": "BGN", "лв": "BGN", "isk": "ISK", "uah": "UAH", "₴": "UAH",
    "rsd": "RSD", "₺": "TRY",
}
_CUR_RX = "|".join(sorted((re.escape(k) for k in _CUR_TOKENS), key=len, reverse=True))
_PRICE_RE = re.compile(
    rf"(?:(?P<cur1>{_CUR_RX})\s*)?(?P<amt>\d[\d\s.,]*)\s*(?P<cur2>{_CUR_RX})?(?!\w)",
    re.IGNORECASE,
)


def parse_price(text: str, to_base, local_currency: str = "EUR") -> tuple[float | None, bool]:
    """Return (price_in_base_currency, is_free) from free text. `to_base(amount,
    currency)` converts. A bare number is never a price - it needs a currency token.
    "kr" means the location's own krona/krone."""
    if not text:
        return None, False
    if _FREE_WORDS.search(text):
        return 0.0, True
    best: float | None = None
    for m in _PRICE_RE.finditer(text):
        token = (m.group("cur1") or m.group("cur2") or "").lower()
        if not token:
            continue
        cur = _CUR_TOKENS.get(token, "")
        if not cur:  # "kr": the local krona/krone, if the location has one
            cur = local_currency if local_currency in ("SEK", "NOK", "DKK", "ISK") else "SEK"
        raw = m.group("amt").replace(" ", "").replace(" ", "")
        if raw.count(",") == 1 and raw.count(".") == 0:
            raw = raw.replace(",", ".")
        else:
            raw = raw.replace(",", "")
        raw = raw.rstrip(".")
        try:
            amt = float(raw)
        except ValueError:
            continue
        if amt <= 0 or amt > 100000:
            continue
        val = to_base(amt, cur)
        best = val if best is None else min(best, val)
    return best, False


# ── dates ───────────────────────────────────────────────────────────────────
def has_clock_time(value) -> bool:
    """True if a raw date value carries a time-of-day (not a bare calendar date)."""
    if isinstance(value, datetime):
        return not (value.hour == 0 and value.minute == 0 and value.second == 0)
    s = str(value or "")
    if "T" in s:
        return True
    return bool(re.search(r"\d{1,2}:\d{2}", s))


def parse_dt(value, default_tz=timezone.utc):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=default_tz)
    # epoch seconds / milliseconds (Meetup uses ms)
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        num = float(value)
        if num > 1e11:  # milliseconds
            num /= 1000.0
        if 1e8 < num < 4e9:
            return datetime.fromtimestamp(num, tz=timezone.utc)
    try:
        dt = dateparser.parse(str(value), fuzzy=True)
    except (ValueError, OverflowError, TypeError):
        return None
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=default_tz)


def local_tz(name: str):
    """ZoneInfo for a location, falling back to UTC on a bad name."""
    from zoneinfo import ZoneInfo

    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001
        return timezone.utc


def within_horizon(ev: Event, horizon_days: int) -> bool:
    if ev.start is None:
        return True  # keep undated events; let scoring/humans decide
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=horizon_days)
    ref = ev.end or ev.start
    return ref >= now - timedelta(hours=12) and ev.start <= end


# ── enrich in place ─────────────────────────────────────────────────────────
def enrich(ev: Event, ctx: "Context") -> Event:
    loc = ctx.location(ev.location)
    ev.base_currency = ctx.base_currency
    if not ev.language:
        ev.language = detect_language(ev.title, ev.description)
    if ev.raw_price is not None and ev.price is None:
        amount, cur = ev.raw_price
        ev.currency = cur or (loc.currency if loc else ctx.base_currency)
        ev.price = 0.0 if amount == 0 else ctx.to_base(float(amount), ev.currency)
    if ev.price is None and not ev.is_free:
        price, is_free = parse_price(
            " ".join([ev.description[:3000], ev.category]), ctx.to_base, loc.currency if loc else "EUR"
        )
        if price is not None:
            ev.price = price
        ev.is_free = ev.is_free or is_free
    if ev.price == 0:
        ev.is_free = True
    return ev
