# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Catalog fetching and watchlist scanning.

``fetch_catalog_items`` speaks the public Vinted catalog API through impit (browser
TLS/HTTP2 fingerprint) with a lazily bootstrapped anonymous cookie jar per domain.
``scan_watchlist`` glues the scheduler gate, Stage 1 detector, Stage 2 review and
alerting together for a single watchlist (OSS edition).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
from typing import Any, Callable
from urllib.parse import quote_plus, urlsplit

from vinted_platform import config, db, detector, scheduler
from vinted_platform import fx as _fx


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


def _int(value: Any, default: int = 0) -> int:
    n = _num(value)
    return default if n is None else int(n)

try:  # optional dependency; injected http_client works without it
    from impit import Client as _ImpItClient  # type: ignore
except Exception:  # pragma: no cover - impit is part of the runtime image
    _ImpItClient = None  # type: ignore[assignment]

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HTTP_TIMEOUT_SEC = 20
MAX_PER_PAGE = 96

# Browser identity. chrome131 is stale and gets a Cloudflare challenge on the homepage; a
# current profile passes. Override with VINTED_BROWSER_PROFILE; the old profile is only a
# fallback for an impit build that rejects the configured name.
DEFAULT_BROWSER_PROFILE = "chrome157"
FALLBACK_BROWSER_PROFILE = "chrome131"
# Cheapest page that mints the anonymous session: any unknown path answers 404 and sets
# access_token_web, and a HEAD of it has no body (the homepage is ~1.7 MB, ~300 KB gzip).
BOOTSTRAP_PATH = "/atlas-session"
SESSION_COOKIE = "access_token_web"
# Cookies kept from the bootstrap. The catalog API only checks the access token.
SESSION_KEEP = (SESSION_COOKIE, "anonymous-iso-locale")  # the second one picks the response language
JAR_REFRESH_MARGIN_SEC = 600.0
# A 403 JSON right after minting a session is a real block, not a stale token.
JAR_MIN_AGE_FOR_REFRESH_SEC = 30.0

_COOKIE_LOCK = threading.Lock()
_COOKIE_JARS: dict[tuple[str, str], dict[str, str]] = {}
_JAR_EXPIRES: dict[tuple[str, str], float] = {}
_JAR_MINTED: dict[tuple[str, str], float] = {}
_BOOTSTRAP_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_POLL_STATE = threading.local()
_CLIENTS: dict[tuple[str, str], Any] = {}
_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_CACHE: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}


def clear_catalog_cache() -> None:
    """Clear the shared catalog response cache (useful in tests)."""
    with _CATALOG_CACHE_LOCK:
        _CATALOG_CACHE.clear()


def clear_anon_cookies(domain: str | None = None) -> None:
    """Drop stale anonymous cookie jars (and their cached catalog responses).

    ``domain=None`` clears every jar; callers can pass one Vinted host to
    recover from a stale anonymous session without touching account cookies.
    """
    raw = str(domain or "").strip().lower().replace("https://", "").replace("http://", "").split("/", 1)[0]
    with _COOKIE_LOCK:
        if not raw:
            _COOKIE_JARS.clear()
            _JAR_EXPIRES.clear()
            _JAR_MINTED.clear()
            _CLIENTS.clear()
        else:
            host = config.normalize_domain(raw) if "vinted" in raw else raw
            for key in [k for k in _COOKIE_JARS if (k[0] if isinstance(k, tuple) else k) in (raw, host)]:
                _COOKIE_JARS.pop(key, None)
                _JAR_EXPIRES.pop(key, None)
                _JAR_MINTED.pop(key, None)
            for key in [k for k in _CLIENTS if k[0] in (raw, host)]:
                _CLIENTS.pop(key, None)
    clear_catalog_cache()


# ------------------------------------------------------------- http helpers
def _impit_client(domain: str, proxy_url: str = "") -> Any:
    if _ImpItClient is None:
        raise RuntimeError("impit is not installed and no http_client was injected")
    key = (domain, proxy_url or "")
    with _COOKIE_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            kwargs: dict[str, Any] = {"timeout": HTTP_TIMEOUT_SEC}
            if proxy_url:
                kwargs["proxy"] = proxy_url
            wanted = (os.environ.get("VINTED_BROWSER_PROFILE") or "").strip() or DEFAULT_BROWSER_PROFILE
            last_exc: Exception | None = None
            for profile in dict.fromkeys((wanted, FALLBACK_BROWSER_PROFILE)):
                try:
                    client = _ImpItClient(browser=profile, **kwargs)
                    break
                except Exception as exc:  # this impit build does not know the profile
                    last_exc = exc
            if client is None:
                raise RuntimeError(f"no usable impit browser profile: {last_exc}")
            _CLIENTS[key] = client
        return client


def _cookie_header(jar: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in jar.items())


