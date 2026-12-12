# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Webshare Static ISP proxy pool manager with real per-IP RPM telemetry.

The pool is a process-wide singleton.  Webshare credentials are read at call
time (so tests can patch either ``os.environ`` or ``config``), with
``VINTED_PROXY_LIST`` as a comma/newline-separated fallback.  Raw proxy URLs
(including credentials) are never returned by :func:`pool_status`.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json as _json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from vinted_platform import config

WINDOW_SEC = 60.0
DEFAULT_COOLDOWN_SEC = 120.0
WEBSHARE_LIST_URL = "https://proxy.webshare.io/api/v2/proxy/list/"
WEBSHARE_REPLACE_URL = "https://proxy.webshare.io/api/v2/proxy/replace/"
# Network/timeout (0) plus the upstream statuses that identify a bad proxy IP.
EJECTABLE_ERROR_CODES = frozenset({0, 403, 429, 502, 503, 504})


def _redact(text: Any) -> str:
    """Strip URL userinfo from free-form text before it is logged/exposed."""
    raw = str(text or "")
    return re.sub(
        r"([A-Za-z][A-Za-z0-9+.-]*://)([^/\s:@]+):([^@/\s]+)@",
        r"\1\2:***@",
        raw,
    )


def _setting(name: str, default: Any = None) -> Any:
    value = os.environ.get(name)
    if value not in (None, ""):
        return value
    return getattr(config, name, default)


def _mask(url: str) -> str:
    """Never expose a proxy password: keep only scheme + host:port."""
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        host = parsed.hostname or ""
        try:
            port = f":{parsed.port}" if parsed.port else ""
        except ValueError:
            port = ""
    except Exception:
        return "<invalid>"
    return f"{parsed.scheme or 'http'}://{host}{port}" if host else "<invalid>"


def _response_json(resp: Any) -> dict[str, Any]:
    if resp is None:
        return {}
    json_fn = getattr(resp, "json", None)
    payload: Any = None
    if callable(json_fn):
        try:
            payload = json_fn()
        except Exception:
            payload = None
    if payload is None:
        text = getattr(resp, "text", "")
        if text is None:
            read = getattr(resp, "read", None)
            if callable(read):
                try:
                    text = read()
                except Exception:
                    text = ""
        if isinstance(text, (bytes, bytearray)):
            text = bytes(text).decode("utf-8", "replace")
        try:
            payload = _json.loads(str(text or "{}"))
        except (ValueError, TypeError):
            payload = {}
    return payload if isinstance(payload, dict) else {}


