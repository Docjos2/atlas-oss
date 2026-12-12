# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Currencies, eBay marketplaces and exchange rates: the one source of truth.

* ``SITE_CURRENCY`` / ``DOMAIN_CURRENCY`` / ``COUNTRY_CURRENCY``: which currency a
  listing is priced in, from its marketplace, domain and country.
* ``EBAY_MARKETPLACES``: each eBay site, its currency and country. The eBay site
  for a listing follows the listing's country unless the user picks one.
* Rates: ECB daily reference rates (free, no key), cached in SQLite, refreshed
  in the background at most every ``FX_REFRESH_SEC``. Never blocks a request;
  falls back to the last stored rates, then to the built-in table below.
  ``ATLAS_FX_FETCH=0`` turns fetching off (self-host installs with no outbound
  access keep working on the stored or built-in rates).
* ``format_money``: the back-end money formatter (symbol, decimals, grouping).

Converted amounts are approximate by nature: callers mark them with a leading
"≈" (``display_money`` does it) and never convert the price on a buy button.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable

# ----------------------------------------------------------------- currencies
# code -> (symbol, decimals, symbol_after_amount, thousands_sep, decimal_sep)
CURRENCY_META: dict[str, tuple[str, int, bool, str, str]] = {
    "USD": ("$", 2, False, ",", "."),
    "CAD": ("CA$", 2, False, ",", "."),
    "AUD": ("A$", 2, False, ",", "."),
    "NZD": ("NZ$", 2, False, ",", "."),
    "GBP": ("£", 2, False, ",", "."),
    "EUR": ("€", 2, False, ",", "."),
    "PLN": ("zł", 2, True, " ", ","),
    "SEK": ("kr", 2, True, " ", ","),
    "DKK": ("kr.", 2, True, ".", ","),
    "NOK": ("kr", 2, True, " ", ","),
    "CZK": ("Kč", 2, True, " ", ","),
    "HUF": ("Ft", 0, True, " ", ","),
    "RON": ("lei", 2, True, ".", ","),
    "CHF": ("CHF ", 2, False, "'", "."),
    "JPY": ("¥", 0, False, ",", "."),
    "MXN": ("MX$", 2, False, ",", "."),
}

# What the Settings "Show prices in" list offers (plus "each listing's own").
DISPLAY_CURRENCIES: tuple[str, ...] = (
    "USD", "GBP", "EUR", "CAD", "AUD", "PLN", "SEK", "DKK", "CZK", "CHF", "RON", "NOK", "HUF",
)

COUNTRY_CURRENCY: dict[str, str] = {
    "US": "USD", "CA": "CAD", "GB": "GBP", "UK": "GBP", "AU": "AUD", "NZ": "NZD",
    "PL": "PLN", "RO": "RON", "SE": "SEK", "DK": "DKK", "NO": "NOK", "CZ": "CZK",
    "HU": "HUF", "CH": "CHF", "MX": "MXN", "JP": "JPY",
    # Euro area (Bulgaria joined on 2026-01-01).
    "DE": "EUR", "FR": "EUR", "ES": "EUR", "IT": "EUR", "NL": "EUR", "PT": "EUR",
    "AT": "EUR", "BE": "EUR", "IE": "EUR", "FI": "EUR", "GR": "EUR", "LU": "EUR",
    "SK": "EUR", "SI": "EUR", "EE": "EUR", "LV": "EUR", "LT": "EUR", "HR": "EUR",
    "CY": "EUR", "MT": "EUR", "BG": "EUR",
}

# Single-currency marketplaces. Vinted, OLX, Craigslist and Facebook depend on the
# domain / place and are resolved below; their entry here is the fallback.
SITE_CURRENCY: dict[str, str] = {
    "vinted": "USD",        # by domain: see DOMAIN_CURRENCY
    "facebook": "USD",      # per listing (the price text carries it), else the place
    "craigslist": "USD",    # CAD for Canadian cities
    "offerup": "USD",
    "mercari": "USD",
    "wallapop": "EUR",      # Spain, Italy, Portugal
    "kijiji": "CAD",
    "marktplaats": "EUR",
    "kleinanzeigen": "EUR",
    "leboncoin": "EUR",
    "olx": "PLN",           # by domain: olx.pl PLN, olx.ro RON, olx.pt EUR, olx.bg EUR
}