def _collect_set_cookies(response: Any) -> dict[str, str]:
    """Best-effort ``set-cookie`` parsing that works with impit and requests-likes."""
    headers = getattr(response, "headers", None)
    if headers is None:
        return {}
    raw: list[str] = []
    get_list = getattr(headers, "get_list", None)
    if callable(get_list):
        try:
            raw = list(get_list("set-cookie") or [])
        except Exception:
            raw = []
    if not raw:
        try:
            value = headers.get("set-cookie") if hasattr(headers, "get") else None
        except Exception:
            value = None
        if isinstance(value, str) and value:
            raw = [value]
        elif isinstance(value, (list, tuple)):
            raw = [str(v) for v in value]
    out: dict[str, str] = {}
    for item in raw:
        first = str(item).split(";", 1)[0]
        if "=" not in first:
            continue
        name, _, value = first.partition("=")
        name, value = name.strip(), value.strip()
        if not name:
            continue
        lowered = str(item).lower()
        if "max-age=0" in lowered or "max-age=-" in lowered:
            continue
        out[name] = value
    return out


def _browser_headers(domain: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    # No user-agent here: impit sends the one that matches its TLS profile, and a
    # hard-coded Chrome/131 string on a newer profile is an inconsistent identity.
    locale = str(config.VINTED_DOMAINS.get(domain, {}).get("locale") or "en-US")
    base = {
        "accept": "application/json, text/plain, */*",
        "accept-language": f"{locale},en;q=0.9",
        "x-user-iso-locale": locale,
        "locale": locale,
        "referer": f"https://{domain}/",
        "origin": f"https://{domain}",
    }
    if extra:
        base.update({k: v for k, v in extra.items() if v})
    return base


def _http_get(
    client: Any,
    url: str,
    *,
    domain: str,
    headers: dict[str, str] | None = None,
    jar: dict[str, str] | None = None,
) -> Any:
    hdrs = _browser_headers(domain, headers)
    if jar:
        hdrs["cookie"] = _cookie_header(jar)
    try:
        return client.get(url, headers=hdrs, follow_redirects=True)
    except TypeError:
        # Injected minimal clients may not accept follow_redirects.
        return client.get(url, headers=hdrs)


def _status_code(response: Any) -> int:
    code = getattr(response, "status_code", None)
    if code is None:
        code = getattr(response, "status", None)
    try:
        return int(code)
    except (TypeError, ValueError):
        return 0


def _response_json(response: Any) -> dict[str, Any]:
    payload: Any = None
    json_fn = getattr(response, "json", None)
    if callable(json_fn):
        try:
            payload = json_fn()
        except Exception:
            payload = None
    if payload is None:
        text = getattr(response, "text", "")
        if callable(text):
            try:
                text = text()
            except Exception:
                text = ""
        import json as _json

        try:
            payload = _json.loads(text or "{}")
        except (ValueError, TypeError):
            payload = {}
    return payload if isinstance(payload, dict) else {}


def _jwt_expiry(token: str) -> float | None:
    """``exp`` of a JWT cookie (seconds since epoch) or None when it is not a JWT."""
    try:
        payload = str(token).split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload.encode())).get("exp")
        return float(exp) if exp else None
    except Exception:
        return None


def _drop_jar(jar_key: tuple[str, str]) -> None:
    with _COOKIE_LOCK:
        _COOKIE_JARS.pop(jar_key, None)
        _JAR_EXPIRES.pop(jar_key, None)
        _JAR_MINTED.pop(jar_key, None)


def _jar_usable(jar_key: tuple[str, str]) -> dict[str, str]:
    """Cached jar for the key, or {} when missing or within the refresh margin of expiry."""
    with _COOKIE_LOCK:
        shared = dict(_COOKIE_JARS.get(jar_key) or {})
        expires = _JAR_EXPIRES.get(jar_key)
    if shared and expires is not None and time.time() >= expires - JAR_REFRESH_MARGIN_SEC:
        return {}
    return shared


def _mint_session(domain: str, client: Any) -> dict[str, str]:
    """Fetch the lightest page that sets the anonymous session cookie.

    A HEAD of an unknown path answers 404 with the cookies and no body (~1 KB on the
    wire, against a 1.7 MB homepage). A client without ``head`` (or a HEAD that sets no
    token) falls back to one GET of the same small 404 page.
    """
    url = f"https://{domain}{BOOTSTRAP_PATH}"
    fresh: dict[str, str] = {}
    head = getattr(client, "head", None)
    if callable(head):
        try:
            resp = head(url, headers=_browser_headers(domain, {"accept": "*/*"}))
            fresh = {k: v for k, v in _collect_set_cookies(resp).items() if v}
        except Exception:
            fresh = {}
    if not fresh:
        resp = _http_get(client, url, domain=domain, headers={"accept": "*/*"})
        fresh = {k: v for k, v in _collect_set_cookies(resp).items() if v}
    if SESSION_COOKIE in fresh:
        # Keep only what the catalog API needs: the request carries ~700 bytes of cookie
        # instead of ~2.4 KB.
        fresh = {k: fresh[k] for k in SESSION_KEEP if k in fresh}
    return fresh