def _http_post(client: Any, url: str, headers: dict[str, str], payload: dict[str, Any]) -> Any:
    """Best-effort POST supporting urllib, requests-likes and injected clients."""
    if client is None:
        data = _json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={**headers, "content-type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp
    post = getattr(client, "post", None)
    if callable(post):
        try:
            return post(url, headers=headers, json=payload)
        except TypeError:
            try:
                return post(url, headers=headers, data=_json.dumps(payload))
            except TypeError:
                return post(url)
    request = getattr(client, "request", None)
    if callable(request):
        try:
            return request(
                "POST", url, headers=headers, content=_json.dumps(payload).encode("utf-8")
            )
        except TypeError:
            try:
                return request("POST", url, headers=headers, json=payload)
            except TypeError:
                return request("POST", url)
    raise TypeError("injected http_client has no post()/request() method")


def _http_get(client: Any, url: str, headers: dict[str, str]) -> Any:
    if client is None:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp
    get = getattr(client, "get", None)
    if callable(get):
        try:
            return get(url, headers=headers)
        except TypeError:
            return get(url)
    request = getattr(client, "request", None)
    if callable(request):
        try:
            return request("GET", url, headers=headers)
        except TypeError:
            return request("GET", url)
    raise TypeError("injected http_client has no get()/request() method")


class ProxyPool:
    """Thread-safe round-robin pool with sliding-window RPM telemetry."""

    WINDOW_SEC = WINDOW_SEC
    COOLDOWN_SEC = DEFAULT_COOLDOWN_SEC

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proxies: list[str] = []
        self._source = "direct"
        self._last_refreshed_at = 0.0
        self._requests: dict[str, deque[float]] = {}
        self._cooldowns: dict[str, float] = {}
        # Per-proxy health.  Keys are raw URLs internally; every *public*
        # representation masks them (passwords are never exposed).
        self._failures: dict[str, int] = {}
        self._successes: dict[str, int] = {}
        self._quarantined: dict[str, dict[str, Any]] = {}
        self._rr = 0

    # ---------------------------------------------------------- loading
    def _prune(self, now: float) -> None:
        cutoff = now - self.WINDOW_SEC
        for url in list(self._requests):
            q = self._requests[url]
            while q and q[0] < cutoff:
                q.popleft()
            if not q:
                self._requests.pop(url, None)
        for url, until in list(self._cooldowns.items()):
            if until <= now:
                self._cooldowns.pop(url, None)

    def _webshare_proxies(self, http_client: Any = None) -> list[str]:
        api_key = str(_setting("WEBSHARE_API_KEY", "") or "")
        if not api_key:
            return []
        mode = str(_setting("WEBSHARE_MODE", "direct") or "direct")
        url = (
            f"{WEBSHARE_LIST_URL}?mode={urllib.parse.quote_plus(mode)}"
            "&page=1&page_size=100"
        )
        headers = {"Authorization": f"Token {api_key}", "Accept": "application/json"}
        resp = _http_get(http_client, url, headers)
        code = getattr(resp, "status_code", getattr(resp, "status", 200))
        try:
            code = int(code)
        except (TypeError, ValueError):
            code = 200
        if code >= 400:
            return []
        payload = _response_json(resp)
        rows = payload.get("results")
        if rows is None:
            rows = payload.get("data") or payload.get("proxies") or []
        if isinstance(rows, dict):
            rows = rows.get("results") or rows.get("items") or []
        out: list[str] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            username = str(row.get("username") or "").strip()
            password = str(row.get("password") or "").strip()
            address = str(row.get("proxy_address") or row.get("host") or row.get("ip") or "").strip()
            port = str(row.get("port") or "").strip()
            if not all((username, password, address, port)):
                continue
            out.append(f"http://{username}:{password}@{address}:{port}")
        return out

    def _env_proxies(self) -> list[str]:
        raw = str(_setting("VINTED_PROXY_LIST", "") or "")
        entries = [x.strip() for x in re.split(r"[,;\n\r]+", raw) if x.strip()]
        out: list[str] = []
        seen: set[str] = set()
        for entry in entries:
            url = entry if "://" in entry else f"http://{entry}"
            if url not in seen:
                seen.add(url)
                out.append(url)
        return out

    def refresh(self, force: bool = False, http_client: Any = None) -> list[str]:
        """Reload the pool.  Webshare first, env fallback, then direct."""
        with self._lock:
            ttl = float(_setting("PROXY_REFRESH_SEC", 1800) or 1800)
            if (
                not force
                and self._last_refreshed_at
                and (time.time() - self._last_refreshed_at) < ttl
            ):
                return list(self._proxies)

            urls: list[str] = []
            source = "direct"
            try:
                urls = self._webshare_proxies(http_client)
                if urls:
                    source = "webshare"
            except Exception:
                urls = []
            if not urls:
                try:
                    urls = self._env_proxies()
                    if urls:
                        source = "env"
                except Exception:
                    urls = []
            # De-duplicate while preserving the provider order.  Quarantined
            # IPs stay ejected until explicitly unquarantined/restored.
            seen: set[str] = set()
            quarantined_masks = {
                str(rec.get("masked") or _mask(url))
                for url, rec in self._quarantined.items()
            }
            fresh: list[str] = []
            for url in urls:
                if url in seen:
                    continue
                seen.add(url)
                if url in self._quarantined or _mask(url) in quarantined_masks:
                    continue
                fresh.append(url)
            self._proxies = fresh
            self._source = source
            self._last_refreshed_at = time.time()
            self._rr %= max(1, len(fresh))
            active = set(fresh)
            for url in list(self._requests):
                if url not in active:
                    self._requests.pop(url, None)
            for url in list(self._cooldowns):
                if url not in active:
                    self._cooldowns.pop(url, None)
            for url in list(self._failures):
                if url not in active and url not in self._quarantined:
                    self._failures.pop(url, None)
            for url in list(self._successes):
                if url not in active:
                    self._successes.pop(url, None)
            return list(self._proxies)

    def ensure_loaded(self, http_client: Any = None) -> None:
        with self._lock:
            if not self._last_refreshed_at:
                self.refresh(force=False, http_client=http_client)

    # ---------------------------------------------------------- selection
    def next_proxy(self, domain: str | None = None, *, sticky_key: str = "") -> str:
        """Return one healthy proxy URL (rendezvous-hashed when ``sticky_key`` is set, else RR)."""
        with self._lock:
            self.ensure_loaded()
            now = time.time()
            self._prune(now)
            healthy = [u for u in self._proxies if u not in self._cooldowns]
            if not healthy:
                return ""
            if sticky_key:
                seed = f"{domain or ''}|{sticky_key}"
                return max(
                    healthy,
                    key=lambda u: hashlib.blake2b(f"{seed}|{u}".encode("utf-8"), digest_size=8).digest(),
                )
            url = healthy[self._rr % len(healthy)]
            self._rr = (self._rr + 1) % len(healthy)
            return url

    def record_request(self, proxy_url: str) -> None:
        if not proxy_url:
            return
        with self._lock:
            now = time.time()
            self._prune(now)
            q = self._requests.setdefault(str(proxy_url), deque())
            q.append(now)

    def record_success(self, proxy_url: str) -> None:
        """A successful request clears the consecutive-failure streak."""
        if not proxy_url:
            return
        with self._lock:
            url = str(proxy_url)
            self._failures[url] = 0
            try:
                self._successes[url] = int(self._successes.get(url, 0)) + 1
            except (TypeError, ValueError):
                self._successes[url] = 1

    @staticmethod
    def _eject_threshold() -> int:
        try:
            threshold = int(_setting("PROXY_EJECT_THRESHOLD", 3) or 3)
        except (TypeError, ValueError):
            threshold = 3
        return max(1, threshold)

    def _maybe_replace_webshare_proxy(self, proxy_url: str, http_client: Any = None) -> None:
        """Best-effort Webshare IP rotation; never raises or blocks ejection."""
        api_key = str(_setting("WEBSHARE_API_KEY", "") or "")
        if not api_key:
            return
        try:
            parsed = urllib.parse.urlsplit(proxy_url)
            address = parsed.hostname or ""
            port = parsed.port or 8000
        except (TypeError, ValueError):
            address, port = "", 8000
        payload = {"proxy_address": address, "port": port}
        headers = {
            "Authorization": f"Token {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        try:
            resp = _http_post(http_client, WEBSHARE_REPLACE_URL, headers, payload)
            code = getattr(resp, "status_code", getattr(resp, "status", 200))
            try:
                code = int(code)
            except (TypeError, ValueError):
                code = 200
            if code < 400:
                # A successful rotation should surface as a fresh active IP.
                self.refresh(force=True, http_client=http_client)
        except Exception:
            # Replacement may be denied or unsupported by the injected client;
            # the bad IP is already ejected at this point.
            pass

    def mark_error(
        self,
        proxy_url: str,
        status_code: int = 403,
        *,
        reason: str = "",
        http_client: Any = None,
    ) -> None:
        if not proxy_url:
            return
        try:
            code = int(status_code)
        except (TypeError, ValueError):
            return
        if code not in EJECTABLE_ERROR_CODES:
            return
        url = str(proxy_url)
        default_reason = {
            0: "network_error",
            403: "forbidden",
            429: "rate_limited",
            502: "bad_gateway",
            503: "service_unavailable",
            504: "gateway_timeout",
        }.get(code, f"http_{code}")
        clean_reason = _redact(str(reason or "").strip())[:300] or default_reason
        should_replace = False
        with self._lock:
            now = time.time()
            self._prune(now)
            failures = int(self._failures.get(url, 0)) + 1
            self._failures[url] = failures
            self._cooldowns[url] = now + self.COOLDOWN_SEC
            member = url in self._proxies
            if failures >= self._eject_threshold():
                self._quarantined[url] = {
                    "masked": _mask(url),
                    "reason": clean_reason,
                    "ejected_at": now,
                    "code": code,
                }
                self._proxies = [u for u in self._proxies if u != url]
                self._cooldowns.pop(url, None)
                self._rr %= max(1, len(self._proxies))
                # Only this pool's own IPs are swapped at Webshare. A proxy handed in from
                # elsewhere (a per-site proxy list) may be fine for every other site.
                should_replace = member
        if should_replace:
            self._maybe_replace_webshare_proxy(url, http_client)

    def quarantined_list(self) -> list[dict[str, Any]]:
        """Masked view of ejected IPs; passwords are never returned."""
        with self._lock:
            out: list[dict[str, Any]] = []
            for url, record in self._quarantined.items():
                entry = dict(record)
                entry["masked"] = _mask(str(entry.get("masked") or url))
                entry["reason"] = _redact(entry.get("reason", ""))[:300]
                try:
                    entry["code"] = int(entry.get("code", 0))
                except (TypeError, ValueError):
                    entry["code"] = 0
                try:
                    entry["ejected_at"] = float(entry.get("ejected_at", 0.0))
                except (TypeError, ValueError):
                    entry["ejected_at"] = 0.0
                out.append(entry)
            return out

    def unquarantine(self, proxy_url_or_masked: str) -> bool:
        """Restore an ejected IP to rotation by raw URL or masked URL."""
        token = str(proxy_url_or_masked or "").strip()
        if not token:
            return False
        with self._lock:
            target: str | None = None
            if token in self._quarantined:
                target = token
            else:
                token_mask = _mask(token)
                for url in self._quarantined:
                    if _mask(url) in (token, token_mask):
                        target = url
                        break
            if target is None:
                return False
            self._quarantined.pop(target, None)
            self._failures[target] = 0
            self._cooldowns.pop(target, None)
            if target not in self._proxies:
                self._proxies.append(target)
            return True

    def status(self, active_rpm_demand: float = 0.0) -> dict[str, Any]:
        with self._lock:
            self.ensure_loaded()
            now = time.time()
            self._prune(now)
            total = len(self._proxies)
            cooling = sum(1 for u in self._proxies if u in self._cooldowns)
            healthy = total - cooling
            current_rpm = float(sum(len(q) for q in self._requests.values()))
            rpm_per_ip = (current_rpm / healthy) if healthy > 0 else 0.0
            try:
                target = float(_setting("PROXY_TARGET_RPM_PER_IP", 7.0) or 0.0)
            except (TypeError, ValueError):
                target = 7.0
            if target <= 0:
                target = 7.0
            try:
                demand = max(0.0, float(active_rpm_demand or 0.0))
            except (TypeError, ValueError):
                demand = 0.0
            recommended = int(math.ceil(max(current_rpm, demand) / target)) if target > 0 else 0
            needs_more = (total > 0 and recommended > total) or (rpm_per_ip > target)
            quarantined = self.quarantined_list()
            if total > 0 and healthy == 0:
                health_state = "critical"
            elif cooling > 0 or quarantined or needs_more:
                health_state = "degraded"
            else:
                health_state = "healthy"
            return {
                "total_ips": total,
                "healthy_ips": healthy,
                "cooling_down_ips": cooling,
                "current_rpm": round(current_rpm, 2),
                "rpm_per_ip": round(rpm_per_ip, 2),
                "target_rpm_per_ip": target,
                "active_rpm_demand": demand,
                "recommended_ips": recommended,
                "needs_more_ips": bool(needs_more),
                "source": self._source,
                "last_refreshed_at": self._last_refreshed_at,
                "quarantined_ips": len(quarantined),
                "quarantined": quarantined,
                "health_state": health_state,
            }


# ------------------------------------------------------------------ singleton
_LOCK = threading.Lock()
_POOL: ProxyPool | None = None


def get_pool() -> ProxyPool:
    global _POOL
    if _POOL is None:
        with _LOCK:
            if _POOL is None:
                _POOL = ProxyPool()
    return _POOL


def reset_pool() -> None:
    """Drop the singleton (useful in tests)."""
    global _POOL
    with _LOCK:
        _POOL = None


def next_proxy(domain: str | None = None, *, sticky_key: str = "") -> str:
    return get_pool().next_proxy(domain=domain, sticky_key=sticky_key)


def mark_proxy_error(
    proxy_url: str,
    status_code: int = 403,
    *,
    reason: str = "",
    http_client: Any = None,
) -> None:
    get_pool().mark_error(proxy_url, status_code, reason=reason, http_client=http_client)


def record_request(proxy_url: str) -> None:
    get_pool().record_request(proxy_url)


def record_proxy_success(proxy_url: str) -> None:
    get_pool().record_success(proxy_url)


def unquarantine_proxy(proxy_url_or_masked: str) -> bool:
    return get_pool().unquarantine(proxy_url_or_masked)


def quarantined_proxies() -> list[dict[str, Any]]:
    return get_pool().quarantined_list()


def refresh_proxies(force: bool = False, http_client: Any = None) -> list[str]:
    return get_pool().refresh(force=force, http_client=http_client)


def pool_status(active_rpm_demand: float = 0.0) -> dict[str, Any]:
    return get_pool().status(active_rpm_demand=active_rpm_demand)