# Sites whose currency is fixed whatever the stored row says.
_FIXED_SITES = {"offerup", "mercari", "wallapop", "kijiji", "marktplaats", "kleinanzeigen", "leboncoin"}

DOMAIN_CURRENCY: dict[str, str] = {
    "www.vinted.com": "USD",
    "www.vinted.co.uk": "GBP",
    "www.vinted.fr": "EUR",
    "www.vinted.de": "EUR",
    "www.vinted.es": "EUR",
    "www.vinted.it": "EUR",
    "www.vinted.nl": "EUR",
    "www.vinted.pl": "PLN",
    "www.olx.pl": "PLN",
    "www.olx.ro": "RON",
    "www.olx.pt": "EUR",
    "www.olx.bg": "EUR",
    "www.kijiji.ca": "CAD",
    "www.marktplaats.nl": "EUR",
    "www.kleinanzeigen.de": "EUR",
    "www.leboncoin.fr": "EUR",
    "es.wallapop.com": "EUR",
    "it.wallapop.com": "EUR",
    "pt.wallapop.com": "EUR",
    "offerup.com": "USD",
    "www.mercari.com": "USD",
}

DOMAIN_COUNTRY: dict[str, str] = {
    "www.vinted.com": "US", "www.vinted.co.uk": "GB", "www.vinted.fr": "FR",
    "www.vinted.de": "DE", "www.vinted.es": "ES", "www.vinted.it": "IT",
    "www.vinted.nl": "NL", "www.vinted.pl": "PL",
    "www.olx.pl": "PL", "www.olx.ro": "RO", "www.olx.pt": "PT", "www.olx.bg": "BG",
    "www.kijiji.ca": "CA", "www.marktplaats.nl": "NL", "www.kleinanzeigen.de": "DE", "www.leboncoin.fr": "FR",
    "es.wallapop.com": "ES", "it.wallapop.com": "IT", "pt.wallapop.com": "PT",
    "offerup.com": "US", "www.mercari.com": "US",
}

SITE_COUNTRY: dict[str, str] = {
    "offerup": "US", "mercari": "US", "kijiji": "CA", "marktplaats": "NL", "kleinanzeigen": "DE",
    "leboncoin": "FR", "wallapop": "ES", "olx": "PL",
}

_CA_PLACES = {
    "toronto", "vancouver", "montreal", "ottawa", "calgary", "edmonton", "quebec",
    "halifax", "winnipeg", "victoria", "saskatoon", "regina", "laval", "gatineau",
    "hamilton", "kitchener", "stjohns", "moncton", "kelowna", "canada", "mississauga",
    "londonon", "barrie", "windsor", "kingston", "guelph", "oshawa",
}
_CL_GB_CITIES = {"london", "manchester", "birmingham", "glasgow", "edinburgh", "leeds", "liverpool", "bristol",
                 "aberdeen", "belfast", "brighton", "cardiff", "oxford", "cambridgeuk", "newcastle", "nottingham"}


def norm_code(code: Any) -> str:
    """Upper-case 3-letter code, or '' if it is not one we know how to handle."""
    c = str(code or "").strip().upper()
    if c == "BGN":
        return "BGN"
    return c if re.fullmatch(r"[A-Z]{3}", c) else ""


def _host(domain: Any) -> str:
    raw = str(domain or "").strip().lower().replace("https://", "").replace("http://", "").split("/", 1)[0]
    if raw.startswith("vinted.") or raw.startswith("olx.") or raw.startswith("kijiji.") \
            or raw.startswith("marktplaats.") or raw.startswith("kleinanzeigen.") or raw.startswith("leboncoin.") or raw.startswith("mercari."):
        raw = f"www.{raw}"
    return raw


def _place_country(location: Any) -> str:
    loc = re.sub(r"[^a-z]", "", str(location or "").strip().lower().split(",")[0])
    if loc in _CA_PLACES:
        return "CA"
    return ""