def _bootstrap_jar(domain: str, client: Any, extra: dict[str, str] | None = None, *, proxy_url: str = "") -> dict[str, str]:
    """Mint/refresh the anonymous cookie jar scoped per ``(domain, proxy_url)``.

    The jar is reused until ``JAR_REFRESH_MARGIN_SEC`` before the access token's JWT
    expiry (24 h), so a bootstrap runs about once a day per (domain, proxy) plus once
    after a 401. Scoping by proxy keeps a block on one IP from wiping the rest of the
    pool. Account cookies passed as ``extra`` are merged for this request only.
    """
    jar_key = (domain, str(proxy_url or "").strip())
    shared = _jar_usable(jar_key)
    if not shared:
        with _COOKIE_LOCK:
            lock = _BOOTSTRAP_LOCKS.setdefault(jar_key, threading.Lock())
        with lock:  # one in-flight bootstrap per key; waiters reuse its result
            shared = _jar_usable(jar_key)
            if not shared:
                try:
                    fresh = _mint_session(domain, client)
                except Exception:
                    # Bootstrap is best-effort: the catalog request may still work.
                    fresh = {}
                if fresh:
                    expires = _jwt_expiry(fresh.get(SESSION_COOKIE, ""))
                    with _COOKIE_LOCK:
                        _COOKIE_JARS[jar_key] = dict(fresh)
                        _JAR_MINTED[jar_key] = time.time()
                        if expires is not None:
                            _JAR_EXPIRES[jar_key] = expires
                        else:
                            _JAR_EXPIRES.pop(jar_key, None)
                    shared = dict(fresh)
    request_jar = dict(shared)
    if extra:
        request_jar.update({k: v for k, v in extra.items() if v})
    return request_jar

# -------------------------------------------------------------- normalization
def _raw_price(raw: dict[str, Any]) -> tuple[float | None, str]:
    price = raw.get("price")
    currency = ""
    if isinstance(price, dict):
        amount = price.get("amount")
        currency = str(price.get("currency_code") or price.get("currency") or "")
    else:
        amount = price if price is not None else raw.get("total_item_price")
        currency = str(raw.get("currency") or "")
    value = _num(amount)
    if not currency:
        currency = config.VINTED_DOMAINS.get(
            config.normalize_domain(raw.get("domain")), {}
        ).get("currency", "USD")
    return value, currency.upper() or "USD"


def _normalize_rating(user: dict[str, Any]) -> float | None:
    raw = user.get("feedback_reputation")
    if raw is None:
        raw = user.get("rating")
    rating = _num(raw)
    if rating is None:
        return None
    # Vinted's feedback_reputation is 0..1; expose a 0..5 star-equivalent.
    if 0.0 <= rating <= 1.0:
        rating = round(rating * 5.0, 2)
    return round(max(0.0, min(5.0, rating)), 2)


def normalize_item(raw: dict[str, Any], domain: str) -> dict[str, Any] | None:
    """Map a raw Vinted catalog item to the platform's uniform listing dict."""
    if not isinstance(raw, dict):
        return None
    item_id = raw.get("id")
    if item_id is None:
        return None
    try:
        item_id_int = int(item_id)
    except (TypeError, ValueError):
        return None

    host = config.normalize_domain(domain or raw.get("domain"))
    url = str(raw.get("url") or "").strip()
    if not url:
        url = f"https://{host}/items/{item_id_int}"
    elif url.startswith("/"):
        url = f"https://{host}{url}"

    price, currency = _raw_price({**raw, "domain": host})

    seller = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    seller_id = seller.get("id")
    photo = raw.get("photo") if isinstance(raw.get("photo"), dict) else {}
    title = str(raw.get("title") or "").strip()
    # svc-catalogue items carry brand/size/condition only as display lines:
    # first_line = brand, second_line = "<size> · <condition>" (or just one of them).
    box = raw.get("item_box") if isinstance(raw.get("item_box"), dict) else {}
    box_brand = str(box.get("first_line") or "").strip()
    box_size, box_condition = "", ""
    parts = [p.strip() for p in str(box.get("second_line") or "").split("·") if p.strip()]
    if len(parts) >= 2:
        box_size, box_condition = parts[0], parts[-1]
    elif len(parts) == 1:
        box_size = parts[0]

    return {
        "item_id": item_id_int,
        "site": "vinted",
        "domain": host,
        "url": url,
        "title": title or f"Item {item_id_int}",
        "description": str(raw.get("description") or "").strip(),
        "price": price,
        "currency": currency,
        "seller_id": None if seller_id is None else str(seller_id),
        "seller_name": str(seller.get("login") or seller.get("name") or "").strip(),
        "seller_rating": _normalize_rating(seller),
        "seller_reviews": _count(seller.get("feedback_count"), seller.get("reviews_count")),
        "photo_url": str(photo.get("url") or raw.get("photo_url") or "").strip(),
        "brand": str(raw.get("brand_title") or raw.get("brand") or box_brand or "").strip(),
        "size": str(raw.get("size_title") or raw.get("size") or box_size or "").strip(),
        "condition": str(
            raw.get("status")
            or raw.get("condition")
            or raw.get("status_title")
            or box_condition
            or ""
        ).strip(),
    }


# ------------------------------------------------------------------ fetching
def _api_host(host: str) -> str:
    """Host of the catalog JSON API: ``api.www.vinted.com``, ``api.vinted.co.uk``, ..."""
    apex = host[4:] if host.startswith("www.") else host
    return f"api.www.{apex}" if apex == "vinted.com" else f"api.{apex}"


