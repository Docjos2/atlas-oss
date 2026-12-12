# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Multi-site Cloud Pro marketplace adapters (pure HTTP / ISP-friendly).

This module owns the v1 marketplace registry, per-site health + circuit breakers
and the normalized listing shape shared with :mod:`vinted_platform.monitor`.

All adapters accept an injectable ``http_client`` so they can be unit tested
without touching the network.  A client may be a ``requests``/``impit`` style
object with ``get``/``post``/``request`` methods, a callable, or ``None`` (in
which case impit is used when available, otherwise urllib).
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future
from copy import deepcopy
from functools import wraps
import hashlib
import html as _html
import inspect
import json as _json
import os
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import quote, quote_plus, unquote, urlencode, urljoin, urlsplit

from vinted_platform import config
from vinted_platform import fx as _fx

# ------------------------------------------------------------------ registry

_SITE_DEFS: list[tuple[str, dict[str, Any]]] = [
    (
        'facebook',
        {
            'name': 'Facebook Marketplace',
            'regions': ['US', 'CA', 'GB', 'EU'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'local',
            'needs_location': True,
            'default_location': 'phoenix',
        },
    ),
    (
        'vinted',
        {
            'name': 'Vinted',
            'regions': ['US', 'GB', 'FR', 'DE', 'ES', 'IT', 'NL', 'PL'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'isp',
        },
    ),
    (
        'wallapop',
        {
            'name': 'Wallapop',
            'regions': ['ES', 'IT', 'PT'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'isp',
        },
    ),
    (
        'craigslist',
        {
            'name': 'Craigslist',
            'regions': ['US', 'CA'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'isp',
            'needs_location': True,
            'default_location': 'phoenix',
            'default_city': 'phoenix',
            'supports_owner_only': True,
        },
    ),
    (
        'offerup',
        {
            'name': 'OfferUp',
            'regions': ['US'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'isp',
            'needs_location': True,
            'default_location': 'phoenix',
        },
    ),
    (
        'mercari',
        {
            'name': 'Mercari',
            'regions': ['US'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'local',
        },
    ),
    (
        'kijiji',
        {
            'name': 'Kijiji',
            'regions': ['CA'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'isp',
            'default_location': 'canada',
        },
    ),
    (
        'marktplaats',
        {
            'name': 'Marktplaats',
            'regions': ['NL'],
            'autobuy': False,
            'available': True,
            'oss': True,
            'tier': 'oss',
            'proxy_type': 'isp',
            'default_location': '',
        },
    ),
]

SITE_REGISTRY: dict[str, dict[str, Any]] = {key: dict(meta) for key, meta in _SITE_DEFS}

_EU_REGIONS = {"AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR",
               "GR", "HR", "HU", "IE", "IT", "LT", "LU", "LV", "MT", "NL", "PL",
               "PT", "RO", "SE", "SI", "SK"}


def list_sites(region: str = "", *, oss_only: bool = False) -> list[dict[str, Any]]:
    """Return registry entries as copies, optionally filtered/tagged by region & OSS."""
    wanted = str(region or "").strip().upper()
    out: list[dict[str, Any]] = []
    for key, meta in SITE_REGISTRY.items():
        if oss_only and not meta.get("oss", False):
            continue
        entry = {**meta, "id": key, "site": key}
        if wanted:
            regions = {str(r).strip().upper() for r in meta.get("regions") or []}
            if wanted == "EU":
                entry["in_region"] = bool(regions & _EU_REGIONS) or "EU" in regions
            else:
                entry["in_region"] = wanted in regions
        out.append(entry)
    return out


# ------------------------------------------------------ health / breaker
CIRCUIT_ERROR_THRESHOLD = 5
CIRCUIT_COOLDOWN_SEC = 600.0
_HEALTH_WINDOW = 100
_HEALTH_LOCK = threading.RLock()
_SITE_HEALTH: dict[str, dict[str, Any]] = {}


def _health_key(site: str | None) -> str:
    return str(site or "").strip().lower() or "unknown"


def _health_locked(site: str | None) -> dict[str, Any]:
    key = _health_key(site)
    state = _SITE_HEALTH.get(key)
    if state is None:
        state = {
            "site": key,
            "successes": 0,
            "errors": 0,
            "consecutive_errors": 0,
            "last_ok_at": 0.0,
            "last_error_at": 0.0,
            "last_error": "",
            "last_status_code": 0,
            "circuit_open_until": 0.0,
            "recent": [],
        }
        _SITE_HEALTH[key] = state
    return state


def mark_site_result(site: str, ok: bool, error: str = "", status_code: int = 200) -> None:
    """Record one site outcome and trip the breaker after 5 straight failures."""
    try:
        code = int(status_code or 0)
    except (TypeError, ValueError):
        code = 0
    now = time.time()
    with _HEALTH_LOCK:
        state = _health_locked(site)
        recent: list[tuple[float, bool, int]] = list(state.get("recent") or [])
        recent.append((now, bool(ok), code))
        state["recent"] = recent[-_HEALTH_WINDOW:]
        state["last_status_code"] = code
        if ok:
            state["successes"] = int(state.get("successes") or 0) + 1
            state["consecutive_errors"] = 0
            state["last_ok_at"] = now
            state["last_error"] = ""
            state["circuit_open_until"] = 0.0
        else:
            state["errors"] = int(state.get("errors") or 0) + 1
            state["consecutive_errors"] = int(state.get("consecutive_errors") or 0) + 1
            state["last_error_at"] = now
            state["last_error"] = str(error or "").strip() or (f"http_{code}" if code else "error")
            if state["consecutive_errors"] >= CIRCUIT_ERROR_THRESHOLD:
                state["circuit_open_until"] = now + CIRCUIT_COOLDOWN_SEC


def is_site_circuit_open(site: str) -> bool:
    """True while a site's breaker is cooling down after repeated failures."""
    now = time.time()
    with _HEALTH_LOCK:
        state = _health_locked(site)
        until = float(state.get("circuit_open_until") or 0.0)
        if until <= 0:
            return False
        if until <= now:
            state["circuit_open_until"] = 0.0
            return False
        return True


def reset_site_health(site: str | None = None) -> None:
    """Clear all health state, or just one site's state (tests / recovery)."""
    with _HEALTH_LOCK:
        if site is None:
            _SITE_HEALTH.clear()
        else:
            _SITE_HEALTH.pop(_health_key(site), None)


def site_health_summary() -> dict[str, dict[str, Any]]:
    """Snapshot per-site health with a ``healthy|degraded|circuit_open`` status."""
    now = time.time()
    out: dict[str, dict[str, Any]] = {}
    with _HEALTH_LOCK:
        keys = sorted(set(SITE_REGISTRY) | set(_SITE_HEALTH))
        for key in keys:
            state = _health_locked(key)
            recent: list[tuple[float, bool, int]] = list(state.get("recent") or [])
            until = float(state.get("circuit_open_until") or 0.0)
            circuit_open = until > now
            consecutive = int(state.get("consecutive_errors") or 0)
            if circuit_open:
                status = "circuit_open"
            elif consecutive > 0:
                status = "degraded"
            else:
                status = "healthy"
            out[key] = {
                "site": key,
                "status": status,
                "successes": int(state.get("successes") or 0),
                "errors": int(state.get("errors") or 0),
                "consecutive_errors": consecutive,
                "recent_successes": sum(1 for _, ok, _ in recent if ok),
                "recent_errors": sum(1 for _, ok, _ in recent if not ok),
                "last_ok_at": float(state.get("last_ok_at") or 0.0),
                "last_error_at": float(state.get("last_error_at") or 0.0),
                "last_error": str(state.get("last_error") or ""),
                "last_status_code": int(state.get("last_status_code") or 0),
                "circuit_open_until": until,
                "circuit_open": circuit_open,
            }
    return out


# ---------------------------------------------------------- http plumbing
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HTTP_TIMEOUT_SEC = 20
_CLIENT_LOCK = threading.Lock()
_CLIENTS: dict[Any, Any] = {}
_CLIENTS_MAX = 512
_IMPIT_UNAVAILABLE = False


class _SimpleResponse:
    def __init__(self, status_code: int, text: str, headers: dict[str, Any] | None = None) -> None:
        self.status_code = int(status_code)
        self.text = text
        self.content = text.encode("utf-8", "replace")
        self.headers = headers or {}


class _UrllibClient:
    """Minimal stdlib fallback used when impit is unavailable."""

    def request(self, method: str, url: str, headers: dict[str, str] | None = None,
                *, content: Any = None, proxy_url: str = "", **_: Any) -> _SimpleResponse:
        import urllib.error
        import urllib.request

        import gzip
        import zlib

        def _decompress_body(raw: bytes, content_encoding: str | None) -> bytes:
            if not raw:
                return b''
            enc = str(content_encoding or '').strip().lower()
            if 'gzip' in enc:
                try:
                    return gzip.decompress(raw)
                except Exception:
                    return raw
            if 'deflate' in enc:
                try:
                    return zlib.decompress(raw)
                except Exception:
                    try:
                        return zlib.decompress(raw, -zlib.MAX_WBITS)
                    except Exception:
                        return raw
            return raw
        hdrs = dict(headers or {})
        if not any(k.lower() == "accept-encoding" for k in hdrs):
            hdrs["Accept-Encoding"] = "gzip, deflate"
        body = content.encode("utf-8") if isinstance(content, str) else content
        handlers = []
        if proxy_url:
            handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(url, data=body, headers=hdrs, method=str(method).upper())
        try:
            with opener.open(req, timeout=HTTP_TIMEOUT_SEC) as resp:
                raw = resp.read()
                resp_hdrs = dict(resp.headers or {})
                dec = _decompress_body(raw, resp.headers.get("Content-Encoding"))
                return _SimpleResponse(getattr(resp, "status", 200), dec.decode("utf-8", "replace"), resp_hdrs)
        except urllib.error.HTTPError as exc:
            raw = exc.read() if hasattr(exc, "read") else b""
            exc_hdrs = dict(getattr(exc, "headers", {}) or {})
            dec = _decompress_body(raw, exc_hdrs.get("Content-Encoding") or exc_hdrs.get("content-encoding"))
            return _SimpleResponse(int(exc.code), dec.decode("utf-8", "replace"), exc_hdrs)

    def get(self, url: str, headers: dict[str, str] | None = None, **kwargs: Any) -> _SimpleResponse:
        return self.request("GET", url, headers=headers, **kwargs)

    def post(self, url: str, headers: dict[str, str] | None = None, **kwargs: Any) -> _SimpleResponse:
        return self.request("POST", url, headers=headers, **kwargs)


_DEFAULT_BROWSER_PROFILE = "chrome131"


def _client_for(proxy_url: str = "", browser: str = "") -> Any:
    global _IMPIT_UNAVAILABLE
    profile = str(browser or "") or _DEFAULT_BROWSER_PROFILE
    proxy_key = str(proxy_url or "")
    key = (proxy_key, profile)
    with _CLIENT_LOCK:
        client = _CLIENTS.get(key)
        if client is not None:
            return client
        if not _IMPIT_UNAVAILABLE:
            try:
                from impit import Client as ImpItClient  # type: ignore

                # A profile this impit build rejects falls back to the default one.
                for prof in dict.fromkeys([profile, _DEFAULT_BROWSER_PROFILE]):
                    # Follow redirects: several sites answer the adapter URL with a 301/302/308
                    # (trailing slash, moved search path), which otherwise yields zero listings.
                    kwargs: dict[str, Any] = {"browser": prof, "timeout": HTTP_TIMEOUT_SEC,
                                              "follow_redirects": True}
                    if proxy_key:
                        kwargs["proxy"] = proxy_key
                    try:
                        client = ImpItClient(**kwargs)
                        break
                    except Exception:
                        client = None
                if client is None:
                    _IMPIT_UNAVAILABLE = True
            except Exception:
                _IMPIT_UNAVAILABLE = True
        if client is None:
            client = _UrllibClient()
        # Residential sessions are replaced when a site refuses them, so proxy URLs come and go.
        while len(_CLIENTS) >= _CLIENTS_MAX:
            _CLIENTS.pop(next(iter(_CLIENTS)), None)
        _CLIENTS[key] = client
        return client


def _new_state() -> dict[str, Any]:
    return {"status_code": 200, "error": "", "ok": True}


def _status_code(response: Any) -> int:
    for attr in ("status_code", "status"):
        raw = getattr(response, attr, None)
        if raw is None and isinstance(response, dict):
            raw = response.get(attr)
        try:
            return int(raw)
        except (TypeError, ValueError):
            continue
    return 0


def _response_text(response: Any) -> str:
    if response is None:
        return ""
    if isinstance(response, str):
        return response
    if isinstance(response, (bytes, bytearray)):
        return bytes(response).decode("utf-8", "replace")
    text = getattr(response, "text", None)
    if callable(text):
        try:
            text = text()
        except Exception:
            text = ""
    if isinstance(text, (bytes, bytearray)):
        return bytes(text).decode("utf-8", "replace")
    if isinstance(text, str):
        return text
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content).decode("utf-8", "replace")
    if isinstance(content, str):
        return content
    read = getattr(response, "read", None)
    if callable(read):
        try:
            raw = read()
        except Exception:
            raw = b""
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw).decode("utf-8", "replace")
        if isinstance(raw, str):
            return raw
    return ""


def _response_json(response: Any) -> Any:
    if response is None:
        return {}
    json_fn = getattr(response, "json", None)
    if callable(json_fn):
        try:
            payload = json_fn()
            if payload is not None:
                return payload
        except Exception:
            pass
    text = _response_text(response)
    if not text:
        return {}
    try:
        return _json.loads(text)
    except (ValueError, TypeError):
        return {}


def _finish_state(state: dict[str, Any] | None, response: Any = None, error: str = "") -> None:
    if state is None:
        return
    code = _status_code(response) or 200
    message = str(error or "").strip()
    state["status_code"] = code
    state["error"] = message[:300]
    if code >= 400:
        state["ok"] = False
        if not message:
            state["error"] = f"http_{code}"
    elif 300 <= code < 400:
        # An unfollowed redirect carries no listings; it must not count as a healthy poll.
        state["ok"] = False
        if not message:
            state["error"] = f"redirect_{code}"
    elif message:
        state["ok"] = False


def _call_client(client: Any, method: str, url: str, headers: dict[str, str],
                 *, json_body: dict[str, Any] | None = None, proxy_url: str = "") -> Any:
    """Try common client signatures without forcing a particular HTTP library."""
    method = str(method or "GET").upper()
    if callable(client) and not hasattr(client, "request") and not hasattr(client, "get"):
        return client(url, headers=headers) if method == "GET" else client(url, json=json_body, headers=headers)

    attempts: list[Callable[[], Any]] = []
    if method == "GET":
        getter = getattr(client, "get", None)
        if callable(getter):
            if proxy_url:
                attempts.extend([
                    lambda: getter(url, headers=headers, proxy=proxy_url, timeout=HTTP_TIMEOUT_SEC),
                    lambda: getter(url, headers=headers, proxies={"http": proxy_url, "https": proxy_url}, timeout=HTTP_TIMEOUT_SEC),
                ])
            attempts.extend([
                lambda: getter(url, headers=headers, timeout=HTTP_TIMEOUT_SEC),
                lambda: getter(url, headers=headers),
                lambda: getter(url),
            ])
    else:
        body_text = _json.dumps(json_body or {}, separators=(",", ":"), ensure_ascii=False)
        poster = getattr(client, "post", None)
        requester = getattr(client, "request", None)
        if callable(requester):
            attempts.append(lambda: requester("POST", url, headers=headers, content=body_text, json=json_body))
            if proxy_url:
                attempts.append(lambda: requester("POST", url, headers=headers, proxy=proxy_url, json=json_body))
            attempts.extend([
                lambda: requester("POST", url, headers=headers, json=json_body),
                lambda: requester("POST", url, headers=headers, data=body_text),
                lambda: requester("POST", url, headers=headers, content=body_text),
            ])
        if callable(poster):
            if proxy_url:
                attempts.append(lambda: poster(url, headers=headers, json=json_body, proxy=proxy_url))
            attempts.extend([
                lambda: poster(url, headers=headers, json=json_body),
                lambda: poster(url, headers=headers, data=json_body),
                lambda: poster(url, headers=headers, content=body_text),
            ])

    if method == "GET":
        requester = getattr(client, "request", None)
        if callable(requester):
            attempts.append(lambda: requester("GET", url, headers=headers))
    fetch = getattr(client, "fetch", None)
    if callable(fetch):
        init: dict[str, Any] = {"method": method, "headers": headers}
        if json_body is not None:
            init["body"] = _json.dumps(json_body, ensure_ascii=False)
        if proxy_url:
            init["proxy"] = proxy_url
        attempts.append(lambda: fetch(url, init))

    last_error: BaseException | None = None
    for attempt in attempts:
        try:
            return attempt()
        except TypeError as exc:
            # Usually an unsupported keyword for this client: try the next shape.
            last_error = exc
            continue
    if last_error is not None:
        raise last_error
    raise TypeError(f"injected http_client has no usable {method} method")


def _http_request(method: str, url: str, *, headers: dict[str, str] | None = None,
                  json_body: dict[str, Any] | None = None, proxy_url: str = "",
                  http_client: Any = None, state: dict[str, Any] | None = None,
                  browser: str = "") -> Any:
    hdrs = dict(headers or {})
    client = http_client if http_client is not None else _client_for(proxy_url, browser)
    try:
        response = _call_client(client, method, url, hdrs, json_body=json_body, proxy_url=proxy_url)
    except Exception as exc:
        _finish_state(state, error=f"{type(exc).__name__}: {exc}")
        raise
    _finish_state(state, response)
    return response


# ---------------------------------------------------------- normalization
def _num(value: Any, default: float | None = None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return default if out != out else out


def _count(*values: Any) -> int | None:
    """The first value that is a real count, or None when the source sent none (not known is not 0)."""
    for value in values:
        n = _num(value)
        if n is not None and n >= 0:
            return int(n)
    return None


def _str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _item_id(raw: dict[str, Any], url: str = "") -> int | None:
    for key in ("item_id", "id", "adid", "ad_id", "list_id", "pid", "_id", "itemId"):
        value = raw.get(key)
        if isinstance(value, bool) or value is None:
            continue
        text = str(value).strip()
        if text.isdigit():
            return int(text)
        match = re.search(r"(\d{4,})", text)
        if match:
            return int(match.group(1))
    for pattern in (
        r"/d/[^/\s]+/[^/\s]+/(\d+)\.html",
        r"/(?:item|ad|anzeige)/[^/\s]*?(\d{4,})(?:\.html)?/?$",
        r"/v-[^/\s]+/.*/(\d{5,})(?:[/?#]|$)",
        r"/(\d{6,})(?:\.html)?(?:[/?#]|$)",
    ):
        match = re.search(pattern, str(url or ""))
        if match:
            return int(match.group(1))
    # Non-numeric marketplace ids still need a stable integer for the deals table.
    seed = _str(raw.get("id")) or _str(raw.get("list_id")) or str(url or "")
    if seed:
        digest = hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:12]
        return int(digest, 16) % (2 ** 53)
    return None


def _rating(value: Any) -> float | None:
    raw = _num(value)
    if raw is None:
        return None
    if 0.0 <= raw <= 1.0:
        raw *= 5.0
    return round(max(0.0, min(5.0, raw)), 2)


def _photo(raw: dict[str, Any]) -> str:
    for key in ("photo_url", "photoUrl", "image_url", "image", "thumbnail", "main_image"):
        value = raw.get(key)
        if isinstance(value, dict):
            value = value.get("url") or value.get("url_large") or value.get("src")
        elif isinstance(value, (list, tuple)) and value:
            value = value[0]
            if isinstance(value, dict):
                value = value.get("url") or value.get("src")
        text = _str(value)
        if text.startswith("//"):
            return f"https:{text}"
        if text:
            return text
    return ""


def _normalized_item(*, site: str, domain: str, item_id: int | None, url: str,
                     title: str, price: float | None, currency: str,
                     description: str = "", photo_url: str = "",
                     seller: dict[str, Any] | None = None, brand: str = "",
                     size: str = "", condition: str = "") -> dict[str, Any] | None:
    if item_id is None:
        return None
    seller = seller if isinstance(seller, dict) else {}
    seller_id = seller.get("id") or seller.get("user_id") or seller.get("userId")
    reviews = _count(seller.get("feedback_count"), seller.get("reviews_count"), seller.get("review_count"))
    return {
        "item_id": int(item_id),
        "site": site,
        "domain": domain or site,
        "url": url,
        "title": str(title or "").strip() or f"Item {item_id}",
        "description": str(description or "").strip(),
        "price": price,
        # An adapter that could not read the currency falls back to the site/domain table
        # (fx.site_currency), never to a blanket USD.
        "currency": (str(currency or "").strip().upper() or _fx.site_currency(site, domain)),
        "seller_id": None if seller_id is None else str(seller_id),
        "seller_name": _str(seller.get("login") or seller.get("name") or seller.get("username")),
        "seller_rating": _rating(seller.get("feedback_reputation") or seller.get("rating")),
        "seller_reviews": reviews,
        "photo_url": str(photo_url or "").strip(),
        "brand": str(brand or "").strip(),
        "size": str(size or "").strip(),
        "condition": str(condition or "").strip(),
    }


def _strip_tags(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment or "")
    return re.sub(r"\s+", " ", _html.unescape(text)).strip()


def _tag_attrs(tag: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for match in re.finditer(r"([-\w:]+)\s*=\s*([\"'])(.*?)\2", tag or "", re.S):
        out[match.group(1).lower()] = _html.unescape(match.group(3))
    return out


def _text_of_class(fragment: str, class_name: str = "", *, contains: str = "") -> str:
    # Match opening tags first: a generic paired-tag regex would swallow the
    # inner <div class=...> inside an outer <a> and hide the class we want.
    for match in re.finditer(r"<(?P<tag>[a-z0-9]+)\b(?P<attrs>[^>]*)>", fragment or "", re.I | re.S):
        attrs = _tag_attrs("<x " + match.group("attrs") + ">")
        tokens = attrs.get("class", "").split()
        hit = bool(class_name and class_name in tokens)
        if not hit and contains:
            hit = any(contains.lower() in token.lower() for token in tokens)
        if not hit:
            continue
        close_pattern = re.compile(r"</" + re.escape(match.group("tag")) + r"\s*>", re.I | re.S)
        close = close_pattern.search(fragment or "", match.end())
        if close:
            text = _strip_tags(fragment[match.end():close.start()])
            if text:
                return text
    return ""


def _first_href(fragment: str) -> str:
    match = re.search(r"<a\b([^>]*)>", fragment or "", re.I | re.S)
    if match:
        attrs = _tag_attrs("<a " + match.group(1) + ">")
        href = attrs.get("href") or attrs.get("data-href") or ""
        if href:
            return _html.unescape(href)
    return ""


def _image_url(fragment: str) -> str:
    for attr in ("data-src", "data-original", "src"):
        match = re.search(r"<img\b([^>]*)>", fragment or "", re.I | re.S)
        if match:
            attrs = _tag_attrs("<img " + match.group(1) + ">")
            value = attrs.get(attr) or ""
            if value:
                return _html.unescape(value)
    match = re.search(r"url\(\s*([\"']?)([^\)\"']+)\1\s*\)", fragment or "", re.I)
    if match:
        return _html.unescape(match.group(2).strip())
    return ""


def _blocks(html_text: str, tag: str, class_name: str) -> list[tuple[str, str]]:
    pattern = (
        r"<(?P<tag>" + re.escape(tag) + r")\b(?P<attrs>[^>]*)>(?P<body>.*?)</(?P=tag)>"
    )
    out: list[tuple[str, str]] = []
    for match in re.finditer(pattern, html_text or "", re.I | re.S):
        attrs = _tag_attrs("<x " + match.group("attrs") + ">")
        tokens = attrs.get("class", "").split()
        if class_name in tokens:
            out.append((match.group("attrs"), match.group("body")))
    return out


def _price_from_text(text: str) -> float | None:
    raw = _html.unescape(str(text or "")).replace("\u00a0", " ").strip()
    if not raw:
        return None
    lowered = raw.lower()
    if re.search(r"\b(free|gratis|zu verschenken)\b", lowered):
        return 0.0
    cleaned = re.sub(r"[^\d,.\s]", " ", raw)
    cleaned = cleaned.strip()
    if re.match(r"^\d{1,3}(,\d{3})+$", cleaned):
        cleaned = cleaned.replace(",", "")
    elif "," in cleaned and "." in cleaned:
        cleaned = (cleaned.replace(".", "").replace(",", ".") if cleaned.rfind(",") > cleaned.rfind(".")
                   else cleaned.replace(",", ""))
    elif "," in cleaned and re.match(r"^\d+,\d{1,2}$", cleaned):
        cleaned = cleaned.replace(",", ".")
    match = re.search(r"\d+(?:\.\d{1,2})?", cleaned)
    value = _num(match.group(0)) if match else None
    return value if value is not None and value >= 0 else None


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    return slug or "alle"


def _fmt_price(value: Any) -> str:
    number = _num(value)
    if number is None:
        return ""
    return f"{int(number)}" if number.is_integer() else f"{number:g}"


# ---------------------------------------------------------- Craigslist
_CA_CITIES = {
    "toronto", "vancouver", "montreal", "ottawa", "calgary", "edmonton", "quebec",
    "halifax", "winnipeg", "victoria", "saskatoon", "regina", "laval", "gatineau",
    "hamilton", "london", "kitchener", "stjohns", "moncton", "kelowna",
}


def clean_craigslist_city(location: str = "") -> str:
    """Turn a watchlist location into a safe Craigslist city subdomain."""
    raw = str(location or "").strip().lower()
    raw = raw.replace("https://", "").replace("http://", "")
    raw = raw.split("/", 1)[0].split(":", 1)[0].split(".", 1)[0]
    city = re.sub(r"[^a-z0-9-]", "", raw)
    return city or "phoenix"


_CL_VEHICLE_RE = re.compile(
    r"\b(cars?|vehicles?|autos?|trucks?|suvs?|sedans?|coupes?|vans?|motorcycles?|motos?|cto|cta|mco|mca|cars\+trucks)\b",
    re.I,
)
_CL_OWNER_RE = re.compile(r"\b(by[-\s]?owner|owner[-\s]?only|cto|mco|rvo|boo)\b", re.I)


def _resolve_craigslist_search(
    query: str,
    location: str = "",
    category: str = "",
    owner_only: bool | None = None,
) -> tuple[str, bool]:
    """Return ``(section_code, use_owner_purveyor)`` for Craigslist search URLs."""
    cat = _str(category).lower()
    loc_hint = _str(location).lower()
    q = _str(query).lower()
    combined = f"{cat} {loc_hint} {q}"

    is_vehicle = bool(_CL_VEHICLE_RE.search(combined))
    is_owner_hint = bool(_CL_OWNER_RE.search(combined))

    if owner_only is True:
        use_owner = True
    elif owner_only is False:
        use_owner = False
    else:
        use_owner = is_vehicle or is_owner_hint

    if cat in {"cta", "cto", "mca", "mco", "rva", "rvo", "baa", "boo", "sss", "ela", "bia"}:
        section = cat
    elif is_vehicle:
        section = "cto" if use_owner else "cta"
    else:
        section = "sss"
    return section, use_owner


def _craigslist_price(raw: Any) -> tuple[float | None, str]:
    if isinstance(raw, dict):
        amount = raw.get("price") or raw.get("amount") or raw.get("lowPrice")
        currency = raw.get("priceCurrency") or raw.get("currency") or ""
        value = _num(str(amount).replace("$", "").replace(",", "")) if amount is not None else None
        return value, _str(currency).upper()
    return _price_from_text(str(raw or "")), ""


def _craigslist_jsonld_items(html_text: str, domain: str, currency: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for script in re.findall(r"<script\b([^>]*)>(.*?)</script>", html_text or "", re.I | re.S):
        attrs = _tag_attrs("<script " + script[0] + ">")
        if "ld+json" not in str(attrs.get("type") or "").lower():
            continue
        try:
            payload = _json.loads(script[1])
        except (ValueError, TypeError):
            continue
        stack: list[Any] = [payload]
        seen_nodes = 0
        while stack and seen_nodes < 500:
            node = stack.pop()
            seen_nodes += 1
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            for key in ("@graph", "itemListElement", "item", "items", "mainEntity"):
                if isinstance(node.get(key), (list, dict)):
                    stack.append(node[key])
            title = _str(node.get("name") or node.get("title") or node.get("headline"))
            url = _str(node.get("url") or node.get("contentUrl") or "")
            if not title or not url:
                continue
            price, price_currency = _craigslist_price(node.get("offers") or node.get("price"))
            image = node.get("image")
            if isinstance(image, list) and image:
                image = image[0]
            if isinstance(image, dict):
                image = image.get("url") or image.get("contentUrl")
            item_id = _item_id(node if node.get("id") or node.get("item_id") else {}, url)
            out.append(
                _normalized_item(
                    site="craigslist", domain=domain, item_id=item_id, url=url,
                    title=title, price=price,
                    currency=price_currency or currency, photo_url=_str(image),
                    description=_str(node.get("description")),
                )
            )
    return [item for item in out if item]


# Craigslist's own JSON search API (the one its web client calls). One GET returns every match
# for an exact search as compact rows (id slug, price, image ids, title) instead of a ~380 KB page.
# The API serves one cached object per exact URL for up to 900 s (``cache-control: max-age=900``;
# the HTML search page behaves the same in practice: its ``Date`` header stayed 14 min old across
# fetches, then regenerated). So a re-request inside that window pays for identical bytes: we keep
# the parsed result in-process and never vary the URL to defeat the site's cache.
CRAIGSLIST_BROWSER_PROFILE = os.environ.get("CRAIGSLIST_BROWSER_PROFILE", "chrome157").strip() or "chrome157"
# ``postedToday=1`` keeps only listings first POSTED in the last 24 h (measured: oldest result was
# 23.98 h old, so it is a rolling window, not a calendar day, and there is no midnight gap).
# It drops renewals/bumps of old posts, which are ~90 % of Craigslist's "newest" order.
# Set CRAIGSLIST_NEW_POSTS_ONLY=0 to receive renewals too (a larger response).
CRAIGSLIST_NEW_POSTS_ONLY = os.environ.get("CRAIGSLIST_NEW_POSTS_ONLY", "1").strip().lower() not in {"0", "false", "no", "off"}
_CRAIGSLIST_SAPI_URL = "https://sapi.craigslist.org/web/v8/postings/search/full"
_CRAIGSLIST_AREAS_URL = "https://reference.craigslist.org/Areas"
_CRAIGSLIST_SAPI_BATCH = 360  # the only page size the API accepts; fewer returns HTTP 400
_CRAIGSLIST_SAPI_TTL_SEC = 900
_CRAIGSLIST_SAPI_CACHE_MAX = 256
_CRAIGSLIST_AREAS_TTL_SEC = 7 * 24 * 3600
_CRAIGSLIST_AREAS_RETRY_SEC = 600
# The response already holds every match, and a cached snapshot spans up to 15 minutes, so do not
# truncate to a small ``per_page`` (that would silently drop new posts): return up to the hard cap.
_CRAIGSLIST_RETURN_CAP = 96
_CRAIGSLIST_LOCK = threading.Lock()
_CRAIGSLIST_KEY_LOCKS: dict[str, threading.Lock] = {}
_CRAIGSLIST_SAPI_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CRAIGSLIST_AREAS: dict[str, Any] = {"at": 0.0, "fail_at": 0.0, "map": {}}


def reset_craigslist_cache() -> None:
    with _CRAIGSLIST_LOCK:
        _CRAIGSLIST_SAPI_CACHE.clear()
        _CRAIGSLIST_KEY_LOCKS.clear()
        _CRAIGSLIST_AREAS.update({"at": 0.0, "fail_at": 0.0, "map": {}})


def _craigslist_area(city: str, proxy_url: str, http_client: Any) -> tuple[int, str] | None:
    """``(areaId, country)`` for a Craigslist subdomain from the public Areas list (cached a week)."""
    with _CRAIGSLIST_LOCK:
        now = time.time()
        amap = _CRAIGSLIST_AREAS["map"]
        fresh = bool(amap) and now - float(_CRAIGSLIST_AREAS["at"]) < _CRAIGSLIST_AREAS_TTL_SEC
        if fresh or now - float(_CRAIGSLIST_AREAS["fail_at"]) < _CRAIGSLIST_AREAS_RETRY_SEC:
            return amap.get(city)
        try:
            response = _http_request("GET", _CRAIGSLIST_AREAS_URL, headers={"accept": "application/json"},
                                     proxy_url=proxy_url, http_client=http_client,
                                     browser=CRAIGSLIST_BROWSER_PROFILE)
            payload = _response_json(response) if _status_code(response) == 200 else None
            if not isinstance(payload, list) or not payload:
                raise ValueError("craigslist_areas_unrecognized")
            built: dict[str, tuple[int, str]] = {}
            for row in payload:
                if isinstance(row, dict) and row.get("Hostname") and str(row.get("AreaID") or "").isdigit():
                    built[str(row["Hostname"]).lower()] = (int(row["AreaID"]), str(row.get("Country") or "US").upper())
            if not built:
                raise ValueError("craigslist_areas_empty")
            _CRAIGSLIST_AREAS.update({"at": now, "fail_at": 0.0, "map": built})
            return built.get(city)
        except Exception:
            _CRAIGSLIST_AREAS["fail_at"] = now
            return amap.get(city)


def _craigslist_image_url(raw: Any) -> str:
    """``"3:00F0F_7JdFtnhECgj_0qu0t2"`` -> the 600x450 image URL (derived, never fetched)."""
    head, _, rest = str(raw or "").partition(":")
    parts = rest.split("_")
    if head != "3" or len(parts) != 3 or not all(re.fullmatch(r"[0-9A-Za-z]+", p) for p in parts):
        return ""
    return f"https://images.craigslist.org/{parts[0]}_{parts[1]}_{parts[2]}_600x450.jpg"


def _craigslist_norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip().lower()


def _craigslist_sapi_parse(payload: Any, *, domain: str, currency: str,
                           sent: dict[str, str]) -> list[dict[str, Any]] | None:
    """Normalized items from a search/full payload, or None when it is not a trustworthy answer."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or (isinstance(payload, dict) and payload.get("errors")):
        return None
    rows = data.get("items")
    if not isinstance(rows, list):
        return None
    # The answer must be for this city and carry every search option we sent; otherwise it may be
    # a broadened or redirected search, which must never be passed off as the user's exact one.
    location = data.get("location")
    if isinstance(location, dict) and _craigslist_norm(location.get("url")) != domain:
        return None
    echo = data.get("params")
    if not isinstance(echo, dict):
        return None
    for key, value in sent.items():
        if _craigslist_norm(echo.get(key)) != _craigslist_norm(value):
            return None
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in rows:
        try:
            tags = {e[0]: e[1:] for e in row[5:-1] if isinstance(e, list) and e and isinstance(e[0], int)}
            title = row[-1]
            slug, code = str(tags[6][0]), str(tags[13][0])
            if not isinstance(title, str) or not re.fullmatch(r"[A-Za-z0-9-]+", slug) \
                    or not re.fullmatch(r"[A-Za-z0-9]+", code):
                continue
            raw_price = row[3]
            price = float(raw_price) if isinstance(raw_price, (int, float)) and not isinstance(raw_price, bool) \
                and raw_price >= 0 else None
            url = f"https://www.craigslist.org/view/d/{slug}/{code}"
            images = tags.get(4) or []
            item = _normalized_item(
                site="craigslist", domain=domain, item_id=_item_id({}, url), url=url, title=title,
                price=price, currency=currency, photo_url=_craigslist_image_url(images[0] if images else ""),
            )
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        if item and item["item_id"] not in seen:
            seen.add(item["item_id"])
            out.append(item)
    if rows and not out:
        return None
    if not rows and int(_num(data.get("totalResultCount"), 0) or 0) > 0:
        return None
    return out


def _craigslist_sapi_fetch(
    query: str, *, city: str, domain: str, section: str, use_owner: bool,
    min_price: float | None, max_price: float | None, currency: str,
    proxy_url: str, http_client: Any, state: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """One exact search through Craigslist's JSON API.

    Returns the listings (newest first, possibly empty) with ``state`` set, or None when the caller
    should fall back to the HTML page. A 403/429 is definitive: ``state`` records it, the result is
    empty and the HTML page is not tried (no second request at a site that just refused us).
    """
    area = _craigslist_area(city, proxy_url, http_client)
    if area is None:
        return None
    area_id, country = area
    sent: dict[str, str] = {"sort": "date"}
    if str(query or "").strip():
        sent["query"] = str(query)
    if CRAIGSLIST_NEW_POSTS_ONLY:
        sent["postedToday"] = "1"
    if use_owner:
        sent["purveyor"] = "owner"
    if min_price is not None and _fmt_price(min_price):
        sent["min_price"] = _fmt_price(min_price)
    if max_price is not None and _fmt_price(max_price):
        sent["max_price"] = _fmt_price(max_price)
    wire = dict(sent)
    wire.update({
        "batch": f"{area_id}-0-{_CRAIGSLIST_SAPI_BATCH}-0-0",
        "cc": country if re.fullmatch(r"[A-Z]{2}", country) else "US",
        "lang": "en",
        "searchPath": section,
    })
    url = _CRAIGSLIST_SAPI_URL + "?" + "&".join(f"{k}={quote(str(v), safe='')}" for k, v in sorted(wire.items()))

    def done(items: list[dict[str, Any]], code: int = 200, error: str = "", ok: bool = True) -> list[dict[str, Any]]:
        state.update({"status_code": code, "error": error, "ok": ok})
        return [dict(i) for i in items]

    with _CRAIGSLIST_LOCK:
        key_lock = _CRAIGSLIST_KEY_LOCKS.setdefault(url, threading.Lock())
        if len(_CRAIGSLIST_KEY_LOCKS) > 2 * _CRAIGSLIST_SAPI_CACHE_MAX:
            for k in [k for k, lk in _CRAIGSLIST_KEY_LOCKS.items() if k != url and not lk.locked()]:
                _CRAIGSLIST_KEY_LOCKS.pop(k, None)
    with key_lock:  # identical concurrent searches share one fetch
        with _CRAIGSLIST_LOCK:
            hit = _CRAIGSLIST_SAPI_CACHE.get(url)
        if hit is not None and hit[0] > time.time():
            return done(hit[1])
        attempt = _new_state()
        try:
            response = _http_request(
                "GET", url,
                headers={"accept": "application/json", "accept-language": "en-US,en;q=0.9",
                         "referer": f"https://{domain}/", "origin": f"https://{domain}"},
                proxy_url=proxy_url, http_client=http_client, state=attempt,
                browser=CRAIGSLIST_BROWSER_PROFILE,
            )
        except Exception:
            return None
        code = _status_code(response)
        if code in (403, 429):
            return done([], code, "craigslist_rate_limited" if code == 429 else "craigslist_blocked", False)
        if code != 200:
            return None
        items = _craigslist_sapi_parse(_response_json(response), domain=domain, currency=currency, sent=sent)
        if items is None:
            return None
        ttl = float(_CRAIGSLIST_SAPI_TTL_SEC)
        try:
            match = re.search(r"max-age=(\d+)", str(response.headers.get("cache-control") or ""))
            if match:
                ttl = min(ttl, max(60.0, float(match.group(1))))
        except Exception:
            pass
        now = time.time()
        with _CRAIGSLIST_LOCK:
            if len(_CRAIGSLIST_SAPI_CACHE) >= _CRAIGSLIST_SAPI_CACHE_MAX:
                for k in [k for k, v in _CRAIGSLIST_SAPI_CACHE.items() if v[0] <= now]:
                    _CRAIGSLIST_SAPI_CACHE.pop(k, None)
                while len(_CRAIGSLIST_SAPI_CACHE) >= _CRAIGSLIST_SAPI_CACHE_MAX:
                    _CRAIGSLIST_SAPI_CACHE.pop(min(_CRAIGSLIST_SAPI_CACHE, key=lambda k: _CRAIGSLIST_SAPI_CACHE[k][0]))
            _CRAIGSLIST_SAPI_CACHE[url] = (now + ttl, items)
        return done(items)


def fetch_craigslist_items(
    query: str,
    *,
    location: str = "phoenix",
    category: str = "",
    owner_only: bool | None = None,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    proxy_url: str = "",
    http_client: Any = None,
    _state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch newest Craigslist search results for one city (pure HTTP/HTML).

    Automatically applies ``purveyor=owner`` when ``owner_only=True`` or when
    ``location`` / ``category`` / ``query`` requests cars/vehicles or owner-only.
    """
    state = _state if _state is not None else _new_state()
    city = clean_craigslist_city(location)
    domain = f"{city}.craigslist.org"
    currency = _fx.site_currency("craigslist", domain)
    section, use_owner = _resolve_craigslist_search(query, location=location, category=category, owner_only=owner_only)
    params: dict[str, Any] = {"query": str(query or ""), "sort": "date"}
    if use_owner:
        params["purveyor"] = "owner"
    if min_price is not None:
        params["min_price"] = _fmt_price(min_price)
    if max_price is not None:
        params["max_price"] = _fmt_price(max_price)
    # Small path first: Craigslist's JSON search API (see _craigslist_sapi_fetch). On any failure
    # other than a block/rate-limit we fall through to the HTML page below, as before.
    sapi_items = _craigslist_sapi_fetch(
        query, city=city, domain=domain, section=section, use_owner=use_owner,
        min_price=min_price, max_price=max_price, currency=currency,
        proxy_url=proxy_url, http_client=http_client, state=state,
    )
    if sapi_items is not None:
        if _state is None:
            mark_site_result("craigslist", bool(state.get("ok")), state.get("error") or "", state["status_code"])
        return sapi_items[:_CRAIGSLIST_RETURN_CAP]
    state.update(_new_state())
    url = f"https://{domain}/search/{section}?" + urlencode(params)
    headers = {
        "accept": "text/html,application/xhtml+xml",
        "accept-language": "en-US,en;q=0.9",
        "user-agent": DEFAULT_USER_AGENT,
    }
    try:
        response = _http_request("GET", url, headers=headers, proxy_url=proxy_url,
                                 http_client=http_client, state=state)
    except Exception:
        if _state is None:
            mark_site_result("craigslist", False, state.get("error") or "request_failed", state["status_code"])
        return []
    html_text = _response_text(response)
    if _status_code(response) >= 400:
        if _state is None:
            mark_site_result("craigslist", False, state.get("error") or f"http_{state['status_code']}", state["status_code"])
        return []

    items: list[dict[str, Any]] = []
    seen: set[int] = set()

    def add(item: dict[str, Any] | None) -> None:
        if item and item["item_id"] not in seen:
            seen.add(item["item_id"])
            items.append(item)

    for attrs, body in _blocks(html_text, "li", "cl-static-search-result"):
        outer = _tag_attrs("<li " + attrs + ">")
        href = _first_href(body)
        item_id = _item_id({"id": outer.get("data-pid") or outer.get("data-id")}, href)
        if item_id is None:
            continue
        if href.startswith("/"):
            href = f"https://{domain}{href}"
        title = _text_of_class(body, "title") or _text_of_class(body, "posting-title") or _strip_tags(body)
        price, price_currency = _price_from_text(_text_of_class(body, "price")), ""
        add(_normalized_item(
            site="craigslist", domain=domain, item_id=item_id, url=href or f"https://{domain}/d/sss/{item_id}.html",
            title=title, price=price, currency=price_currency or currency,
            photo_url=_image_url(body),
        ))

    # Fallback: plain /d/.../<id>.html anchors used by older Craigslist markup.
    if not items:
        for match in re.finditer(r"<a\b([^>]*)>(.*?)</a>", html_text or "", re.I | re.S):
            attrs = _tag_attrs("<a " + match.group(1) + ">")
            href = _html.unescape(attrs.get("href") or "")
            id_match = re.search(r"/d/[^/\s]+/[^/\s]+/(\d+)\.html", href)
            if not id_match:
                continue
            item_id = int(id_match.group(1))
            title = _strip_tags(match.group(2))
            price_match = re.search(r"<[^>]*class=[\"'][^\"']*\bprice\b[^\"']*[\"'][^>]*>(.*?)</", match.group(2), re.I | re.S)
            add(_normalized_item(
                site="craigslist", domain=domain, item_id=item_id,
                url=urljoin(f"https://{domain}", href), title=title,
                price=_price_from_text(price_match.group(1) if price_match else ""),
                currency=currency,
            ))

    for item in _craigslist_jsonld_items(html_text, domain, currency):
        add(item)

    if not items and "ld_searchpage_data" not in html_text and "cl-static-search-results" not in html_text:
        # A 200 that is not a Craigslist results page (block / interstitial) is a failed poll,
        # not an empty search.
        state["ok"] = False
        state["error"] = "craigslist_unrecognized_page"
        if _state is None:
            mark_site_result("craigslist", False, state["error"], state["status_code"])
        return []

    if _state is None:
        mark_site_result("craigslist", True, "", state["status_code"])
    return items[: max(1, min(96, int(per_page or 24)))]


# ---------------------------------------------------------- Wallapop
_WALLAPOP_PATHS = (
    "data.section.payload.items",
    "data.section.payload.search_objects",
    "data.section.payload.search_items",
    "data.payload.items",
    "data.items",
    "search_objects",
    "items",
)


def _dig(payload: Any, path: str) -> Any:
    node = payload
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _find_item_list(payload: Any, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 6:
        return []
    for path in _WALLAPOP_PATHS:
        value = _dig(payload, path)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
    if isinstance(payload, list):
        if payload and isinstance(payload[0], dict):
            keys = set(payload[0])
            if (keys & {"id", "item_id", "_id", "itemId"}) and (keys & {"title", "name", "description"}):
                return [row for row in payload if isinstance(row, dict)]
        for value in payload:
            found = _find_item_list(value, depth + 1)
            if found:
                return found
    if isinstance(payload, dict):
        for value in payload.values():
            found = _find_item_list(value, depth + 1)
            if found:
                return found
    return []


def _wallapop_price(raw: dict[str, Any]) -> tuple[float | None, str]:
    source = raw.get("price")
    currency = ""
    value: Any = None
    if isinstance(source, dict):
        value = source.get("amount") or source.get("value") or source.get("price") or source.get("formattedAmount")
        currency = str(source.get("currency_code") or source.get("currency") or "")
    elif isinstance(source, (list, tuple)) and source:
        value = source[0]
    else:
        value = source
    if value is None:
        value = raw.get("sale_price") or raw.get("price_value")
    price = _num(str(value).replace(",", ".")) if value is not None else None
    cents = _num(raw.get("price_cents") or raw.get("priceCents"))
    if price is None and cents is not None:
        price = cents / 100.0
    return price, currency.upper()


_WALLAPOP_SEARCH_URL = "https://api.wallapop.com/api/v3/search"


def _wallapop_location_params(location: str) -> dict[str, str]:
    """Parse an explicit "lat,lon" or "lat,lon,km" location into search params.

    Wallapop geolocates by IP when no coordinates are sent (the proxy's metro, not the
    user's), so coordinates are forwarded exactly as given. A radius is only sent when
    the caller supplied one.
    """
    parts = [p.strip() for p in str(location or "").split(",")]
    if len(parts) < 2:
        return {}
    lat, lon = _num(parts[0]), _num(parts[1])
    if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return {}
    out = {"latitude": f"{lat:g}", "longitude": f"{lon:g}"}
    if len(parts) >= 3:
        km = _num(parts[2])
        if km is not None and km > 0:
            out["distance_in_km"] = f"{km:g}"
    return out


def _wallapop_image(raw: dict[str, Any]) -> str:
    images = raw.get("images")
    if isinstance(images, list):
        for image in images:
            if not isinstance(image, dict):
                continue
            urls = image.get("urls") if isinstance(image.get("urls"), dict) else {}
            for key in ("medium", "small", "big"):
                value = _str(urls.get(key))
                if value:
                    return value
            value = _str(image.get("url"))
            if value:
                return value
    return _photo(raw)


def _wallapop_rows(payload: Any) -> list[dict[str, Any]] | None:
    """Item rows of a search response, or None when the payload is not a search response."""
    if not isinstance(payload, dict):
        return None
    rows = _dig(payload, "data.section.payload.items")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    found = _find_item_list(payload)
    return found or None


def fetch_wallapop_items(
    query: str,
    *,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    location: str = "",
    proxy_url: str = "",
    http_client: Any = None,
    _state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch Wallapop v3 search results (JSON API, X-DeviceOS header), newest first."""
    state = _state if _state is not None else _new_state()
    params: dict[str, Any] = {
        "source": "search_box",
        "keywords": str(query or ""),
        "order_by": "newest",
    }
    params.update(_wallapop_location_params(location))
    if min_price is not None:
        params["min_sale_price"] = _fmt_price(min_price)
    if max_price is not None:
        params["max_sale_price"] = _fmt_price(max_price)
    url = _WALLAPOP_SEARCH_URL + "?" + urlencode(params)
    headers = {
        "accept": "application/json",
        "accept-language": "es-ES,es;q=0.9,en;q=0.8",
        "user-agent": DEFAULT_USER_AGENT,
        "x-deviceos": "0",
    }

    def fail(error: str, code: int = 0) -> list[dict[str, Any]]:
        state["ok"] = False
        state["error"] = state.get("error") or error
        if code:
            state["status_code"] = code
        if _state is None:
            mark_site_result("wallapop", False, state["error"], state["status_code"])
        return []

    try:
        response = _http_request("GET", url, headers=headers, proxy_url=proxy_url,
                                 http_client=http_client, state=state)
    except Exception:
        return fail("request_failed")
    if _status_code(response) >= 400:
        return fail(f"http_{state['status_code']}")
    if not state.get("ok", True):
        return fail(f"http_{state['status_code']}")
    rows = _wallapop_rows(_response_json(response))
    if rows is None:
        # 200 without a search payload (block/interstitial page): never report it as an empty feed.
        return fail("wallapop_unexpected_payload", state.get("status_code") or 502)
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw in rows[: max(1, min(96, int(per_page or 24)))]:
        raw_id = raw.get("id") or raw.get("item_id") or raw.get("itemId")
        slug_value = _str(raw.get("web_slug"))
        url_value = _str(raw.get("web_link") or raw.get("url") or raw.get("detail_url") or raw.get("permalink"))
        if not url_value and slug_value:
            url_value = f"https://es.wallapop.com/item/{slug_value}"
        elif url_value.startswith("/"):
            url_value = f"https://es.wallapop.com{url_value}"
        if not url_value:
            slug = _slug(raw.get("title") or raw.get("name") or "item")
            url_value = f"https://es.wallapop.com/item/{slug}-{raw_id}"
        # Real ids are opaque hashes; the numeric tail of web_slug is the stable public id.
        slug_id = re.search(r"-(\d{6,})$", slug_value)
        id_source = {"id": slug_id.group(1)} if slug_id else {"id": raw_id}
        seller = raw.get("user") if isinstance(raw.get("user"), dict) else (raw.get("seller") if isinstance(raw.get("seller"), dict) else {})
        title = _str(raw.get("title") or raw.get("name"))
        price, currency = _wallapop_price(raw)
        item = _normalized_item(
            site="wallapop", domain="es.wallapop.com",
            item_id=_item_id(id_source, url_value), url=url_value, title=title,
            price=price, currency=currency or "EUR",
            description=_str(raw.get("description")),
            photo_url=_wallapop_image(raw), seller=seller,
            brand=_str(raw.get("brand")),
        )
        if item and item["item_id"] not in seen:
            seen.add(item["item_id"])
            out.append(item)
    if _state is None:
        mark_site_result("wallapop", True, "", state["status_code"])
    return out


# impit TLS/HTTP2 profile for Kleinanzeigen only (the default chrome131 is stale).
# With a phone user agent the site serves its light mobile result list (about 180 KB raw / 22 KB
# gzip, ~30 ads) instead of the desktop app page (about 840 KB raw / 85 KB gzip, ~25 ads).












# Keep parsed public listings, never page bodies or proxy credentials. A validator
# only saves bandwidth when the origin explicitly confirms the page is unchanged.
_KA_LOCK = threading.Lock()
_KA_VALIDATORS: OrderedDict[str, tuple[dict[str, str], list[dict[str, Any]]]] = OrderedDict()






# impit TLS/HTTP2 profile for Leboncoin only (the default chrome131 is stale).






















# ---------------------------------------------------------- Facebook Marketplace
def fetch_facebook_items(
    query: str,
    *,
    location: str = "phoenix",
    lat: float | None = None,
    lng: float | None = None,
    radius_km: int = 65,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    proxy_url: str = "",
    fb_location_id: str = "",
    http_client: Any = None,
    browser_runner: Callable[..., Any] | None = None,
    use_browser: bool | None = None,
    _state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch Facebook Marketplace listings via local Puppeteer bridge + SSR HTML fallback."""
    from vinted_platform import fbm_bridge

    state = _state if _state is not None else _new_state()
    # The small stateless request needs coordinates. City names the bridge knows resolve
    # locally; a zip code or any other US place is geocoded once per process (a sub-1 KB
    # request, cached) so those users are not pushed onto the ~150 KB page path.
    if (lat is None or lng is None) and http_client is None and browser_runner is None and not use_browser:
        rlat, rlng = fbm_bridge.resolve_location_coords(location, lat, lng)
        if rlat is None or rlng is None:
            loc_text = _str(location)
            is_zip = bool(re.match(r"^\d{5}$", loc_text))
            try:
                geo = _offerup_geocode(loc_text if is_zip else "", "" if is_zip else loc_text, proxy_url, None)
            except Exception:
                geo = None
            if geo is not None:
                lat, lng = geo
    items = fbm_bridge.fetch_facebook_marketplace(
        query,
        location=location,
        lat=lat,
        lng=lng,
        radius_km=radius_km,
        max_price=max_price,
        min_price=min_price,
        per_page=per_page,
        proxy_url=proxy_url,
        fb_location_id=fb_location_id,
        http_client=http_client,
        browser_runner=browser_runner,
        use_browser=use_browser,
        http_request_fn=_http_request,
        state=state,
    )
    if _state is None:
        ok = bool(state.get("ok", True))
        code = int(state.get("status_code") or 200)
        mark_site_result("facebook", ok and code < 400, str(state.get("error") or ""), code)
    return items


# ---------------------------------------------------------- OfferUp
_OFFERUP_GRAPHQL_URL = "https://offerup.com/api/graphql"
_OFFERUP_SEARCH_URL = "https://offerup.com/search"
_OFFERUP_BLOCK_RE = re.compile(r"access blocked|cf-mitigated|just a moment|px-captcha|perimeterx", re.I)
# impit TLS/HTTP2 profile for OfferUp only (the stale default chrome131 also works today; kept in line with Mercari).
OFFERUP_BROWSER_PROFILE = os.environ.get("OFFERUP_BROWSER_PROFILE", "chrome157").strip() or "chrome157"
# The site's own web client query (GetModularFeed), cut down to aliased alert fields.
# Ad tiles (sponsored seller ads, display ads) do not match the inline fragment and come back as bare {}.
_OFFERUP_FEED_QUERY = (
    "query GetModularFeed($searchParams:[SearchParam]){modularFeed(params:$searchParams){looseTiles{"
    "...on ModularFeedTileListing{l:listing{i:listingId c:conditionText m:image{u:url}p:price t:title}}}}}"
)
# The web client's own zip/place -> lat/lon lookup (the feed ignores zipCode and uses lat/lon, else the caller's IP).
_OFFERUP_GEOCODE_QUERY = (
    "query GeocodeLocation($input: GeocodeLocationInput!) { geocodeLocation(input: $input) { "
    "location { latitude longitude } } }"
)
_OFFERUP_GEO_LOCK = threading.Lock()
_OFFERUP_GEO_CACHE: dict[str, tuple[float, float]] = {}  # zip / place text -> (lat, lon); never expires
_OFFERUP_GEO_CACHE_MAX = 4096


def reset_offerup_geocode_cache() -> None:
    with _OFFERUP_GEO_LOCK:
        _OFFERUP_GEO_CACHE.clear()


def _offerup_is_blocked(status_code: int, text: str) -> bool:
    if status_code in (403, 429):
        return True
    return bool(_OFFERUP_BLOCK_RE.search((text or "")[:4000]))


def _offerup_graphql(operation: str, query: str, variables: dict[str, Any], proxy_url: str,
                     http_client: Any, state: dict[str, Any]) -> Any:
    """POST one GraphQL operation. The WAF 403s any request lacking the x-ou-operation-name header."""
    return _http_request(
        "POST",
        _OFFERUP_GRAPHQL_URL,
        headers={
            "content-type": "application/json",
            "accept": "application/json",
            "x-ou-operation-name": operation,
        },
        json_body={"operationName": operation, "variables": variables, "query": query},
        proxy_url=proxy_url,
        http_client=http_client,
        state=state,
        browser=OFFERUP_BROWSER_PROFILE,
    )


def _offerup_geocode(zip_code: str, location: str, proxy_url: str, http_client: Any) -> tuple[float, float] | None:
    """Resolve a zip (or free-text place) to (lat, lon) once per process; None when it cannot be resolved."""
    zip_code = _str(zip_code)
    place = _str(location)
    if zip_code:
        key, geo_input = f"zip:{zip_code}", {"zipcode": zip_code}
    elif place:
        key, geo_input = f"q:{place.lower()}", {"query": place}
    else:
        return None
    with _OFFERUP_GEO_LOCK:
        hit = _OFFERUP_GEO_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        response = _offerup_graphql("GeocodeLocation", _OFFERUP_GEOCODE_QUERY, {"input": geo_input},
                                    proxy_url, http_client, _new_state())
        if _status_code(response) != 200:
            return None
        payload = _response_json(response)
        loc = _dig(payload, "data.geocodeLocation.location") if isinstance(payload, dict) else None
        lat_v = _num(loc.get("latitude")) if isinstance(loc, dict) else None
        lng_v = _num(loc.get("longitude")) if isinstance(loc, dict) else None
    except Exception:
        return None
    if lat_v is None or lng_v is None:
        return None
    with _OFFERUP_GEO_LOCK:
        if len(_OFFERUP_GEO_CACHE) >= _OFFERUP_GEO_CACHE_MAX:
            _OFFERUP_GEO_CACHE.clear()
        _OFFERUP_GEO_CACHE[key] = (lat_v, lng_v)
    return lat_v, lng_v


def _offerup_normalize_tile(tile: Any) -> dict[str, Any] | None:
    """One ModularFeedTileListing (full or aliased) -> normalized item; ads/malformed give None."""
    if not isinstance(tile, dict):
        return None
    if tile.get("__typename") not in (None, "ModularFeedTileListing"):
        return None  # ModularFeedTileSellerAd / GoogleDisplayAd are paid placements, not new listings
    listing = tile.get("listing") if isinstance(tile.get("listing"), dict) else tile.get("l")
    if not isinstance(listing, dict):
        return None
    raw_id = _str(listing.get("listingId") or listing.get("i"))
    title = _str(listing.get("title") or listing.get("t"))
    if not raw_id or not title:
        return None
    # Listing ids are UUIDs: hash them (the shared _item_id would grab a 4+ digit run and collide).
    item_id = int(hashlib.sha1(raw_id.encode("utf-8", "replace")).hexdigest()[:12], 16) % (2 ** 53)
    image = listing.get("image") if isinstance(listing.get("image"), dict) else listing.get("m")
    photo_url = _str(image.get("url") or image.get("u")) if isinstance(image, dict) else ""
    raw_price = listing.get("price") if listing.get("price") is not None else listing.get("p")
    cond = listing.get("conditionText") if listing.get("conditionText") is not None else listing.get("c")
    return _normalized_item(
        site="offerup",
        domain="offerup.com",
        item_id=item_id,
        url=f"https://offerup.com/item/detail/{raw_id}/",
        title=title,
        price=_price_from_text(_str(raw_price)),
        currency="USD",
        photo_url=photo_url,
        condition=_str(cond),
    )


def _offerup_parse_tiles(tiles: Any) -> list[dict[str, Any]] | None:
    """Listings from a looseTiles array (order kept), or None when it is not a list at all."""
    if not isinstance(tiles, list):
        return None
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for tile in tiles:
        item = _offerup_normalize_tile(tile)
        if item and item["item_id"] not in seen:
            seen.add(item["item_id"])
            out.append(item)
    return out


def _offerup_parse_graphql(payload: Any) -> list[dict[str, Any]] | None:
    """Listings from a GetModularFeed response; None when the body is not a modularFeed result."""
    if not isinstance(payload, dict) or payload.get("errors"):
        return None
    return _offerup_parse_tiles(_dig(payload, "data.modularFeed.looseTiles"))


def _walk_json_for_listings(node: Any, *, priority_keys: tuple[str, ...], depth: int = 0) -> list[dict[str, Any]]:
    if depth > 11 or not isinstance(node, (dict, list)):
        return []
    if isinstance(node, list):
        if node and isinstance(node[0], dict):
            sample = node[0]
            inner = sample.get("listing") if isinstance(sample.get("listing"), dict) else sample
            if isinstance(inner, dict) and (
                inner.get("id") or inner.get("pk") or inner.get("listingId") or inner.get("url")
            ) and (inner.get("title") or inner.get("name") or inner.get("params")):
                return [row for row in node if isinstance(row, dict)]
        for child in node:
            found = _walk_json_for_listings(child, priority_keys=priority_keys, depth=depth + 1)
            if found:
                return found
        return []
    for key in priority_keys:
        if key in node:
            found = _walk_json_for_listings(node[key], priority_keys=priority_keys, depth=depth + 1)
            if found:
                return found
    for key, val in node.items():
        if key in priority_keys:
            continue
        found = _walk_json_for_listings(val, priority_keys=priority_keys, depth=depth + 1)
        if found:
            return found
    return []


def _extract_next_data_json(html_text: str) -> Any:
    match = re.search(
        r'<script\s[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html_text or "",
        re.I | re.S,
    )
    if not match:
        return None
    try:
        return _json.loads(match.group(1))
    except (ValueError, TypeError):
        return None


def _offerup_parse_html(html_text: str) -> list[dict[str, Any]] | None:
    """Listings from the SSR search page (__NEXT_DATA__ searchFeedResponse); None when the page has no feed."""
    next_data = _extract_next_data_json(html_text)
    if not isinstance(next_data, dict):
        return None
    return _offerup_parse_tiles(_dig(next_data, "props.pageProps.searchFeedResponse.looseTiles"))
def _filter_items_price(
    items: list[dict[str, Any]],
    min_price: float | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    if min_price is None and max_price is None:
        return items
    out: list[dict[str, Any]] = []
    for item in items:
        price = item.get("price")
        if price is not None:
            pf = _num(price)
            if pf is not None:
                if min_price is not None and pf < float(min_price):
                    continue
                if max_price is not None and pf > float(max_price):
                    continue
        out.append(item)
    return out


def _offerup_price_param(value: float) -> str:
    number = float(value)
    return str(int(number)) if number == int(number) else f"{number:.2f}".rstrip("0")


def fetch_offerup_items(
    query: str,
    *,
    location: str = "",
    zip_code: str = "",
    lat: float | None = None,
    lng: float | None = None,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    proxy_url: str = "",
    http_client: Any = None,
    _state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch OfferUp US listings, newest first: GetModularFeed GraphQL (~5 KB), SSR search page fallback (~78 KB)."""
    from vinted_platform import fbm_bridge

    state = _state if _state is not None else _new_state()
    limit = max(1, min(96, int(per_page or 24)))
    q = _str(query)
    if not q:
        return []

    def _finish(items: list[dict[str, Any]], ok: bool, error: str = "", code: int = 200) -> list[dict[str, Any]]:
        state["ok"] = ok
        state["error"] = "" if ok else error
        state["status_code"] = code
        if _state is None:
            mark_site_result("offerup", ok, state["error"], code)
        return items

    # Location: the feed ignores zipCode and falls back to the caller's IP, so send lat/lon.
    eff_zip = _str(zip_code)
    if not eff_zip and re.match(r"^\d{5}$", _str(location)):
        eff_zip = _str(location)
    rlat, rlng = fbm_bridge.resolve_location_coords(location, lat, lng)
    if rlat is None or rlng is None:
        rlat = rlng = None
        if eff_zip or _str(location):
            coords = _offerup_geocode(eff_zip, "" if eff_zip else _str(location), proxy_url, http_client)
            if coords is None:
                # Serving the IP's area instead of the user's would be silently wrong.
                return _finish([], False, "offerup_location_unresolved", 502)
            rlat, rlng = coords

    params: dict[str, str] = {"q": q, "platform": "web", "sort": "-posted"}
    if rlat is not None and rlng is not None:
        params["lat"] = f"{float(rlat):.6f}".rstrip("0").rstrip(".")
        params["lon"] = f"{float(rlng):.6f}".rstrip("0").rstrip(".")
    if min_price is not None:
        params["PRICE_MIN"] = _offerup_price_param(min_price)
    if max_price is not None:
        params["PRICE_MAX"] = _offerup_price_param(max_price)

    def _result(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return _finish(_filter_items_price(items, min_price=min_price, max_price=max_price)[:limit], True)

    # Strategy 1: the web client's GetModularFeed over POST /api/graphql (no cookie, token or hash needed).
    gql_error = ""
    try:
        gql_resp = _offerup_graphql(
            "GetModularFeed", _OFFERUP_FEED_QUERY,
            {"searchParams": [{"key": k, "value": v} for k, v in params.items()]},
            proxy_url, http_client, _new_state(),
        )
        gql_code = _status_code(gql_resp)
        gql_text = _response_text(gql_resp)
        if gql_code == 200 and not _offerup_is_blocked(gql_code, gql_text):
            items = _offerup_parse_graphql(_response_json(gql_resp))
            if items is not None:
                return _result(items)
            gql_error = "offerup_bad_payload"
        else:
            gql_error = "offerup_blocked" if _offerup_is_blocked(gql_code, gql_text) else f"http_{gql_code}"
    except Exception as exc:
        gql_error = f"{type(exc).__name__}: {exc}"[:200]

    # Strategy 2: SSR search page (__NEXT_DATA__ holds the same feed; ~78 KB gzip).
    html_state = _new_state()
    html_headers = {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
    }
    if "lat" in params:
        # The page ignores lat/lon in the URL; it takes its search location from the ou.location cookie.
        html_headers["cookie"] = "ou.location=" + quote(_json.dumps(
            {**({"zipCode": eff_zip} if eff_zip else {}), "latitude": float(params["lat"]),
             "longitude": float(params["lon"]), "source": "zipcode"},
            separators=(",", ":")), safe="")
    try:
        html_resp = _http_request(
            "GET",
            f"{_OFFERUP_SEARCH_URL}?{urlencode(params)}",
            headers=html_headers,
            proxy_url=proxy_url,
            http_client=http_client,
            state=html_state,
            browser=OFFERUP_BROWSER_PROFILE,
        )
    except Exception as exc:
        return _finish([], False, html_state.get("error") or f"{type(exc).__name__}: {exc}"[:200],
                       int(html_state.get("status_code") or 0) or 502)

    html_code = _status_code(html_resp)
    html_text = _response_text(html_resp)
    if not 200 <= html_code < 300:
        blocked = _offerup_is_blocked(html_code, html_text)
        return _finish([], False, "offerup_blocked" if blocked else f"http_{html_code}", html_code or 502)
    items = _offerup_parse_html(html_text)
    if items is None:
        blocked = _offerup_is_blocked(html_code, html_text)
        err = "offerup_blocked" if blocked else f"offerup_parse_failed ({gql_error})"
        return _finish([], False, err, 403 if blocked else 502)
    return _result(items)
# ---------------------------------------------------------- Mercari
_MERCARI_API_URL = "https://www.mercari.com/v1/api"
_MERCARI_INIT_URL = "https://www.mercari.com/v1/initialize"
_MERCARI_BLOCK_RE = re.compile(r"just a moment|cf-mitigated|cloudflare|px-captcha", re.I)
# impit TLS/HTTP2 profile for Mercari only (chrome131 gets a Cloudflare challenge there).
MERCARI_BROWSER_PROFILE = os.environ.get("MERCARI_BROWSER_PROFILE", "chrome157").strip() or "chrome157"
# Aliased query without photos (thumbnail URL derived deterministically from item id -> saves ~45% bytes).
_MERCARI_QUERY = (
    "query searchFacetQuery($criteria:SearchInput!){search(criteria:$criteria){itemsList{"
    "i:id n:name p:price b:brand{n:name}c:itemCondition{n:name}s:itemSize{n:name}}}}"
)
_MERCARI_TOKEN_TTL_FALLBACK_SEC = 24 * 3600
_MERCARI_TOKEN_EARLY_SEC = 24 * 3600
_MERCARI_TOKEN_RETRY_SEC = 60.0   # after every route failed, wait this long before asking again
_MERCARI_TOKEN_KEY = "shared"
_MERCARI_TOKEN_LOCK = threading.Lock()
# One guest token serves every search on every proxy: Mercari does not tie it to an IP and it
# lasts a week, while /v1/initialize is the only step datacenter IPs get challenged on.
# "shared" -> (accessToken, csrf, refresh-after epoch, Mercari's own expiry epoch)
_MERCARI_TOKENS: dict[str, tuple[str, str, float, float]] = {}
_MERCARI_TOKEN_RESI_TRIES = 3     # /v1/initialize is challenged about half the time on any IP
_MERCARI_TOKEN_FAIL: dict[str, float] = {"until": 0.0}


class _MercariHttpError(Exception):
    def __init__(self, code: int, text: str = "") -> None:
        super().__init__(f"mercari_http_{code}")
        self.code = int(code or 0)
        self.text = text or ""


def reset_mercari_token_cache() -> None:
    with _MERCARI_TOKEN_LOCK:
        _MERCARI_TOKENS.clear()
        _MERCARI_TOKEN_FAIL["until"] = 0.0


def _mercari_jwt_exp(token: str) -> float | None:
    import base64

    try:
        payload_b64 = token.split(".")[1]
        payload = _json.loads(base64.urlsafe_b64decode(payload_b64 + "=" * (-len(payload_b64) % 4)))
        return float(payload["exp"])
    except Exception:
        return None


def _mercari_token_expiry(token: str) -> float:
    """When to fetch a replacement (epoch s): JWT exp minus a day, else now + 24 h."""
    now = time.time()
    exp = _mercari_jwt_exp(token)
    if exp is None:
        return now + _MERCARI_TOKEN_TTL_FALLBACK_SEC
    return max(exp - _MERCARI_TOKEN_EARLY_SEC, now + 60) if exp > now else now


def _mercari_token_hard_expiry(token: str, refresh_after: float) -> float:
    """When Mercari itself stops accepting the token. Until then a failed refresh costs nothing:
    the current token keeps serving searches."""
    exp = _mercari_jwt_exp(token)
    return max(refresh_after, exp - 60.0) if exp is not None else refresh_after


def _mercari_initialize(proxy_url: str, http_client: Any, referer: str) -> tuple[str, str]:
    """One /v1/initialize call. Raises _MercariHttpError when it is refused or malformed."""
    response = _http_request(
        "GET",
        _MERCARI_INIT_URL,
        headers={"accept": "application/json", "referer": referer},
        proxy_url=proxy_url,
        http_client=http_client,
        browser=MERCARI_BROWSER_PROFILE,
    )
    code = _status_code(response)
    text = _response_text(response)
    if code != 200 or _MERCARI_BLOCK_RE.search(text or ""):
        raise _MercariHttpError(code or 403, text)
    payload = _response_json(response)
    token = _str(payload.get("accessToken")) if isinstance(payload, dict) else ""
    csrf = _str(payload.get("csrf")) if isinstance(payload, dict) else ""
    if not token or not csrf:
        raise _MercariHttpError(502, "mercari_initialize_no_token")
    return token, csrf


def _mercari_refresh_token(proxy_url: str, referer: str) -> tuple[str, str]:
    """Fetch a new guest token through the caller's own connection."""
    return _mercari_initialize(proxy_url, None, referer)


def _mercari_guest_token(proxy_url: str, http_client: Any, referer: str,
                         *, bad_token: str = "") -> tuple[str, str]:
    """Return the shared (accessToken, csrf), fetching /v1/initialize only when it is missing,
    about to expire, or was just rejected (``bad_token``)."""
    with _MERCARI_TOKEN_LOCK:
        now = time.time()
        cached = _MERCARI_TOKENS.get(_MERCARI_TOKEN_KEY)
        if cached is not None and bad_token and cached[0] == bad_token:
            _MERCARI_TOKENS.pop(_MERCARI_TOKEN_KEY, None)
            cached = None
        if cached is not None and cached[2] > now:
            return cached[0], cached[1]
        if http_client is not None:
            token, csrf = _mercari_initialize(proxy_url, http_client, referer)
        else:
            # Past its refresh time the current token still works for about a day; searches keep
            # using it while a replacement cannot be fetched.
            spare = (cached[0], cached[1]) if cached is not None and cached[3] > now else None
            if _MERCARI_TOKEN_FAIL["until"] > now:
                if spare is not None:
                    return spare
                raise _MercariHttpError(503, "mercari_token_unavailable")
            try:
                token, csrf = _mercari_refresh_token(proxy_url, referer)
            except _MercariHttpError:
                _MERCARI_TOKEN_FAIL["until"] = time.time() + _MERCARI_TOKEN_RETRY_SEC
                if spare is not None:
                    return spare
                raise
        refresh_after = _mercari_token_expiry(token)
        _MERCARI_TOKENS[_MERCARI_TOKEN_KEY] = (token, csrf, refresh_after,
                                               _mercari_token_hard_expiry(token, refresh_after))
        return token, csrf


def _mercari_search_request(body: dict[str, Any], referer: str, proxy_url: str, http_client: Any,
                            state: dict[str, Any]) -> Any:
    """POST the search with the guest token; on a 401 refresh the token once and retry once."""
    response: Any = None
    bad_token = ""
    for _attempt in range(2):
        token, csrf = _mercari_guest_token(proxy_url, http_client, referer, bad_token=bad_token)
        response = _http_request(
            "POST",
            f"{_MERCARI_API_URL}?operationName=searchFacetQuery",
            headers={
                "accept": "*/*",
                "content-type": "application/json",
                "authorization": f"Bearer {token}",
                "x-csrf-token": csrf,
                "origin": "https://www.mercari.com",
                "referer": f"{referer}&sortBy=2",
                "apollographql-client-name": "web",
                "x-platform": "web",
                "accept-language": "en-US,en;q=0.9",
            },
            json_body=body,
            proxy_url=proxy_url,
            http_client=http_client,
            state=state,
            browser=MERCARI_BROWSER_PROFILE,
        )
        if _status_code(response) != 401:
            break
        bad_token = token
    return response


def _mercari_is_empty_result(payload: Any) -> bool:
    """True when Mercari answered the search properly and simply has nothing for it."""
    try:
        rows = payload["data"]["search"]["itemsList"]
    except (KeyError, TypeError):
        return False
    return isinstance(rows, list) and not rows


def fetch_mercari_items(
    query: str,
    *,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    proxy_url: str = "",
    http_client: Any = None,
    browser_runner: Callable[..., Any] | None = None,
    use_browser: bool | None = None,
    _state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch Mercari US listings: pure-HTTP searchFacetQuery first, Puppeteer fallback."""
    from vinted_platform import fbm_bridge

    state = _state if _state is not None else _new_state()
    limit = max(1, min(96, int(per_page or 24)))
    q = _str(query)
    if not q:
        return []

    variables: dict[str, Any] = {
        "criteria": {
            "query": q,
            "sortBy": 2,
            "length": limit,
            "itemStatuses": [1],
        }
    }
    if min_price is not None:
        variables["criteria"]["minPrice"] = int(round(float(min_price) * 100))
    if max_price is not None:
        variables["criteria"]["maxPrice"] = int(round(float(max_price) * 100))
    body = {"operationName": "searchFacetQuery", "variables": variables, "query": _MERCARI_QUERY}
    referer = f"https://www.mercari.com/search/?keyword={quote_plus(q)}"

    http_items: list[dict[str, Any]] = []
    http_failed = False
    http_blocked = False
    if use_browser is not True:
        http_state = _new_state()
        try:
            try:
                response = _mercari_search_request(body, referer, proxy_url, http_client, http_state)
            except _MercariHttpError as exc:
                response = _SimpleResponse(exc.code, exc.text)
            code = _status_code(response)
            text = _response_text(response)
            if code == 200 and not _MERCARI_BLOCK_RE.search(text or ""):
                payload = _response_json(response)
                http_items = fbm_bridge.extract_mercari_listings_from_payload(payload)
                # A proper answer with no listings is a healthy poll of a narrow search, not a
                # failure: it must not start the browser fallback or count against the site.
                if http_items or _mercari_is_empty_result(payload):
                    state["status_code"] = 200
                    state["ok"] = True
                    state["error"] = ""
                    if _state is None:
                        mark_site_result("mercari", True, "", 200)
                    return _filter_items_price(http_items, min_price=min_price, max_price=max_price)[:limit]
            else:
                http_failed = True
                token_missing = code == 503 and (text or "").startswith("mercari_token_unavailable")
                http_blocked = code in (403, 429) or bool(_MERCARI_BLOCK_RE.search(text or ""))
                state["status_code"] = code or 403
                if token_missing:
                    state["error"] = "mercari_token_unavailable"
                else:
                    state["error"] = "mercari_blocked" if http_blocked else f"http_{code}"
                state["ok"] = False
        except Exception as exc:
            http_failed = True
            state["status_code"] = http_state.get("status_code") or 0
            state["error"] = http_state.get("error") or f"{type(exc).__name__}: {exc}"
            state["ok"] = False

    # Optional local Puppeteer fallback (always used when browser_runner is injected or use_browser=True)
    should_try_browser = (
        browser_runner is not None
        or use_browser is True
        or (use_browser is None and http_client is None)
    )
    if should_try_browser:
        res = fbm_bridge.run_local_browser_fetch(
            "mercari",
            q,
            min_price=min_price,
            max_price=max_price,
            limit=limit,
            proxy_url=proxy_url,
            browser_runner=browser_runner,
        )
        if res.get("ok"):
            state["status_code"] = 200
            state["ok"] = True
            state["error"] = ""
            if _state is None:
                mark_site_result("mercari", True, "", 200)
            return _filter_items_price(res.get("listings") or [], min_price=min_price, max_price=max_price)[:limit]
        if not state.get("error"):
            state["ok"] = False
            state["status_code"] = 502
            state["error"] = _str(res.get("error")) or "mercari_bridge_failed"

    if _state is None:
        ok = bool(state.get("ok", not http_failed))
        code = int(state.get("status_code") or (403 if http_blocked else 200))
        mark_site_result("mercari", ok and code < 400, str(state.get("error") or ""), code)
    return []


# ---------------------------------------------------------- Kijiji (Canada)
_KIJIJI_LOC_SLUGS: dict[str, tuple[str, str]] = {
    "canada": ("canada", "l0"),
    "toronto": ("city-of-toronto", "l1700273"),
    "vancouver": ("vancouver", "l1700287"),
    "montreal": ("ville-de-montreal", "l1700281"),
    "calgary": ("calgary", "l1700199"),
    "edmonton": ("edmonton", "l1700203"),
    "ottawa": ("ottawa", "l1700185"),
    "winnipeg": ("winnipeg", "l1700192"),
    "halifax": ("city-of-halifax", "l1700321"),
}


def _kijiji_price(raw: Any) -> float | None:
    if isinstance(raw, dict):
        kind = str(raw.get("type") or "").upper()
        if kind == "FREE":
            return 0.0
        amt = _num(raw.get("amount") if raw.get("amount") is not None else raw.get("price"))
        if amt is not None and kind == "FIXED":
            # Kijiji's GraphQL AmountPrice.amount is always in cents (4000 -> $40.00).
            return round(amt / 100.0, 2)
        if amt is not None:
            # Kijiji GraphQL/Apollo prices are often in cents when >= 1000 and integer or tagged.
            if str(raw.get("type") or "").upper() == "SPECIFIED_AMOUNT" and amt >= 100 and float(amt).is_integer() and raw.get("inCents", True):
                return round(amt / 100.0, 2)
            if raw.get("unit") == "CENTS" or raw.get("currencyUnit") == "CENTS":
                return round(amt / 100.0, 2)
            return round(amt, 2)
        return _price_from_text(_str(raw.get("formatted") or raw.get("text") or raw.get("displayPrice")))
    if isinstance(raw, (int, float)):
        return round(float(raw), 2)
    return _price_from_text(_str(raw))


def _kijiji_parse_next_data(html_text: str) -> list[dict[str, Any]]:
    next_data = _extract_next_data_json(html_text)
    if not isinstance(next_data, dict):
        return []
    page_props = _dig(next_data, "props.pageProps") or {}
    out: list[dict[str, Any]] = []
    seen: set[int] = set()

    def _add_raw(raw: dict[str, Any]) -> None:
        raw_id = _str(raw.get("id") or raw.get("listingId") or raw.get("adId"))
        title = _str(raw.get("title") or raw.get("name"))
        url = _str(raw.get("url") or raw.get("seoUrl") or raw.get("vipUrl"))
        if url.startswith("/"):
            url = f"https://www.kijiji.ca{url}"
        if not title or (not raw_id and not url):
            return
        item_id = _item_id({"id": raw_id}, url)
        if item_id is None or item_id in seen:
            return
        if not url:
            url = f"https://www.kijiji.ca/v-buy-sell-other/{_slug(title)}/{item_id}"
        photos = raw.get("imageUrls") or raw.get("images") or raw.get("photos") or []
        photo_url = _str(raw.get("imageUrl") or raw.get("thumbnailUrl"))
        if not photo_url and isinstance(photos, list) and photos:
            first = photos[0]
            photo_url = _str(first.get("url") or first.get("src") if isinstance(first, dict) else first)
        price = _kijiji_price(raw.get("price") if raw.get("price") is not None else raw.get("priceAmount"))
        item = _normalized_item(
            site="kijiji",
            domain="www.kijiji.ca",
            item_id=item_id,
            url=url,
            title=title,
            description=_str(raw.get("description")),
            price=price,
            currency="CAD",
            photo_url=photo_url,
            seller=raw.get("seller") if isinstance(raw.get("seller"), dict) else {},
        )
        if item:
            seen.add(item["item_id"])
            out.append(item)

    # Check Apollo cache entries first (StandardListing:1234567)
    apollo = page_props.get("__APOLLO_STATE__") if isinstance(page_props, dict) else None
    if isinstance(apollo, dict):
        # Organic results in the page's own (newest-first) order; paid top ads live in
        # results.topListings and are skipped everywhere.
        root = apollo.get("ROOT_QUERY") if isinstance(apollo.get("ROOT_QUERY"), dict) else {}
        for rkey, rval in root.items():
            if not (str(rkey).startswith("searchResultsPageByUrl") and isinstance(rval, dict)):
                continue
            results = rval.get("results") if isinstance(rval.get("results"), dict) else {}
            for mkey, refs in results.items():
                if not (str(mkey).startswith("mainListings") and isinstance(refs, list)):
                    continue
                for ref in refs:
                    val = apollo.get(ref.get("__ref")) if isinstance(ref, dict) else None
                    if isinstance(val, dict) and val.get("adSource") != "TOP_AD":
                        _add_raw(val)
        if not out:
            for key, val in apollo.items():
                if isinstance(val, dict) and ("Listing:" in key or val.get("__typename") in ("StandardListing", "Listing", "Ad")):
                    if val.get("adSource") == "TOP_AD" or (val.get("flags") or {}).get("topAd") is True:
                        continue
                    _add_raw(val)

    if not out:
        rows = _walk_json_for_listings(
            page_props or next_data,
            priority_keys=("listings", "ads", "items", "searchResults", "results"),
        )
        for row in rows:
            _add_raw(row)
    return out


def _kijiji_parse_jsonld(html_text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for attrs_raw, body in re.findall(r"<script\b([^>]*)>(.*?)</script>", html_text or "", re.I | re.S):
        attrs = _tag_attrs("<script " + attrs_raw + ">")
        if "ld+json" not in str(attrs.get("type") or "").lower():
            continue
        try:
            payload = _json.loads(body)
        except (ValueError, TypeError):
            continue
        stack: list[Any] = [payload]
        visited = 0
        while stack and visited < 500:
            node = stack.pop()
            visited += 1
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            for key in ("@graph", "itemListElement", "item", "items", "mainEntity"):
                if isinstance(node.get(key), (list, dict)):
                    stack.append(node[key])
            title = _str(node.get("name") or node.get("title"))
            url = _str(node.get("url"))
            if url.startswith("/"):
                url = f"https://www.kijiji.ca{url}"
            if not title or not url:
                continue
            offers = node.get("offers") if isinstance(node.get("offers"), dict) else {}
            price_val = offers.get("price") if offers else node.get("price")
            currency = _str(offers.get("priceCurrency") if offers else "") or "CAD"
            image = node.get("image")
            if isinstance(image, list) and image:
                image = image[0]
            if isinstance(image, dict):
                image = image.get("url") or image.get("contentUrl")
            item_id = _item_id(node if node.get("id") or node.get("sku") else {}, url)
            item = _normalized_item(
                site="kijiji",
                domain="www.kijiji.ca",
                item_id=item_id,
                url=url,
                title=title,
                description=_str(node.get("description")),
                price=_price_from_text(str(price_val)) if price_val is not None else None,
                currency=currency.upper(),
                photo_url=_str(image),
            )
            if item and item["item_id"] not in seen:
                seen.add(item["item_id"])
                out.append(item)
    return out


def _kijiji_parse_html_cards(html_text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    blocks = _blocks(html_text, "div", "search-item") or _blocks(html_text, "li", "search-item")
    for attrs, body in blocks:
        outer = _tag_attrs("<div " + attrs + ">")
        href = outer.get("data-vip-url") or _first_href(body)
        if href.startswith("/"):
            href = f"https://www.kijiji.ca{href}"
        item_id = _item_id({"id": outer.get("data-listing-id") or outer.get("data-ad-id")}, href)
        if item_id is None or item_id in seen:
            continue
        title = _text_of_class(body, "title") or _strip_tags(body)
        price_text = _text_of_class(body, "price") or _text_of_class(body, contains="price")
        item = _normalized_item(
            site="kijiji",
            domain="www.kijiji.ca",
            item_id=item_id,
            url=href or f"https://www.kijiji.ca/v-buy-sell-other/{_slug(title)}/{item_id}",
            title=title,
            description=_text_of_class(body, "description"),
            price=_price_from_text(price_text),
            currency="CAD",
            photo_url=_image_url(body),
        )
        if item:
            seen.add(item["item_id"])
            out.append(item)
    return out


# impit TLS/HTTP2 profile for Kijiji only (the shared default is stale).
_KIJIJI_BROWSER_PROFILE = os.environ.get("KIJIJI_BROWSER_PROFILE", "chrome157").strip() or "chrome157"
# The site's own Apollo endpoint (same-origin, no login). Asking only for the fields an alert
# needs turns a ~70 KB gzip HTML page into ~2.5 KB; ``mainListings`` is organic-only (no top ads).
_KIJIJI_API_URL = "https://www.kijiji.ca/anvil/api"
_KIJIJI_PAGE_MAX = 40
# Keep description by default so detector junk/exclude rules catch defects not in the title.
KIJIJI_INCLUDE_DESCRIPTION = os.environ.get("KIJIJI_INCLUDE_DESCRIPTION", "1").strip().lower() not in ("0", "false", "no")
_KIJIJI_QUERY_WITH_DESC = (
    "query S($i:SearchResultsByUrlInput!,$p:PaginationInputV2!){searchResultsPageByUrl(input:$i)"
    "{r:results{m:mainListings(pagination:$p){i:id t:title d:description g:imageUrls p:price{k:type ...on AmountPrice{a:amount}}}}}}"
)
_KIJIJI_QUERY_NO_DESC = (
    "query S($i:SearchResultsByUrlInput!,$p:PaginationInputV2!){searchResultsPageByUrl(input:$i)"
    "{r:results{m:mainListings(pagination:$p){i:id t:title g:imageUrls p:price{k:type ...on AmountPrice{a:amount}}}}}}"
)
_KIJIJI_QUERY = _KIJIJI_QUERY_WITH_DESC if KIJIJI_INCLUDE_DESCRIPTION else _KIJIJI_QUERY_NO_DESC


def _kijiji_slug(text: str) -> str:
    """Keyword path segment: accents folded the way the site folds them, never a different word."""
    import unicodedata

    raw = str(text or "").strip().lower()
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", raw) if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    if slug:
        return slug
    return quote_plus(re.sub(r"\s+", "-", raw)) if raw else ""


def _kijiji_graphql_items(payload: Any) -> list[dict[str, Any]] | None:
    """Normalized organic listings from a GraphQL payload (full or aliased); None if not a result page."""
    if not isinstance(payload, dict) or payload.get("errors"):
        return None
    page = (payload.get("data") or {}).get("searchResultsPageByUrl") if isinstance(payload.get("data"), dict) else None
    results = (page.get("results") or page.get("r")) if isinstance(page, dict) else None
    rows = (results.get("mainListings") if isinstance(results.get("mainListings"), list) else results.get("m")) if isinstance(results, dict) else None
    if not isinstance(rows, list):
        return None
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw in rows:
        if not isinstance(raw, dict) or raw.get("adSource") == "TOP_AD":  # mainListings is organic-only
            continue
        raw_id = raw.get("id") if raw.get("id") is not None else raw.get("i")
        url = _str(raw.get("url") or raw.get("u"))
        item_id = _item_id({"id": raw_id}, url)
        title = _str(raw.get("title") or raw.get("t"))
        if item_id is None or item_id in seen or not title:
            continue
        images = raw.get("imageUrls") if raw.get("imageUrls") is not None else raw.get("g")
        photo = _str(images[0]) if isinstance(images, list) and images else ""
        raw_price = raw.get("price") if raw.get("price") is not None else raw.get("p")
        if isinstance(raw_price, dict) and "type" not in raw_price and "amount" not in raw_price:
            raw_price = {"type": raw_price.get("k"), "amount": raw_price.get("a")}
        item = _normalized_item(
            site="kijiji",
            domain="www.kijiji.ca",
            item_id=item_id,
            url=url or f"https://www.kijiji.ca/v-view-details.html?adId={item_id}",
            title=title,
            description=_str(raw.get("description") or raw.get("d")),
            price=_kijiji_price(raw_price),
            currency="CAD",
            photo_url=photo,
        )
        if item:
            seen.add(item["item_id"])
            out.append(item)
    return out


def fetch_kijiji_items(
    query: str,
    *,
    location: str = "canada",
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    proxy_url: str = "",
    http_client: Any = None,
    _state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch Kijiji Canada results, newest first, organic only.

    Primary: one small GraphQL POST to the site's own Apollo API (fields chosen by us).
    Fallback: the HTML results page (__NEXT_DATA__/JSON-LD/HTML cards), also sorted newest first.
    """
    state = _state if _state is not None else _new_state()
    limit = max(1, min(96, int(per_page or 24)))
    slug = _kijiji_slug(query)
    if not slug:
        return []
    loc_key = _str(location).lower()
    if loc_key and loc_key not in _KIJIJI_LOC_SLUGS:
        # Never widen an unknown place to all of Canada: that is a broader search than the
        # user asked for. Fail the poll loudly instead.
        state["ok"] = False
        state["status_code"] = 0
        state["error"] = "kijiji_location_unresolved"
        if _state is None:
            mark_site_result("kijiji", False, state["error"], 0)
        return []
    loc_slug, loc_code = _KIJIJI_LOC_SLUGS.get(loc_key, ("canada", "l0"))
    price_param = ""
    if min_price is not None or max_price is not None:
        low = _fmt_price(min_price) if min_price is not None else ""
        high = _fmt_price(max_price) if max_price is not None else ""
        price_param = f"{low}__{high}"
    base = f"https://www.kijiji.ca/b-{loc_slug}/{slug}/k0{loc_code}"

    def _finish_ok(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        state["status_code"] = 200
        state["ok"] = True
        state["error"] = ""
        if _state is None:
            mark_site_result("kijiji", True, "", 200)
        return _filter_items_price(items, min_price=min_price, max_price=max_price)[:limit]

    def _finish_fail(error: str, code: int) -> list[dict[str, Any]]:
        state["status_code"] = int(code or 0)
        state["ok"] = False
        state["error"] = error
        if _state is None:
            mark_site_result("kijiji", False, error, int(code or 0))
        return []

    # 1. GraphQL: exact URL (keywords, location, price bounds, sort) in, only the needed fields out.
    gql_params = {"sort": "dateDesc"}
    if price_param:
        gql_params["price"] = price_param
    search_url = f"{base}?{urlencode(gql_params)}"
    page = {"limit": min(limit, _KIJIJI_PAGE_MAX), "offset": 0}
    gql_state = _new_state()
    try:
        response = _http_request(
            "POST",
            _KIJIJI_API_URL,
            headers={
                "content-type": "application/json",
                "origin": "https://www.kijiji.ca",
                "apollo-require-preflight": "true",
            },
            json_body={
                "operationName": "S",
                "query": _KIJIJI_QUERY,
                "variables": {"i": {"url": search_url, "pagination": page}, "p": page},
            },
            proxy_url=proxy_url,
            http_client=http_client,
            state=gql_state,
            browser=_KIJIJI_BROWSER_PROFILE,
        )
        gql_code = _status_code(response)
        gql_items = _kijiji_graphql_items(_response_json(response)) if gql_code == 200 else None
    except Exception:
        gql_code, gql_items = int(gql_state.get("status_code") or 0), None
    if gql_items is not None:
        return _finish_ok(gql_items)
    if gql_code == 429:
        # Rate limited: the HTML page would only be a bigger request to the same limiter.
        return _finish_fail("http_429", 429)

    # 2. Fallback: the HTML results page (heavier), same exact URL, newest first.
    html_params = {"dc": "true", "sort": "dateDesc"}
    if price_param:
        html_params["price"] = price_param
    url = f"{base}?{urlencode(html_params)}"
    headers = {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": "en-CA,en;q=0.9,fr-CA;q=0.6",
        "user-agent": DEFAULT_USER_AGENT,
    }
    try:
        response = _http_request(
            "GET",
            url,
            headers=headers,
            proxy_url=proxy_url,
            http_client=http_client,
            state=state,
            browser=_KIJIJI_BROWSER_PROFILE,
        )
    except Exception:
        if _state is None:
            mark_site_result("kijiji", False, state.get("error") or "request_failed", state["status_code"])
        return []
    if _status_code(response) >= 400:
        if _state is None:
            mark_site_result("kijiji", False, state.get("error") or f"http_{state['status_code']}", state["status_code"])
        return []

    html_text = _response_text(response)
    items = _kijiji_parse_next_data(html_text)
    if not items:
        items = _kijiji_parse_jsonld(html_text)
    if not items:
        items = _kijiji_parse_html_cards(html_text)
    if not items and "searchResultsPageByUrl" not in html_text:
        # Not a results page (block/interstitial/redirect body): never report it as a healthy empty poll.
        return _finish_fail("kijiji_no_results_page", _status_code(response) or 200)

    return _finish_ok(items)












# Offers refreshed/bumped long after creation are old listings, not new ones. The API's
# created_at:desc sort actually orders by last_refresh_time, so a listing whose refresh
# is much later than its creation is a bump and is dropped.














# ---------------------------------------------------------- Marktplaats (Netherlands)
# Marktplaats' own search API: the JSON its web client calls (same origin, no login, no cookies).
# Behaviour checked against the live API:
#  * ``SORT_INDEX`` + ``DECREASING`` is newest first, and item ids ("m2476202091") grow with time.
#  * One request returns at most 30 rows, whatever ``limit`` asks for.
#  * Paid "dagtopper" ads are pinned to the front of the results. They can fill most of the first page
#    (26 of 30 on a busy local search), are listed once, and continue on later pages.
#  * ``offset`` is page-aligned (0, 3 and 29 all give the first page) and organic rows continue
#    without a gap from one page to the next, so reading pages in order loses nothing.
#  * ``priceCents`` is 0 for bid-only ads (FAST_BID, SEE_DESCRIPTION, ...): that means "no price".
#  * ``attributeRanges[]=PriceCents:<min>:<max>`` filters by price (``null`` leaves a side open);
#    ``priceFrom``/``priceTo`` are ignored.
#  * An unknown postcode is ignored and silently widens the search to the whole country.
_MARKTPLAATS_BASE = "https://www.marktplaats.nl"
_MARKTPLAATS_SEARCH_URL = f"{_MARKTPLAATS_BASE}/lrp/api/search"
_MARKTPLAATS_PAGE_MAX = 30
# Keep reading pages until this many usable listings are in hand (never more than this many requests):
# a page can be mostly paid ads, and the newest organic listings must not be cut off by them.
_MARKTPLAATS_WANT_ITEMS = 20
_MARKTPLAATS_MAX_PAGES = 3
_MARKTPLAATS_DEFAULT_KM = 25
_MARKTPLAATS_MAX_KM = 500
_MARKTPLAATS_BROWSER_PROFILE = os.environ.get("MARKTPLAATS_BROWSER_PROFILE", "chrome157").strip() or "chrome157"
# Buyers post "Gezocht: ..." ads in the same feed as sellers. They are not for sale, so they are
# dropped unless MARKTPLAATS_KEEP_WANTED_ADS=1.
MARKTPLAATS_KEEP_WANTED_ADS = os.environ.get("MARKTPLAATS_KEEP_WANTED_ADS", "0").strip().lower() in ("1", "true", "yes", "on")
_MARKTPLAATS_WANTED_RE = re.compile(r"^\W*(?:gezocht|gevraagd|ik\s+zoek|wij\s+zoeken|te\s+koop\s+gevraagd|wanted)\b", re.I)
_MARKTPLAATS_NO_PRICE_TYPES = frozenset({"SEE_DESCRIPTION", "ON_REQUEST", "EXCHANGE", "TO_BE_AGREED_UPON", "NOTK"})
_MARKTPLAATS_POSTCODE_RE = re.compile(r"^([1-9]\d{3})\s?([a-z]{2})?$", re.I)
_MARKTPLAATS_NATIONAL = frozenset({"nl", "nederland", "netherlands", "the netherlands", "holland"})
# City -> a central postcode (each one checked against the live API: it resolves and sorts by distance).
_MARKTPLAATS_CITY_POSTCODES: dict[str, str] = {
    "amsterdam": "1012", "rotterdam": "3011", "den haag": "2511", "the hague": "2511", "s gravenhage": "2511",
    "utrecht": "3511", "eindhoven": "5611", "groningen": "9711", "tilburg": "5038", "almere": "1315",
    "breda": "4811", "nijmegen": "6511", "apeldoorn": "7311", "haarlem": "2011", "arnhem": "6811",
    "enschede": "7511", "amersfoort": "3811", "zaanstad": "1501", "den bosch": "5211",
    "s hertogenbosch": "5211", "zwolle": "8011", "leiden": "2311", "maastricht": "6211",
    "dordrecht": "3311", "zoetermeer": "2711", "delft": "2611", "alkmaar": "1811", "leeuwarden": "8911",
    "deventer": "7411", "venlo": "5911", "heerlen": "6411", "emmen": "7811", "gouda": "2801",
    "hilversum": "1211", "haarlemmermeer": "2131", "hoofddorp": "2131",
}


def _marktplaats_place(location: Any) -> tuple[str, int] | None:
    """``(postcode, km)`` for a watchlist location, ``("", 0)`` for the whole country, None if unknown.

    Accepts a Dutch postcode (``1012AB`` or ``1012``) or a known city, each optionally followed by a
    radius (``Utrecht, 10`` / ``3511 AB, 15 km``). Anything else is None so the caller fails the poll
    instead of searching the whole country.
    """
    raw = _str(location).lower()
    if not raw:
        return "", 0
    place, _, rest = raw.partition(",")
    km = _MARKTPLAATS_DEFAULT_KM
    radius = re.fullmatch(r"(\d{1,4})\s*(?:km)?", rest.strip())
    if radius:
        km = max(1, min(_MARKTPLAATS_MAX_KM, int(radius.group(1))))
    place = re.sub(r"\s+", " ", place.strip())
    if place in _MARKTPLAATS_NATIONAL:
        return "", 0
    match = _MARKTPLAATS_POSTCODE_RE.match(place)
    if match:
        return match.group(1) + (match.group(2) or "").upper(), km
    postcode = _MARKTPLAATS_CITY_POSTCODES.get(re.sub(r"[^a-z0-9]+", " ", place).strip())
    return (postcode, km) if postcode else None


def _marktplaats_id(row: dict[str, Any]) -> int | None:
    """The numeric part of an ad id (``"m2476202091"`` -> 2476202091); ids grow with creation time."""
    raw = _str(row.get("itemId"))
    match = re.fullmatch(r"m?(\d+)", raw, re.I)
    return int(match.group(1)) if match else _item_id({"id": raw}, "")


def _marktplaats_has_distance(row: Any) -> bool:
    """True when the API measured this row's distance to the postcode (0 m counts; -1000 means none)."""
    location = row.get("location") if isinstance(row, dict) else None
    meters = _num(location.get("distanceMeters")) if isinstance(location, dict) else None
    return meters is not None and meters >= 0


def _marktplaats_price(info: Any) -> float | None:
    """Euros, 0.0 for a free ad, None when the ad has no price (bid only, see description, ...)."""
    if not isinstance(info, dict):
        return None
    kind = _str(info.get("priceType")).upper()
    if kind == "FREE":
        return 0.0
    cents = _num(info.get("priceCents"))
    if cents is None or cents <= 0 or kind in _MARKTPLAATS_NO_PRICE_TYPES:
        return None
    return round(cents / 100.0, 2)


def _marktplaats_condition(row: dict[str, Any]) -> str:
    """The seller's condition label ("Nieuw", "Zo goed als nieuw", "Gebruikt", "Niet werkend", ...)."""
    for group in ("attributes", "extendedAttributes"):
        for attr in row.get(group) or []:
            if isinstance(attr, dict) and attr.get("key") == "condition" and _str(attr.get("value")):
                return _str(attr.get("value"))
    return ""


def _marktplaats_url(row: dict[str, Any]) -> str:
    """The listing page, only ever on a marktplaats.nl host (the path comes from the API)."""
    vip = _str(row.get("vipUrl"))
    if vip:
        url = urljoin(_MARKTPLAATS_BASE, vip)
        parts = urlsplit(url)
        if parts.scheme == "https" and (parts.hostname or "").endswith("marktplaats.nl"):
            return url
    return f"https://link.marktplaats.nl/{_str(row.get('itemId'))}"


def _marktplaats_photo(row: dict[str, Any]) -> str:
    pictures = row.get("pictures")
    first = pictures[0] if isinstance(pictures, list) and pictures and isinstance(pictures[0], dict) else {}
    photo = _str(first.get("mediumUrl") or first.get("largeUrl"))
    if not photo:
        images = row.get("imageUrls")
        photo = _str(images[0]) if isinstance(images, list) and images else ""
    if photo.startswith("//"):
        photo = f"https:{photo}"
    return photo if photo.startswith("https://") else ""


def _marktplaats_item(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    title = _str(row.get("title"))
    item_id = _marktplaats_id(row)
    if item_id is None or not title:
        return None
    seller = row.get("sellerInformation") if isinstance(row.get("sellerInformation"), dict) else {}
    # ``categorySpecificDescription`` is the longer of the two excerpts; neither is the full text.
    description = max(_str(row.get("categorySpecificDescription")), _str(row.get("description")), key=len)
    return _normalized_item(
        site="marktplaats",
        domain="www.marktplaats.nl",
        item_id=item_id,
        url=_marktplaats_url(row),
        title=title,
        description=description,
        price=_marktplaats_price(row.get("priceInfo")),
        currency="EUR",
        photo_url=_marktplaats_photo(row),
        seller={"id": seller.get("sellerId"), "name": seller.get("sellerName")},
        # No brand: Marktplaats brand values are per category ("Iphone", "Overige merken"), and a
        # mismatch with the watchlist brand is a hard reject. Title matching handles it, as on Kijiji.
        condition=_marktplaats_condition(row),
    )


def _marktplaats_items(rows: list[Any], *, keep_wanted: bool = False) -> list[dict[str, Any]]:
    """Normalized listings, newest first: organic rows plus the promoted ones that belong among them.

    A promoted ("dagtopper") ad is pinned to the top whatever its age, so most are old ads bought a
    new spot. One whose id is newer than the oldest organic row on the page really is new, though
    (ids grow with time), and is kept; it is listed only once, so dropping them all would lose it.
    """
    def is_organic(row: dict[str, Any]) -> bool:
        return _str(row.get("priorityProduct")).upper() in ("", "NONE")

    dict_rows = [row for row in rows if isinstance(row, dict)]
    organic_ids = [i for i in (_marktplaats_id(r) for r in dict_rows if is_organic(r)) if i is not None]
    floor = min(organic_ids) if organic_ids else None
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in dict_rows:
        if row.get("reserved") is True:  # someone already agreed to buy it
            continue
        if not keep_wanted and _MARKTPLAATS_WANTED_RE.match(_str(row.get("title"))):
            continue
        item = _marktplaats_item(row)
        if item is None or item["item_id"] in seen:
            continue
        if not is_organic(row) and floor is not None and item["item_id"] < floor:
            continue
        seen.add(item["item_id"])
        out.append(item)
    out.sort(key=lambda it: it["item_id"], reverse=True)
    return out


def fetch_marktplaats_items(
    query: str,
    *,
    location: str = "",
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    proxy_url: str = "",
    http_client: Any = None,
    _state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch Marktplaats (Netherlands) results, newest first, from the site's own search API.

    ``location`` is a Dutch postcode or a known city, with an optional radius in km
    (``"1012AB"``, ``"Utrecht, 10"``); empty means the whole country. A place we cannot resolve fails
    the poll rather than quietly searching everywhere.
    """
    state = _state if _state is not None else _new_state()
    limit = max(1, min(96, int(per_page or 24)))
    q = _str(query)
    if not q:
        return []

    def _finish_ok(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        state.update({"status_code": 200, "ok": True, "error": ""})
        if _state is None:
            mark_site_result("marktplaats", True, "", 200)
        return _filter_items_price(items, min_price=min_price, max_price=max_price)[:limit]

    def _finish_fail(error: str, code: int) -> list[dict[str, Any]]:
        state.update({"status_code": int(code or 0), "ok": False, "error": error})
        if _state is None:
            mark_site_result("marktplaats", False, error, int(code or 0))
        return []

    place = _marktplaats_place(location)
    if place is None:
        return _finish_fail("marktplaats_location_unresolved", 0)
    postcode, km = place

    # Always ask for a full page: promoted, wanted and reserved rows are dropped afterwards.
    base_params: list[tuple[str, str]] = [
        ("query", q),
        ("limit", str(_MARKTPLAATS_PAGE_MAX)),
        ("sortBy", "SORT_INDEX"),
        ("sortOrder", "DECREASING"),
        ("searchInTitleAndDescription", "true"),
        ("viewOptions", "list-view"),
    ]
    if postcode:
        base_params += [("postcode", postcode), ("distanceMeters", str(km * 1000))]
    if min_price is not None or max_price is not None:
        low = str(max(0, int(round(float(min_price) * 100)))) if min_price is not None else "null"
        high = str(max(0, int(round(float(max_price) * 100)))) if max_price is not None else "null"
        base_params.append(("attributeRanges[]", f"PriceCents:{low}:{high}"))

    def get_page(page: int, page_state: dict[str, Any]) -> tuple[list[Any] | None, str, int]:
        """``(rows, error, status)`` for one page: rows is None when the poll did not get a result page."""
        url = f"{_MARKTPLAATS_SEARCH_URL}?{urlencode(base_params + [('offset', str(page * _MARKTPLAATS_PAGE_MAX))])}"
        try:
            response = _http_request(
                "GET",
                url,
                headers={
                    "accept": "application/json",
                    "accept-language": "nl-NL,nl;q=0.9,en;q=0.5",
                    "referer": f"{_MARKTPLAATS_BASE}/",
                },
                proxy_url=proxy_url,
                http_client=http_client,
                state=page_state,
                browser=_MARKTPLAATS_BROWSER_PROFILE,
            )
        except Exception:
            return None, page_state.get("error") or "request_failed", int(page_state.get("status_code") or 0)
        code = _status_code(response)
        if code in (403, 429):
            # Definitive: another request at a site that just refused us only makes it worse.
            return None, "marktplaats_rate_limited" if code == 429 else "marktplaats_blocked", code
        if code != 200:
            return None, page_state.get("error") or f"http_{code}", code
        payload = _response_json(response)
        rows = payload.get("listings") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            # A 200 that is not a search result (interstitial, changed API): never a healthy empty poll.
            return None, "marktplaats_unrecognized_response", code
        return rows, "", code

    rows, error, code = get_page(0, state)
    if rows is None:
        return _finish_fail(error, code)
    if postcode and rows and not any(_marktplaats_has_distance(r) for r in rows):
        # The API ignores a postcode it does not know and returns the whole country, unsorted by distance.
        return _finish_fail("marktplaats_location_unresolved", code)

    all_rows = list(rows)
    items = _marktplaats_items(all_rows, keep_wanted=MARKTPLAATS_KEEP_WANTED_ADS)
    page = 1
    while (
        page < _MARKTPLAATS_MAX_PAGES
        and len(items) < min(limit, _MARKTPLAATS_WANT_ITEMS)
        and len(rows) >= _MARKTPLAATS_PAGE_MAX  # a short page is the last one
    ):
        rows, _error, _code = get_page(page, _new_state())
        if rows is None:  # the first page already answered: keep what it gave rather than fail the poll
            break
        all_rows.extend(rows)
        items = _marktplaats_items(all_rows, keep_wanted=MARKTPLAATS_KEEP_WANTED_ADS)
        page += 1

    return _finish_ok(items)


# ---------------------------------------------------------- dispatcher
_ADAPTERS: dict[str, Callable[..., list[dict[str, Any]]]] = {
    "facebook": fetch_facebook_items,
    "wallapop": fetch_wallapop_items,
    "craigslist": fetch_craigslist_items,
    "offerup": fetch_offerup_items,
    "mercari": fetch_mercari_items,
    "kijiji": fetch_kijiji_items,
    "marktplaats": fetch_marktplaats_items,
}

_SITE_DOMAINS = {
    "facebook": "www.facebook.com",
    "craigslist": "www.craigslist.org",
    "wallapop": "es.wallapop.com",
    "offerup": "offerup.com",
    "mercari": "www.mercari.com",
    "kijiji": "www.kijiji.ca",
    "marktplaats": "www.marktplaats.nl",
}




def _call_adapter(fn: Callable[..., list[dict[str, Any]]], *args: Any,
                  state: dict[str, Any], **kwargs: Any) -> list[dict[str, Any]]:
    """Pass the private health state only when the adapter supports it."""
    try:
        signature = inspect.signature(fn)
        supports_state = any(
            p.kind is inspect.Parameter.VAR_KEYWORD or p.name == "_state"
            for p in signature.parameters.values()
        )
    except (TypeError, ValueError):
        supports_state = True
    if supports_state:
        return fn(*args, _state=state, **kwargs)
    return fn(*args, **kwargs)


def _proxy_telemetry(proxy_url: str, *, ok: bool, status_code: int) -> None:
    if not proxy_url:
        return
    try:
        from vinted_platform import proxy_pool as _proxy_pool
    except Exception:
        return
    if not ok:
        try:
            _proxy_pool.mark_proxy_error(proxy_url, status_code)
        except Exception:
            pass
        return
    success_fn = (
        getattr(_proxy_pool, "record_proxy_success", None)
        or getattr(_proxy_pool, "record_success", None)
        or getattr(_proxy_pool, "mark_proxy_success", None)
    )
    if callable(success_fn):
        try:
            success_fn(proxy_url)
            return
        except TypeError:
            try:
                success_fn()
                return
            except Exception:
                return
        except Exception:
            return




def _share_concurrent_searches(fetch):
    """Coalesce identical public searches only while a fetch is in progress."""
    signature = inspect.signature(fetch)
    pending: dict[tuple, Future] = {}
    lock = threading.Lock()

    @wraps(fetch)
    def shared(*args, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        params = bound.arguments
        # Vinted records poll outcomes in thread-local storage.
        if (_health_key(params["site"]) == "vinted" or params["cookies"] is not None
                or params["http_client"] is not None or params["browser_runner"] is not None):
            return fetch(*args, **kwargs)
        key = tuple(params.values())
        with lock:
            future = pending.get(key)
            leader = future is None
            if leader:
                future = pending[key] = Future()
        if not leader:
            return deepcopy(future.result())
        try:
            items = fetch(*args, **kwargs)
            future.set_result(deepcopy(items))
            return items
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with lock:
                del pending[key]

    return shared


@_share_concurrent_searches
def fetch_site_items(
    site: str,
    query: str,
    *,
    domain: str = "www.vinted.com",
    location: str = "",
    category: str = "",
    owner_only: bool | None = None,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    cookies: dict[str, str] | None = None,
    proxy_url: str = "",
    http_client: Any = None,
    browser_runner: Callable[..., Any] | None = None,
    use_browser: bool | None = None,
) -> list[dict[str, Any]]:
    """Fetch one marketplace, respecting its circuit breaker and recording health."""
    key = _health_key(site)
    meta = SITE_REGISTRY.get(key)
    if not meta or not meta.get("available", False):
        return []
    if is_site_circuit_open(key):
        return []

    effective_per_page = max(1, min(96, int(per_page or 24)))
    state = _new_state()
    effective_proxy = str(proxy_url or "").strip()
    effective_domain = domain if key == "vinted" else _SITE_DOMAINS.get(key, domain)
    if not effective_proxy and http_client is None and browser_runner is None:
        try:
            from vinted_platform import proxy_pool as _proxy_pool
            effective_proxy = str(_proxy_pool.next_proxy(effective_domain) or "").strip()
        except Exception:
            effective_proxy = ""

    items: list[dict[str, Any]] = []
    if key != "vinted" and key not in _ADAPTERS:
        return []

    def poll(via_proxy: str, poll_state: dict[str, Any]) -> list[dict[str, Any]]:
        """One request to the marketplace through ``via_proxy``; the outcome lands in ``poll_state``."""
        found: list[dict[str, Any]] = []
        try:
            # Avoid double-counting Vinted requests (monitor.fetch_catalog_items records its own).
            if via_proxy and key != "vinted":
                try:
                    from vinted_platform import proxy_pool as _proxy_pool

                    _proxy_pool.record_request(via_proxy)
                except Exception:
                    pass
            if key == "vinted":
                from vinted_platform import monitor as _monitor

                try:
                    _monitor._POLL_STATE.last = None  # so a cache hit never inherits an older poll's outcome
                except Exception:
                    pass
                found = _monitor.fetch_catalog_items(
                    domain,
                    query,
                    max_price=max_price,
                    min_price=min_price,
                    per_page=effective_per_page,
                    cookies=cookies,
                    proxy_url=via_proxy,
                    http_client=http_client,
                )
                # fetch_catalog_items returns [] for both "no listings" and a failed poll;
                # read its outcome so a blocked Vinted poll does not look healthy.
                try:
                    v_status = _monitor.last_poll_status()
                    if not v_status.get("ok", True):
                        poll_state["ok"] = False
                        poll_state["status_code"] = int(v_status.get("status_code") or 0)
                        poll_state["error"] = str(v_status.get("error") or "vinted_poll_failed")[:300]
                except Exception:
                    pass
            elif key in _ADAPTERS:
                kwargs: dict[str, Any] = {
                    "max_price": max_price,
                    "min_price": min_price,
                    "per_page": effective_per_page,
                    "proxy_url": via_proxy,
                    "http_client": http_client,
                }
                if key == "craigslist":
                    kwargs["location"] = location or str(meta.get("default_location") or "phoenix")
                    if category:
                        kwargs["category"] = category
                    if owner_only is not None:
                        kwargs["owner_only"] = owner_only
                elif key == "facebook":
                    kwargs["location"] = location or str(meta.get("default_location") or "phoenix")
                    kwargs["browser_runner"] = browser_runner
                    kwargs["use_browser"] = use_browser
                elif key == "mercari":
                    kwargs["browser_runner"] = browser_runner
                    kwargs["use_browser"] = use_browser
                elif key == "offerup":
                    kwargs["location"] = location or str(meta.get("default_location") or "")
                elif key == "wallapop":
                    # "lat,lon[,km]" reaches the adapter; without it Wallapop geolocates by the proxy's IP.
                    kwargs["location"] = location
                elif key == "kijiji":
                    kwargs["location"] = location or str(meta.get("default_location") or "canada")
                elif key == "marktplaats":
                    # A postcode or city, optionally with a radius ("Utrecht, 10"); empty is the whole country.
                    kwargs["location"] = location
                found = _call_adapter(_ADAPTERS[key], query, state=poll_state, **kwargs)
        except Exception as exc:
            poll_state["ok"] = False
            poll_state["error"] = f"{type(exc).__name__}: {exc}"[:300]
            found = []
        return found

    items = poll(effective_proxy, state)
    ok = bool(state.get("ok", True))
    status_code = int(state.get("status_code") or 200)
    _proxy_telemetry(effective_proxy, ok=ok and status_code < 400, status_code=status_code)
    mark_site_result(key, ok, str(state.get("error") or ""), status_code)
    return list(items) if isinstance(items, list) else []


__all__ = [
    "SITE_REGISTRY",
    "CIRCUIT_COOLDOWN_SEC",
    "CIRCUIT_ERROR_THRESHOLD",
    "fetch_craigslist_items",
    "fetch_facebook_items",
    "fetch_kijiji_items",
    "fetch_marktplaats_items",
    "fetch_mercari_items",
    "fetch_offerup_items",
    "fetch_site_items",
    "fetch_wallapop_items",
    "is_site_circuit_open",
    "list_sites",
    "mark_site_result",
    "reset_site_health",
    "site_health_summary",
]