def site_currency(site: Any, domain: Any = "", location: Any = "") -> str:
    """The currency a marketplace prices in, from site + domain (+ place)."""
    s = str(site or "vinted").strip().lower()
    host = _host(domain)
    if s in _FIXED_SITES:
        return SITE_CURRENCY[s]
    if host in DOMAIN_CURRENCY and ((s == "vinted" and "vinted." in host) or (s == "olx" and "olx." in host)):
        return DOMAIN_CURRENCY[host]
    if s == "craigslist":
        sub = host.split(".", 1)[0] if host.endswith("craigslist.org") else ""
        if sub in _CL_GB_CITIES:
            return "GBP"  # london.craigslist.org is London, England (London, Ontario is londonon)
        if (sub and sub in _CA_PLACES) or _place_country(location) == "CA" or host.endswith(".craigslist.ca"):
            return "CAD"
        return "USD"
    if s == "facebook":
        country = _place_country(location)
        return COUNTRY_CURRENCY.get(country, "USD") if country else "USD"
    return SITE_CURRENCY.get(s, "USD")


def resolve_currency(item: dict[str, Any] | None) -> str:
    """The currency of a stored or fetched listing.

    Fixed-currency sites and definite domains (Vinted UK, Kijiji, ...) win over a
    stored 'USD', because 'USD' was the old column default. Otherwise the stored
    code is kept; an empty one falls back to the site/domain table."""
    it = item or {}
    site = str(it.get("site") or "vinted").strip().lower()
    stored = norm_code(it.get("currency"))
    host = _host(it.get("domain"))
    if site in _FIXED_SITES:
        return SITE_CURRENCY[site]
    if site == "vinted" and host in DOMAIN_CURRENCY and "vinted." in host:
        definite = DOMAIN_CURRENCY[host]
        if not stored or stored == "USD":
            return definite
        return stored
    if stored:
        return stored
    return site_currency(site, host, it.get("location") or "")


def listing_country(item: dict[str, Any] | None) -> str:
    """Best guess of the country a listing is in (for picking an eBay site)."""
    it = item or {}
    site = str(it.get("site") or "vinted").strip().lower()
    host = _host(it.get("domain"))
    if host in DOMAIN_COUNTRY and (site == "vinted" and "vinted." in host or site == "olx" and "olx." in host
                                   or site in SITE_COUNTRY):
        return DOMAIN_COUNTRY[host]
    if site in SITE_COUNTRY:
        return SITE_COUNTRY[site]
    cur = resolve_currency(it)
    for country, code in (("US", "USD"), ("CA", "CAD"), ("GB", "GBP"), ("PL", "PLN"), ("AU", "AUD"),
                          ("RO", "RON"), ("DE", "EUR"), ("CH", "CHF"), ("SE", "SEK"), ("DK", "DKK"), ("CZ", "CZK")):
        if cur == code:
            return country
    return "US"


# ----------------------------------------------------------------- eBay sites
EBAY_MARKETPLACES: dict[str, dict[str, str]] = {
    "www.ebay.com": {"currency": "USD", "country": "US", "label": "eBay US (ebay.com)", "id": "EBAY_US"},
    "www.ebay.co.uk": {"currency": "GBP", "country": "GB", "label": "eBay UK (ebay.co.uk)", "id": "EBAY_GB"},
    "www.ebay.de": {"currency": "EUR", "country": "DE", "label": "eBay Germany (ebay.de)", "id": "EBAY_DE"},
    "www.ebay.fr": {"currency": "EUR", "country": "FR", "label": "eBay France (ebay.fr)", "id": "EBAY_FR"},
    "www.ebay.it": {"currency": "EUR", "country": "IT", "label": "eBay Italy (ebay.it)", "id": "EBAY_IT"},
    "www.ebay.es": {"currency": "EUR", "country": "ES", "label": "eBay Spain (ebay.es)", "id": "EBAY_ES"},
    "www.ebay.nl": {"currency": "EUR", "country": "NL", "label": "eBay Netherlands (ebay.nl)", "id": "EBAY_NL"},
    "www.ebay.at": {"currency": "EUR", "country": "AT", "label": "eBay Austria (ebay.at)", "id": "EBAY_AT"},
    "www.ebay.ie": {"currency": "EUR", "country": "IE", "label": "eBay Ireland (ebay.ie)", "id": "EBAY_IE"},
    "www.ebay.pl": {"currency": "PLN", "country": "PL", "label": "eBay Poland (ebay.pl)", "id": "EBAY_PL"},
    "www.ebay.ch": {"currency": "CHF", "country": "CH", "label": "eBay Switzerland (ebay.ch)", "id": "EBAY_CH"},
    "www.ebay.ca": {"currency": "CAD", "country": "CA", "label": "eBay Canada (ebay.ca)", "id": "EBAY_CA"},
    "www.ebay.com.au": {"currency": "AUD", "country": "AU", "label": "eBay Australia (ebay.com.au)", "id": "EBAY_AU"},
}
_EBAY_BY_COUNTRY: dict[str, str] = {m["country"]: host for host, m in EBAY_MARKETPLACES.items()}
_EBAY_BY_COUNTRY["UK"] = "www.ebay.co.uk"
# Countries without their own eBay site use the nearest big one.
_EBAY_NEAREST = {"PT": "www.ebay.es", "BE": "www.ebay.fr", "LU": "www.ebay.fr", "RO": "www.ebay.de",
                 "BG": "www.ebay.de", "CZ": "www.ebay.de", "SE": "www.ebay.de", "DK": "www.ebay.de",
                 "NO": "www.ebay.de", "HU": "www.ebay.de", "NZ": "www.ebay.com.au", "MX": "www.ebay.com"}