def _set_poll_status(ok: bool, status: int, error: str) -> None:
    _POLL_STATE.last = {"ok": bool(ok), "status_code": int(status or 0), "error": str(error or "")}


def last_poll_status() -> dict[str, Any]:
    """Outcome of this thread's last network ``fetch_catalog_items`` call.

    ``fetch_catalog_items`` returns ``[]`` both for "no listings" and for a failed
    poll; callers that must tell them apart (site health, circuit breaker) read this.
    Cache hits do not touch it.
    """
    return dict(getattr(_POLL_STATE, "last", None) or {"ok": True, "status_code": 0, "error": ""})


def fetch_catalog_items(
    domain: str,
    query: str,
    *,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    cookies: dict[str, str] | None = None,
    proxy_url: str = "",
    http_client: Any = None,
    use_cache: bool = True,
) -> list[dict[str, Any]]:
    """Fetch and normalize newest-first catalog items for one query/domain."""
    host = config.normalize_domain(domain)
    per_page_norm = max(1, min(MAX_PER_PAGE, int(per_page or 24)))
    q_norm = str(query or "").strip().lower()
    # OSS distribution: clean, full direct catalog fetch on every poll.
    def _filter_price_local(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        filtered: list[dict[str, Any]] = []
        for item in rows:
            p = item.get("price")
            if p is not None:
                try:
                    pf = float(p)
                    if min_price is not None and pf < float(min_price):
                        continue
                    if max_price is not None and pf > float(max_price):
                        continue
                except (TypeError, ValueError):
                    pass
            filtered.append(dict(item))
            if len(filtered) >= per_page_norm:
                break
        return filtered

    effective_proxy = str(proxy_url or "").strip()
    if not effective_proxy and http_client is None:
        try:  # lazy: proxy_pool is an optional companion module
            from vinted_platform import proxy_pool as _proxy_pool

            try:
                effective_proxy = str(_proxy_pool.next_proxy(host, sticky_key=q_norm) or "").strip()
            except TypeError:
                effective_proxy = str(_proxy_pool.next_proxy(host) or "").strip()
        except Exception:
            effective_proxy = ""
    try:
        from vinted_platform import proxy_pool as _proxy_pool

        _proxy_pool.record_request(effective_proxy)
    except Exception:
        pass

    client = http_client if http_client is not None else _impit_client(host, effective_proxy)
    jar = _bootstrap_jar(host, client, cookies, proxy_url=effective_proxy)

    params = [
        f"search_text={quote_plus(str(query or ''))}",
        "order=newest_first",
        f"per_page={max(1, min(MAX_PER_PAGE, int(per_page or 24)))}",
        "page=1",
    ]
    if max_price is not None:
        try:
            params.append(f"price_to={float(max_price):g}")
        except (TypeError, ValueError):
            pass
    if min_price is not None:
        try:
            params.append(f"price_from={float(min_price):g}")
        except (TypeError, ValueError):
            pass
    url = f"https://{_api_host(host)}/svc-catalogue/items?" + "&".join(params)

    jar_key = (host, effective_proxy)
    _set_poll_status(False, 0, "no_response")
    try:
        response = _http_get(client, url, domain=host, jar=jar)
    except Exception:
        _set_poll_status(False, 0, "request_failed")
        return []

    code = _status_code(response)
    if code in (401, 403) or (code and code >= 400):
        # Stale anon session (401/non-challenge): re-bootstrap ONLY this (domain, proxy) pair once.
        try:
            _drop_jar(jar_key)
            jar = _bootstrap_jar(host, client, cookies, proxy_url=effective_proxy)
            response = _http_get(client, url, domain=host, jar=jar)
        except Exception:
            if code in (403, 429):
                try:
                    from vinted_platform import proxy_pool as _proxy_pool

                    _proxy_pool.mark_proxy_error(effective_proxy, code)
                except Exception:
                    pass
            _set_poll_status(False, code, "session_refresh_failed")
            return []
        code = _status_code(response)
    if code in (403, 429):
        try:
            from vinted_platform import proxy_pool as _proxy_pool

            _proxy_pool.mark_proxy_error(effective_proxy, code)
        except Exception:
            pass
    if code and code >= 400:
        _set_poll_status(False, code, f"http_{code}")
        return []

    payload = _response_json(response)
    raw_items = payload.get("items")
    if not isinstance(raw_items, list):
        _set_poll_status(False, code or 200, "no_items_key")
        return []
    _set_poll_status(True, code or 200, "")

    out: list[dict[str, Any]] = []
    for raw in raw_items:
        normalized = normalize_item(raw, host)
        if normalized is not None:
            out.append(normalized)
    # The price bounds were sent upstream; filter again locally so a server that
    # ignores them can never leak out-of-range listings to this tenant.
    return _filter_price_local(out)


# ------------------------------------------------------------------ scanning
def valid_scan_proxy(value: str) -> bool:
    try:
        u = urlsplit(value)
        return bool(u.scheme in ("http", "https") and u.hostname and u.port
                    and u.path in ("", "/") and not u.query and not u.fragment
                    and not any(ch.isspace() for ch in value) and value.count("@") <= 1)
    except ValueError:
        return False


def _saved_scan_proxy(user_id: str, watchlist_id: str, db_path: Any) -> str:
    """Assign a stable connection to a local snipe without modifying the shared pool."""
    if user_id != "usr_selfhost":
        return ""
    raw = detector.load_user_prefs(user_id, db_path).get("proxy_list") or ""
    entries = [line.strip() for line in raw.splitlines() if valid_scan_proxy(line.strip())]
    if not entries:
        return ""
    index = int.from_bytes(hashlib.sha256(watchlist_id.encode()).digest()[:4], "big")
    return entries[index % len(entries)]


def _account_transport(watchlist: dict[str, Any], db_path: Any) -> tuple[dict[str, str] | None, str]:
    """Pull cookies/proxy from the watchlist's buy account when configured."""
    account_id = watchlist.get("account_id")
    user_id = watchlist.get("user_id")
    if not account_id or not user_id:
        return None, ""
    try:
        account = db.get_account(str(user_id), str(account_id), include_cookies=True, db_path=db_path)
    except Exception:
        return None, ""
    if not account:
        return None, ""
    cookies = account.get("cookies") if isinstance(account.get("cookies"), dict) else None
    proxy = str(account.get("proxy_url") or "")
    return cookies or None, proxy


def _deal_payload(item: dict[str, Any], watchlist: dict[str, Any], stage1: dict[str, Any]) -> dict[str, Any]:
    return {
        **item,
        "user_id": watchlist.get("user_id"),
        "watchlist_id": watchlist.get("id"),
        "site": item.get("site") or "vinted",
        "estimated_total": stage1.get("estimated_total"),
        "stage1_grade": stage1.get("grade"),
        "stage1_score": stage1.get("score"),
        "stage1_flags": stage1.get("flags") or [],
    }


def _emit_deal_qualified(
    user_id: str,
    deal: dict[str, Any],
    watchlist: dict[str, Any],
    stage1: dict[str, Any],
    *,
    db_path: Any = None,
) -> None:
    """OSS edition: paid cloud event bus is excluded."""
    return None


def _notify_deal_found(
    user_id: str,
    deal: dict[str, Any],
    watchlist: dict[str, Any],
    stage1: dict[str, Any],
    *,
    db_path: Any = None,
) -> None:
    """OSS edition: paid cloud push notifications are excluded."""
    return None


# ------------------------------------------------------------------ support log
# One line per site per scan for the Logs page (support_log redacts it). Healthy repeats
# are throttled so a busy snipe does not push its own errors out of the capped log.
_SITE_OK_EVERY_SEC = 300.0
_SCAN_QUIET_EVERY_SEC = 600.0


def _short_tb(exc: BaseException) -> str:
    try:
        from vinted_platform import support_log

        return support_log.short_traceback(exc)
    except Exception:
        return ""


def _slog(*args: Any, **kwargs: Any) -> None:
    try:
        from vinted_platform import support_log

        support_log.record(*args, **kwargs)
    except Exception:
        pass


def _site_health_snapshot(sites_mod: Any, site_key: str) -> dict[str, Any]:
    try:
        return dict(sites_mod.site_health_summary().get(str(site_key).lower()) or {})
    except Exception:
        return {}


def _proxy_label(proxy_url: str) -> str:
    if not proxy_url:
        return ""
    try:
        from vinted_platform import chat_stream

        return chat_stream.redact_proxy(proxy_url)
    except Exception:
        return "proxy"


def _log_site_fetch(
    user_id: str,
    watchlist: dict[str, Any],
    site_key: str,
    batch: Any,
    before: dict[str, Any],
    started_at: float,
    proxy_url: str,
    sites_mod: Any,
    db_path: Any,
    *,
    exc: BaseException | None = None,
) -> None:
    """Record how one marketplace answered this scan. Never raises."""
    try:
        from vinted_platform import support_log

        after = _site_health_snapshot(sites_mod, site_key)
        ms = int((time.monotonic() - started_at) * 1000)
        items = len(batch or []) if exc is None else 0
        new_errors = int(after.get("errors") or 0) > int(before.get("errors") or 0)
        new_ok = int(after.get("successes") or 0) > int(before.get("successes") or 0)
        skipped_breaker = bool(before.get("circuit_open")) and not new_errors and not new_ok
        error = str(after.get("last_error") or "") if new_errors else ""
        code = int(after.get("last_status_code") or 0) if (new_errors or new_ok) else 0
        text = f"{error} {code}".lower()
        blocked = bool(new_errors and (code in (403, 429) or any(w in text for w in ("block", "captcha", "datadome", "denied", "rate_limit", "challenge"))))
        details: dict[str, Any] = {"items": items, "ms": ms}
        if code:
            details["status"] = code
        if proxy_url:
            details["proxy"] = _proxy_label(proxy_url)
        if not new_errors and not new_ok and not skipped_breaker and exc is None:
            details["cached"] = True
        name = str(watchlist.get("name") or watchlist.get("query") or "")
        wid = str(watchlist.get("id") or "")
        key = ("site", user_id, site_key)
        if exc is not None:
            details.update(error_type=type(exc).__name__, error=str(exc)[:300], traceback=support_log.short_traceback(exc))
            support_log.forget(key)
            support_log.record(user_id, "error", "site", f"{site_key} fetch crashed: {type(exc).__name__}", site=site_key, snipe_id=wid, snipe_name=name, details=details, db_path=db_path)
        elif skipped_breaker:
            if support_log.due(("breaker", user_id, site_key), _SITE_OK_EVERY_SEC):
                until = float(after.get("circuit_open_until") or before.get("circuit_open_until") or 0)
                details.update(blocked=True, error=str(before.get("last_error") or ""), retry_in_s=max(0, int(until - time.time())))
                support_log.record(user_id, "warn", "site", f"{site_key} paused after repeated failures, retrying in {max(1, int((until - time.time()) // 60))} min", site=site_key, snipe_id=wid, snipe_name=name, details=details, db_path=db_path)
            support_log.forget(key)
        elif new_errors:
            details.update(error=error, blocked=blocked)
            support_log.forget(key)
            msg = f"{site_key} blocked the scan" if blocked else f"{site_key} failed: {error or 'error'}"
            support_log.record(user_id, "error" if not blocked else "warn", "site", msg, site=site_key, snipe_id=wid, snipe_name=name, details=details, db_path=db_path)
        elif support_log.due(key, _SITE_OK_EVERY_SEC):
            support_log.record(user_id, "info", "site", f"{site_key} ok, {items} listing{'s' if items != 1 else ''}", site=site_key, snipe_id=wid, snipe_name=name, details=details, db_path=db_path)
    except Exception:
        pass


def _log_scan_done(user_id: str, snipe: dict[str, Any], sites: list[str], scanned: int, new_deals: int, qualified: int, db_path: Any) -> None:
    try:
        from vinted_platform import support_log

        wid = str(snipe.get("id") or "")
        if new_deals or support_log.due(("scan", user_id, wid), _SCAN_QUIET_EVERY_SEC):
            support_log.record(
                user_id, "info", "scan",
                f"Scan done: {scanned} listing{'s' if scanned != 1 else ''}, {new_deals} new",
                snipe_id=wid, snipe_name=str(snipe.get("name") or snipe.get("query") or ""),
                details={"items": scanned, "new": new_deals, "qualified": qualified, "sites": list(sites)},
                db_path=db_path,
            )
    except Exception:
        pass


def _queue_auto_photo_check(user_id: str, deal: dict[str, Any], snipe: dict[str, Any], db_path: Any) -> None:
    """Hand a new deal to the automatic photo check queue (opt-in; never blocks the scan)."""
    try:
        from vinted_platform import autocheck

        autocheck.maybe_enqueue(user_id, deal, snipe, db_path=db_path)
    except Exception:
        pass


def scan_watchlist(
    user_id: str,
    watchlist_id: str,
    *,
    db_path: Any = None,
    fetcher: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None,
    llm_caller: Any = None,
    http_client: Any = None,
    force: bool = False,
) -> dict[str, Any]:
    """Poll one watchlist: gate -> fetch -> Stage 1 -> Stage 2 (OSS alert-only)."""
    pass  # excluded in OSS

    user = db.get_user(user_id, db_path=db_path)
    if not user:
        return {"ok": False, "error": "user_not_found", "scanned": 0, "new_deals": 0, "qualified": 0, "deals": []}
    watchlist = db.get_watchlist(user_id, watchlist_id, db_path=db_path)
    if not watchlist:
        return {"ok": False, "error": "watchlist_not_found", "scanned": 0, "new_deals": 0, "qualified": 0, "deals": []}
    if not watchlist.get("enabled", True):
        return {"ok": True, "skipped": "disabled", "reason": "watchlist_disabled", "scanned": 0, "new_deals": 0, "qualified": 0, "deals": []}

    if not force:
        allowed, reason = scheduler.is_within_active_hours(user, watchlist)
        if not allowed:
            db.log_audit(
                user_id,
                "scan_sleeping",
                watchlist_id,
                {"reason": reason},
                db_path=db_path,
            )
            return {"ok": True, "skipped": "sleeping", "reason": reason, "scanned": 0, "new_deals": 0, "qualified": 0, "deals": []}

    watchlist = {**watchlist, "user_id": user_id}
    domain = config.normalize_domain(watchlist.get("domain"))
    cookies, proxy_url = _account_transport(watchlist, db_path)
    if not proxy_url and not cookies and not watchlist.get("account_id"):
        proxy_url = _saved_scan_proxy(user_id, watchlist_id, db_path)

    raw_target_sites = watchlist.get("sites") or [watchlist.get("site") or "vinted"]
    if isinstance(raw_target_sites, str):
        raw_target_sites = [raw_target_sites]
    target_sites = [str(s or "vinted").strip().lower() or "vinted" for s in raw_target_sites] or ["vinted"]

    if fetcher is not None:
        # Injected test fetchers are called exactly once for the whole watchlist.
        fetched: list[tuple[str, list[dict[str, Any]]]] = [
            (target_sites[0], list(fetcher(watchlist) or []))
        ]
    else:
        from vinted_platform import sites as _sites  # lazy: sites dispatches back to us

        location = str(watchlist.get("location") or "")
        fx_rates = _fx.get_rates(db_path)
        fetched = []
        for site_key in target_sites:
            # The site filters by its own currency: a snipe priced in another one sends
            # its cap converted (with headroom); the exact check happens per listing below.
            site_cap = _fx.fetch_cap(
                watchlist.get("max_price"), watchlist.get("currency"),
                _fx.site_currency(site_key, domain if site_key == "vinted" else "", location), fx_rates,
            )
            before = _site_health_snapshot(_sites, site_key)
            started_at = time.monotonic()
            try:
                batch = _sites.fetch_site_items(
                    site_key,
                    str(watchlist.get("query") or ""),
                    domain=domain,
                    location=location,
                    max_price=site_cap,
                    min_price=None,
                    per_page=_int(watchlist.get("per_page"), 24) or 24,
                    cookies=cookies if site_key == "vinted" else None,
                    proxy_url=proxy_url,
                    http_client=http_client,
                )
            except Exception as exc:
                _log_site_fetch(user_id, watchlist, site_key, None, before, started_at, proxy_url, _sites, db_path, exc=exc)
                raise
            _log_site_fetch(user_id, watchlist, site_key, batch, before, started_at, proxy_url, _sites, db_path)
            fetched.append((site_key, list(batch or [])))

    items: list[dict[str, Any]] = []
    for site_key, batch in fetched:
        for raw_item in batch:
            if not isinstance(raw_item, dict):
                continue
            items.append({
                **raw_item,
                "site": raw_item.get("site") or site_key,
                "domain": raw_item.get("domain") or domain,
            })

    scanned = 0
    new_deals = 0
    qualified = 0
    out_deals: list[dict[str, Any]] = []
    autobuy_results: list[dict[str, Any]] = []
    snipe = watchlist
    snipe_rates = _fx.get_rates(db_path) if _fx.norm_code(snipe.get("currency")) else None

    for item in items:
        if item.get("item_id") is None:
            continue
        # Compare like with like: the snipe's max price, min price, target and min
        # profit in this listing's currency. A snipe with no currency is unchanged.
        item = {**item, "currency": _fx.resolve_currency(item)}
        watchlist = _fx.localize_watchlist(snipe, item["currency"], snipe_rates) if snipe_rates else snipe
        scanned += 1
        if item.get("price") is None:
            # Nothing to score or store without a price.
            out_deals.append({"item_id": item.get("item_id"), "skipped": "missing_price"})
            continue
        stage1 = detector.score_listing_stage1(item, watchlist)
        if stage1.get("needs_stage2"):
            qualified += 1

        payload = _deal_payload(item, watchlist, stage1)
        try:
            deal, created = db.upsert_deal(user_id, payload, db_path=db_path)
        except Exception as exc:
            out_deals.append({"item_id": item.get("item_id"), "error": f"{type(exc).__name__}: {exc}"})
            continue

        if not created:
            # Already known: refresh Stage 1 view, never re-bill Stage 2.
            out_deals.append(deal)
            continue

        new_deals += 1
        if stage1.get("needs_stage2"):
            deal = {**deal, **{k: item.get(k) for k in ("brand", "size", "condition")}, "stage1_flags": stage1.get("flags")}
            _emit_deal_qualified(user_id, deal, watchlist, stage1, db_path=db_path)
            _notify_deal_found(user_id, deal, watchlist, stage1, db_path=db_path)
            # OSS distribution: eBay sold comps enrichment is Atlas Cloud only.
            stage2 = detector.evaluate_deal_stage2(
                user_id,
                deal,
                watchlist,
                db_path=db_path,
                llm_caller=llm_caller,
            )
            deal = db.get_deal(user_id, str(deal["id"]), db_path=db_path) or deal
            _queue_auto_photo_check(user_id, deal, snipe, db_path)
            # OSS distribution: alert/grade only (Vinted Autobuy is Atlas Cloud only).
            autobuy_results.append({"executed": False, "reason": "oss_autobuy_disabled", "deal_id": deal.get("id")})
            out_deals.append(deal)

    try:
        db.update_watchlist(user_id, watchlist_id, {"last_polled_at": time.time()}, db_path=db_path)
    except Exception:
        pass

    _log_scan_done(user_id, snipe, target_sites, scanned, new_deals, qualified, db_path)
    db.log_audit(
        user_id,
        "scan_complete",
        watchlist_id,
        {
            "domain": domain,
            "sites": target_sites,
            "query": watchlist.get("query"),
            "scanned": scanned,
            "new_deals": new_deals,
            "qualified": qualified,
            "forced": bool(force),
        },
        db_path=db_path,
    )

    return {
        "ok": True,
        "watchlist_id": watchlist_id,
        "scanned": scanned,
        "new_deals": new_deals,
        "qualified": qualified,
        "deals": out_deals,
        "autobuy": autobuy_results,
    }


def _get_cached_catalog(domain: str, query: str) -> list[dict[str, Any]] | None:
    """OSS edition does not share multi-tenant catalog caches across users."""
    return None


def _deliver_cached_while_sleeping(
    user_id: str, watchlist: dict[str, Any], *, db_path: Any = None
) -> dict[str, Any]:
    """Zero-cost passive catch-up while sleeping: if the exact (domain, query) is
    already warm in the shared catalog cache from awake traffic, score with Stage 1
    ONLY (0 upstream HTTP, 0 AI credits, 0 autobuy, never leaks other niches)."""
    domain = config.normalize_domain(watchlist.get("domain"))
    cached_items = _get_cached_catalog(domain, str(watchlist.get("query") or ""))
    if not cached_items:
        return {"cached_hits": 0, "new_deals": 0}
    new_deals = 0
    snipe_rates = _fx.get_rates(db_path) if _fx.norm_code(watchlist.get("currency")) else None
    for item in cached_items:
        if item.get("item_id") is None or item.get("price") is None:
            continue
        item_cur = _fx.resolve_currency({**item, "site": "vinted", "domain": domain})
        local_wl = _fx.localize_watchlist(watchlist, item_cur, snipe_rates) if snipe_rates else watchlist
        stage1 = detector.score_listing_stage1(item, local_wl)
        if stage1.get("hard_reject") or not stage1.get("meets_min_grade"):
            continue
        payload = {
            **_deal_payload({**item, "site": "vinted", "domain": domain}, watchlist, stage1),
            "stage2_status": "sleeping_cached",
        }
        try:
            _, created = db.upsert_deal(user_id, payload, db_path=db_path)
            if created:
                new_deals += 1
        except Exception:
            continue
    return {"cached_hits": len(cached_items), "new_deals": new_deals}


def scan_due_watchlists(
    *,
    db_path: Any = None,
    fetcher: Callable[[dict[str, Any]], list[dict[str, Any]]] | None = None,
    llm_caller: Any = None,
    http_client: Any = None,
) -> dict[str, Any]:
    """One scheduling tick across every user with a due, enabled watchlist."""
    users = db.list_users(db_path=db_path)
    results: list[dict[str, Any]] = []
    totals = {"scanned": 0, "new_deals": 0, "qualified": 0}
    sleeping = 0
    skipped = 0
    errors = 0
    scanned_watchlists = 0

    for user in users:
        user_id = str(user.get("id") or "")
        if not user_id:
            continue
        try:
            watchlists = db.list_watchlists(user_id, enabled_only=True, db_path=db_path)
        except Exception:
            errors += 1
            continue

        # Elastic RPM budget: divide the tier's request rate across this user's
        # enabled watchlists, then enforce the per-watchlist intervals below.
        plan = scheduler.compute_effective_poll_plan(user, watchlists)
        for watchlist in watchlists:
            watchlist = {**watchlist, "user_id": user_id}
            # Per-watchlist overrides can tighten or widen the user's window, so
            # always resolve the effective window for this watchlist.
            allowed_wl, reason_wl = scheduler.is_within_active_hours(user, watchlist)
            if not allowed_wl:
                sleeping += 1
                passive = _deliver_cached_while_sleeping(user_id, watchlist, db_path=db_path)
                if passive["new_deals"]:
                    totals["new_deals"] += passive["new_deals"]
                results.append({
                    "watchlist_id": watchlist.get("id"),
                    "skipped": "sleeping",
                    "reason": reason_wl,
                    "passive_cached_new": passive["new_deals"],
                })
                continue
            effective_sec = plan.get("per_watchlist_sec", {}).get(watchlist.get("id"))
            if not scheduler.is_watchlist_due(watchlist, effective_interval_sec=effective_sec):
                skipped += 1
                results.append({"watchlist_id": watchlist.get("id"), "skipped": "not_due"})
                continue
            try:
                summary = scan_watchlist(
                    user_id,
                    str(watchlist.get("id")),
                    db_path=db_path,
                    fetcher=fetcher,
                    llm_caller=llm_caller,
                    http_client=http_client,
                )
            except Exception as exc:
                errors += 1
                results.append(
                    {
                        "watchlist_id": watchlist.get("id"),
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
                _slog(
                    user_id, "error", "scan", f"Scan failed: {type(exc).__name__}",
                    snipe_id=str(watchlist.get("id") or ""), snipe_name=str(watchlist.get("name") or watchlist.get("query") or ""),
                    details={"error_type": type(exc).__name__, "error": str(exc)[:300], "traceback": _short_tb(exc)},
                    db_path=db_path,
                )
                try:
                    db.log_audit(
                        user_id,
                        "scan_error",
                        str(watchlist.get("id") or ""),
                        {"error": f"{type(exc).__name__}: {exc}"[:500]},
                        db_path=db_path,
                    )
                except Exception:
                    pass
                continue
            scanned_watchlists += 1
            for key in totals:
                totals[key] += int(summary.get(key) or 0)
            results.append(summary)

    return {
        "ok": True,
        "users": len(users),
        "watchlists_scanned": scanned_watchlists,
        "sleeping": sleeping,
        "skipped": skipped,
        "errors": errors,
        **totals,
        "results": results,
    }


__all__ = [
    "clear_anon_cookies",
    "clear_catalog_cache",
    "fetch_catalog_items",
    "normalize_item",
    "scan_due_watchlists",
    "scan_watchlist",
]