def normalize_ebay_host(value: Any) -> str:
    """'ebay.co.uk', 'https://www.ebay.co.uk/...', 'EBAY_GB' -> 'www.ebay.co.uk'; '' if unknown/auto."""
    raw = str(value or "").strip()
    if not raw or raw.lower() == "auto":
        return ""
    up = raw.upper()
    for host, meta in EBAY_MARKETPLACES.items():
        if up == meta["id"]:
            return host
    h = raw.lower().replace("https://", "").replace("http://", "").split("/", 1)[0]
    if not h.startswith("www."):
        h = f"www.{h}"
    return h if h in EBAY_MARKETPLACES else ""


def ebay_host_for_country(country: Any) -> str:
    c = str(country or "").strip().upper()
    return _EBAY_BY_COUNTRY.get(c) or _EBAY_NEAREST.get(c) or "www.ebay.com"


def ebay_currency(host: Any) -> str:
    return EBAY_MARKETPLACES.get(normalize_ebay_host(host) or "www.ebay.com", {}).get("currency", "USD")


def ebay_host_for(item: dict[str, Any] | None = None, *, override: Any = "") -> str:
    """The eBay site to pull sold comps from: the user's choice, else the listing's country."""
    chosen = normalize_ebay_host(override)
    if chosen:
        return chosen
    return ebay_host_for_country(listing_country(item))


def ebay_host_for_currency(currency: Any) -> str:
    """eBay site for someone who thinks in this currency (EUR -> ebay.de)."""
    code = norm_code(currency)
    for host, meta in EBAY_MARKETPLACES.items():
        if meta["currency"] == code:
            return host
    return "www.ebay.com"


def ebay_marketplace_options() -> list[dict[str, str]]:
    return [{"host": h, **m} for h, m in EBAY_MARKETPLACES.items()]


# ----------------------------------------------------------------- rates
FALLBACK_RATES_DATE = "2026-12-11"
FALLBACK_RATES_SOURCE = "built-in ECB reference rates of 2026-12-11"
# Units of each currency per 1 EUR (ECB reference rates, 2026-12-11).
FALLBACK_RATES: dict[str, float] = {
    "EUR": 1.0, "USD": 1.0820, "JPY": 174.42, "CZK": 24.495, "DKK": 7.4751, "GBP": 0.83505,
    "HUF": 368.43, "PLN": 4.4675, "RON": 5.3491, "SEK": 11.2785, "CHF": 0.9297, "ISK": 136.80,
    "NOK": 10.7260, "TRY": 55.4064, "AUD": 1.6561, "BRL": 6.2078, "CAD": 1.5524, "CNY": 7.2284,
    "HKD": 8.4751, "IDR": 19898.95, "ILS": 3.5935, "INR": 100.0040, "KRW": 1434.19, "MXN": 21.5423,
    "MYR": 4.5152, "NZD": 2.0065, "PHP": 69.292, "SGD": 1.4024, "THB": 36.745, "ZAR": 18.9058,
    # Fixed at the euro changeover (old Bulgarian rows may still carry BGN).
    "BGN": 1.95583,
}

ECB_URL = os.environ.get("ATLAS_FX_URL", "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml")
FX_REFRESH_SEC = max(600, int(os.environ.get("ATLAS_FX_REFRESH_SEC", str(6 * 3600)) or 6 * 3600))
FX_RETRY_SEC = 30 * 60

_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS fx_rates ("
    "id INTEGER PRIMARY KEY CHECK (id = 1), base TEXT NOT NULL DEFAULT 'EUR', "
    "rates_json TEXT NOT NULL DEFAULT '{}', as_of TEXT NOT NULL DEFAULT '', "
    "source TEXT NOT NULL DEFAULT '', fetched_at REAL NOT NULL DEFAULT 0)"
)

_LOCK = threading.Lock()
_MEM: dict[str, Any] = {}          # {"rates", "as_of", "source", "fetched_at", "db"}
_LAST_ATTEMPT: dict[str, float] = {}
_INFLIGHT: set[str] = set()


def fetch_enabled() -> bool:
    return str(os.environ.get("ATLAS_FX_FETCH", "1")).strip().lower() not in ("0", "false", "no", "off")


def parse_ecb_xml(text: str) -> tuple[dict[str, float], str]:
    """Parse the ECB daily feed: ({code: units per EUR}, 'YYYY-MM-DD')."""
    rates: dict[str, float] = {"EUR": 1.0}
    m = re.search(r"time=['\"](\d{4}-\d{2}-\d{2})['\"]", text or "")
    for code, rate in re.findall(r"currency=['\"]([A-Z]{3})['\"]\s+rate=['\"]([0-9.]+)['\"]", text or ""):
        try:
            val = float(rate)
        except ValueError:
            continue
        if val > 0:
            rates[code] = val
    if len(rates) < 5:
        raise ValueError("ecb_feed_unparsable")
    rates.setdefault("BGN", 1.95583)
    return rates, (m.group(1) if m else "")


def _db_key(db_path: Any) -> str:
    return str(db_path or "default")


def _load_stored(db_path: Any) -> dict[str, Any] | None:
    try:
        from vinted_platform import db as _db

        with _db.connect(db_path) as conn:
            conn.execute(_TABLE_SQL)
            row = conn.execute("SELECT base, rates_json, as_of, source, fetched_at FROM fx_rates WHERE id=1").fetchone()
        if not row:
            return None
        rates = json.loads(row[1] or "{}")
        if not isinstance(rates, dict) or len(rates) < 5:
            return None
        return {"rates": {k: float(v) for k, v in rates.items()}, "as_of": row[2] or "",
                "source": row[3] or "", "fetched_at": float(row[4] or 0)}
    except Exception:
        return None


def _store(db_path: Any, snap: dict[str, Any]) -> None:
    try:
        from vinted_platform import db as _db

        with _db.connect(db_path) as conn:
            conn.execute(_TABLE_SQL)
            conn.execute(
                "INSERT INTO fx_rates (id, base, rates_json, as_of, source, fetched_at) VALUES (1, 'EUR', ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET rates_json=excluded.rates_json, as_of=excluded.as_of, "
                "source=excluded.source, fetched_at=excluded.fetched_at",
                (json.dumps(snap["rates"]), snap["as_of"], snap["source"], snap["fetched_at"]),
            )
    except Exception:
        pass


def _default_http_get(url: str, timeout: float = 8.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Atlas/1.0 (+exchange rates)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https URL
        return resp.read(200_000).decode("utf-8", "replace")


def refresh_rates(db_path: Any = None, *, http_get: Callable[[str], str] | None = None,
                  force: bool = False) -> dict[str, Any]:
    """Fetch the ECB feed now (synchronously) and store it. Never raises.

    Returns the snapshot in use afterwards plus ``{"fetched": bool, "error": str}``."""
    key = _db_key(db_path)
    if not fetch_enabled() and not force:
        return {**get_rates(db_path, background=False), "fetched": False, "error": "fetch_disabled"}
    _LAST_ATTEMPT[key] = time.time()
    try:
        text = (http_get or _default_http_get)(ECB_URL)
        rates, as_of = parse_ecb_xml(text)
    except Exception as exc:  # offline, blocked, bad feed: keep what we have
        return {**get_rates(db_path, background=False), "fetched": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    snap = {"rates": rates, "as_of": as_of, "source": "ECB daily reference rates", "fetched_at": time.time()}
    _store(db_path, snap)
    with _LOCK:
        _MEM[key] = snap
    return {**_public(snap), "fetched": True, "error": ""}


def _refresh_in_background(db_path: Any) -> None:
    key = _db_key(db_path)
    with _LOCK:
        if key in _INFLIGHT:
            return
        _INFLIGHT.add(key)

    def run() -> None:
        try:
            refresh_rates(db_path)
        finally:
            with _LOCK:
                _INFLIGHT.discard(key)

    threading.Thread(target=run, name="atlas-fx-refresh", daemon=True).start()


def _public(snap: dict[str, Any]) -> dict[str, Any]:
    age = time.time() - float(snap.get("fetched_at") or 0) if snap.get("fetched_at") else None
    return {
        "base": "EUR",
        "rates": dict(snap["rates"]),
        "as_of": snap.get("as_of") or "",
        "source": snap.get("source") or "",
        "fetched_at": snap.get("fetched_at") or 0,
        "builtin": not snap.get("fetched_at"),
        "stale": age is None or age > 3 * 86400,
    }


def get_rates(db_path: Any = None, *, background: bool = True) -> dict[str, Any]:
    """Current rates without ever waiting on the network.

    Memory -> database -> built-in table. If the stored rates are older than
    FX_REFRESH_SEC (and fetching is on) a background refresh is started."""
    key = _db_key(db_path)
    with _LOCK:
        snap = _MEM.get(key)
    if snap is None:
        snap = _load_stored(db_path) or {"rates": dict(FALLBACK_RATES), "as_of": FALLBACK_RATES_DATE,
                                         "source": FALLBACK_RATES_SOURCE, "fetched_at": 0}
        with _LOCK:
            _MEM[key] = snap
    if background and fetch_enabled():
        age = time.time() - float(snap.get("fetched_at") or 0)
        since_try = time.time() - _LAST_ATTEMPT.get(key, 0)
        if age > FX_REFRESH_SEC and since_try > FX_RETRY_SEC:
            _LAST_ATTEMPT[key] = time.time()
            _refresh_in_background(db_path)
    return _public(snap)


def reset_cache() -> None:
    with _LOCK:
        _MEM.clear()
        _LAST_ATTEMPT.clear()


def rate(from_cur: Any, to_cur: Any, rates: dict[str, Any] | None = None) -> float | None:
    """Multiplier turning an amount in ``from_cur`` into ``to_cur``; None if unknown."""
    f, t = norm_code(from_cur), norm_code(to_cur)
    if not f or not t:
        return None
    if f == t:
        return 1.0
    table = (rates or {}).get("rates") if isinstance(rates, dict) and "rates" in rates else rates
    if not isinstance(table, dict):
        table = get_rates().get("rates") or {}
    rf, rt = table.get(f), table.get(t)
    try:
        rf, rt = float(rf), float(rt)
    except (TypeError, ValueError):
        return None
    if rf <= 0 or rt <= 0:
        return None
    return rt / rf


def convert(amount: Any, from_cur: Any, to_cur: Any, rates: dict[str, Any] | None = None,
            *, ndigits: int | None = 2) -> float | None:
    """Convert an amount; None when the amount or either currency is unknown."""
    try:
        val = float(amount)
    except (TypeError, ValueError):
        return None
    if val != val:
        return None
    r = rate(from_cur, to_cur, rates)
    if r is None:
        return None
    out = val * r
    return round(out, ndigits) if ndigits is not None else out


def convert_or_same(amount: Any, from_cur: Any, to_cur: Any, rates: dict[str, Any] | None = None) -> Any:
    """Like convert(), but hands back the original amount when no rate is known."""
    out = convert(amount, from_cur, to_cur, rates)
    return amount if out is None else out


# ----------------------------------------------------------------- snipes
WATCHLIST_MONEY_FIELDS = ("max_price", "min_price", "target_resale_price", "min_profit")


def localize_watchlist(watchlist: dict[str, Any] | None, to_cur: Any,
                       rates: dict[str, Any] | None = None) -> dict[str, Any]:
    """The snipe with its money fields in ``to_cur`` (a listing's currency).

    A snipe with no stored currency is a legacy snipe: its numbers are already read
    in each listing's own currency, so it comes back unchanged. The same happens
    when there is no rate for the pair (never guess). ``money_currency`` on the
    result says what currency the money fields are in after this call."""
    wl = dict(watchlist or {})
    src = norm_code(wl.get("currency"))
    dst = norm_code(to_cur)
    if not src or not dst or src == dst:
        wl["money_currency"] = src or dst
        return wl
    r = rate(src, dst, rates)
    if r is None:
        wl["money_currency"] = src
        return wl
    for key in WATCHLIST_MONEY_FIELDS:
        val = wl.get(key)
        if val in (None, ""):
            continue
        try:
            wl[key] = round(float(val) * r, 2)
        except (TypeError, ValueError):
            continue
    wl["money_currency"] = dst
    wl["original_currency"] = src
    wl["currency"] = dst  # the money fields are now in dst: a second call is a no-op
    return wl


def fetch_cap(max_price: Any, snipe_currency: Any, site_cur: Any, rates: dict[str, Any] | None = None,
              *, headroom: float = 0.05) -> Any:
    """The max price to send to a marketplace search, in that marketplace's currency.

    A few percent of headroom stops a rate wobble dropping a listing the exact
    per-listing check (done after the fetch) would keep."""
    src, dst = norm_code(snipe_currency), norm_code(site_cur)
    if max_price in (None, "") or not src or not dst or src == dst:
        return max_price
    conv = convert(max_price, src, dst, rates)
    return max_price if conv is None else round(conv * (1.0 + headroom), 2)


# ----------------------------------------------------------------- formatting
def format_money(amount: Any, currency: Any = "USD", *, approx: bool = False, signed: bool = False) -> str:
    """'$1,234.50', '£12', '1 234,50 zł', 'CHF 12', '≈€9.80'. '–' for no amount."""
    try:
        val = float(amount)
    except (TypeError, ValueError):
        return "–"
    if val != val:
        return "–"
    code = norm_code(currency) or "USD"
    sym, decimals, after, thou, dec = CURRENCY_META.get(code, (code + " ", 2, False, ",", "."))
    neg = val < 0
    a = abs(val)
    if decimals and not (approx and code == "USD") and abs(a - round(a)) < 0.005:
        decimals = 0  # whole amounts read cleaner: "£40", not "£40.00"
    # Half up (like Intl.NumberFormat in the browser), not Python's round-half-even.
    a = float(Decimal(repr(a)).quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP))
    body = f"{a:,.{decimals}f}"
    body = body.replace(",", "\x00").replace(".", dec).replace("\x00", thou)
    text = f"{body} {sym.strip()}" if after else f"{sym}{body}"
    sign = "-" if neg else ("+" if signed and val > 0 else "")
    return f"{'≈' if approx else ''}{sign}{text}"


def display_money(amount: Any, currency: Any, display_currency: Any = "", rates: dict[str, Any] | None = None,
                  *, signed: bool = False, with_original: bool = False) -> str:
    """Amount in the user's chosen currency, marked approximate ('≈£12'), else in its own.

    ``with_original`` appends the listed amount: '≈£12 (14 €)'. A missing rate shows
    the original amount unchanged rather than a guess."""
    own = norm_code(currency) or "USD"
    target = norm_code(display_currency)
    if not target or target == own:
        return format_money(amount, own, signed=signed)
    conv = convert(amount, own, target, rates)
    if conv is None:
        return format_money(amount, own, signed=signed)
    text = format_money(conv, target, approx=True, signed=signed)
    if with_original:
        text += f" ({format_money(amount, own, signed=signed)})"
    return text


def user_display_currency(prefs: dict[str, Any] | None) -> str:
    """'' = each listing's own currency; else a 3-letter code."""
    p = prefs or {}
    return norm_code(p.get("display_currency", "USD"))


__all__ = [
    "COUNTRY_CURRENCY", "CURRENCY_META", "DISPLAY_CURRENCIES", "DOMAIN_CURRENCY", "EBAY_MARKETPLACES",
    "FALLBACK_RATES", "FALLBACK_RATES_DATE", "SITE_CURRENCY", "convert", "convert_or_same",
    "display_money", "ebay_currency", "ebay_host_for", "ebay_host_for_country", "ebay_marketplace_options",
    "fetch_enabled", "format_money", "get_rates", "listing_country", "normalize_ebay_host", "parse_ecb_xml",
    "rate", "refresh_rates", "reset_cache", "resolve_currency", "site_currency", "user_display_currency",
]
