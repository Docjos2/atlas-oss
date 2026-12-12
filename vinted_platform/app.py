# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Atlas Vinted — mobile-first PWA, REST API, SSE live feed and Remote MCP host.

Run locally:      .venv/bin/python -m uvicorn vinted_platform.app:app --port 8780
Run with workers: VINTED_MODE=hosted .venv/bin/python -m vinted_platform.app
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import inspect
import json
import math
import os
import secrets
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Any, Callable

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route, compile_path
from starlette.staticfiles import StaticFiles

from vinted_platform import __version__, config, db
from vinted_platform import fx as _fx

PLATFORM_DIR = Path(__file__).resolve().parent
STATIC_DIR = PLATFORM_DIR / "static"

COOKIE_NAME = "vp_token"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30

# 8 free OSS marketplaces.
OSS_SITE_IDS = ('facebook', 'vinted', 'wallapop', 'craigslist', 'offerup', 'mercari', 'kijiji', 'marktplaats')
PAID_SITE_IDS: tuple[str, ...] = ()
SITE_IDS = OSS_SITE_IDS
# Backward-compatible alias
# Free OSS marketplaces.
CLOUD_PRO_SITE_IDS = ('facebook', 'vinted', 'wallapop', 'craigslist', 'offerup', 'mercari', 'kijiji', 'marktplaats')
# Ops watchdog is throttled inside the background tick (self-healing runs every 5 min).
_LAST_WATCHDOG_TS = 0.0


# --------------------------------------------------------------------------- errors
class ApiError(Exception):
    """Domain error rendered as a JSON envelope."""

    def __init__(
        self,
        message: str,
        status: int = 400,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra or {}
        self.headers = headers


async def _api_error_handler(request: Request, exc: Exception) -> Response:
    if isinstance(exc, ApiError):
        payload = {"ok": False, "error": exc.message, **exc.extra}
        return JSONResponse(payload, status_code=exc.status, headers=exc.headers)
    if isinstance(exc, HTTPException):
        return JSONResponse(
            {"ok": False, "error": exc.detail or "not_found", "status": exc.status_code},
            status_code=exc.status_code,
        )
    traceback.print_exc()
    return JSONResponse({"ok": False, "error": "internal_server_error"}, status_code=500)


class _AuthRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter with bounded key eviction."""

    def __init__(self, *, max_keys: int = 10_000) -> None:
        self._max_keys = max(64, int(max_keys))
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}
        self._ops = 0

    def check(
        self,
        key: str,
        *,
        limit: int,
        window_sec: float,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Record a request if within the window limit; returns ``(allowed, retry_after_sec)``."""
        if limit <= 0 or window_sec <= 0:
            return True, 0
        ts = time.monotonic() if now is None else float(now)
        cutoff = ts - window_sec
        with self._lock:
            self._ops += 1
            if self._ops >= 256 or len(self._buckets) > self._max_keys:
                self._ops = 0
                stale_keys: list[str] = []
                for k, dq in self._buckets.items():
                    while dq and dq[0] <= cutoff:
                        dq.popleft()
                    if not dq:
                        stale_keys.append(k)
                for k in stale_keys:
                    self._buckets.pop(k, None)
                if len(self._buckets) > self._max_keys:
                    overflow = len(self._buckets) - self._max_keys
                    oldest_keys = sorted(
                        self._buckets.keys(),
                        key=lambda k: self._buckets[k][-1] if self._buckets[k] else 0.0,
                    )[:overflow]
                    for k in oldest_keys:
                        self._buckets.pop(k, None)

            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(math.ceil(window_sec - (ts - dq[0]))))
                return False, retry_after
            dq.append(ts)
            return True, 0


# --------------------------------------------------------------------------- helpers
def _mod(name: str):
    """Import a sibling worker module lazily; raise a clean 503 if it is unavailable."""
    import importlib

    try:
        return importlib.import_module(f"vinted_platform.{name}")
    except Exception as exc:  # pragma: no cover - depends on parallel worker output
        raise ApiError(f"module_unavailable:{name}:{exc}", status=503) from exc




def _fn(module: Any, name: str) -> Callable[..., Any]:
    fn = getattr(module, name, None)
    if not callable(fn):
        raise ApiError(f"interface_unavailable:{module.__name__}.{name}", status=503)
    return fn


async def _json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception as exc:
        raise ApiError("invalid_json_body", status=400) from exc
    if not isinstance(data, dict):
        raise ApiError("json_body_must_be_object", status=400)
    return data


def _normalize_sites(value: Any) -> list[str]:
    """Normalize arbitrary input to allowed site ids (8 OSS + 3 paid, Vinted default).

    Unknown labels (including legacy removed sites) are dropped instead of
    failing a watchlist save; an empty result always falls back to Vinted so
    the stored ``sites_json`` is valid.
    """
    if value is None:
        return ["vinted"]
    raw: list[Any]
    if isinstance(value, str):
        raw = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = [value]
    out: list[str] = []
    for item in raw:
        for part in str(item or "").split(","):
            site = part.strip().lower()
            if site in SITE_IDS and site not in out:
                out.append(site)
    return out or ["vinted"]


def _sites_fallback(region: str = "") -> dict[str, Any]:
    """Minimal OSS site catalog fallback (8 free marketplaces)."""
    labels = {'facebook': 'Facebook Marketplace', 'vinted': 'Vinted', 'wallapop': 'Wallapop', 'craigslist': 'Craigslist', 'offerup': 'OfferUp', 'mercari': 'Mercari', 'kijiji': 'Kijiji', 'marktplaats': 'Marktplaats'}
    return {
        "region": region,
        "sites": [{"id": sid, "name": label, "label": label, "tier": "oss", "available": True} for sid, label in labels.items()],
        "total": len(labels),
    }


def _bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val).strip().lower() in ("1", "true", "yes", "on", "y")


def _int(val: Any, default: int) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _float(val: Any, default: float) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _jsonable(obj: Any) -> Any:
    """Best-effort coercion so worker return values always serialize."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_jsonable(v) for v in obj]
    if hasattr(obj, "model_dump"):
        try:
            return _jsonable(obj.model_dump())
        except Exception:
            pass
    if hasattr(obj, "to_dict"):
        try:
            return _jsonable(obj.to_dict())
        except Exception:
            pass
    return str(obj)


def _ok(data: Any = None, status: int = 200, **extra: Any) -> JSONResponse:
    payload: dict[str, Any] = {"ok": True}
    if isinstance(data, dict) and "ok" not in data:
        payload.update(_jsonable(data))
    elif data is not None:
        payload["data"] = _jsonable(data)
    payload.update(_jsonable(extra))
    return JSONResponse(payload, status_code=status)


def _mask(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 10:
        return "•" * len(token)
    return f"{token[:8]}…{token[-4:]}"


def _base_url(request: Request) -> str:
    env = os.environ.get("VINTED_PUBLIC_URL", "").strip().rstrip("/")
    if env:
        return env
    try:
        return str(request.base_url).rstrip("/")
    except Exception:
        return config.PUBLIC_BASE_URL


# --------------------------------------------------------------------------- tiers
def _fallback_tier_limits(tier: str, mode: str | None = None) -> dict[str, Any]:
    """Config-backed tier limits used when the scheduler module is unavailable."""
    if mode == "selfhost" or tier == "selfhost":
        return {
            "tier": tier or "pro",
            "max_watchlists": config.TURBO_MAX_WATCHLISTS,
            "min_poll_sec": config.SELFHOST_MIN_POLL_SEC,
            "rpm_budget": config.SELFHOST_RPM_BUDGET,
            "monthly_credits": config.DEFAULT_PRO_MONTHLY_CREDITS,
            # Self-host is the free build: no autobuy or profit maths (Atlas Cloud only).
            "autobuy_allowed": False,
            "ebay_comps_allowed": False,
            "label": "Free",
        }
    if tier == "turbo":
        return {
            "tier": "turbo",
            "max_watchlists": config.TURBO_MAX_WATCHLISTS,
            "min_poll_sec": config.TURBO_MIN_POLL_SEC,
            "rpm_budget": config.TURBO_RPM_BUDGET,
            "monthly_credits": config.DEFAULT_TURBO_MONTHLY_CREDITS,
            "autobuy_allowed": False,
            "ebay_comps_allowed": False,
            "label": "Turbo",
        }
    if tier == "pro":
        return {
            "tier": "pro",
            "max_watchlists": config.PRO_MAX_WATCHLISTS,
            "min_poll_sec": config.PRO_MIN_POLL_SEC,
            "rpm_budget": config.PRO_RPM_BUDGET,
            "monthly_credits": config.DEFAULT_PRO_MONTHLY_CREDITS,
            "autobuy_allowed": False,
            "ebay_comps_allowed": False,
            "label": "Pro",
        }
    return {
        "tier": "free",
        "max_watchlists": config.FREE_MAX_WATCHLISTS,
        "min_poll_sec": config.FREE_MIN_POLL_SEC,
        "rpm_budget": config.FREE_RPM_BUDGET,
        "monthly_credits": 0,
        "autobuy_allowed": False,
        "ebay_comps_allowed": False,
        "label": "Free",
    }


def _dev_no_billing_enabled(mode: str | None = None) -> bool:
    eff = (mode or "").strip().lower()
    if eff == "selfhost":
        return False
    return os.environ.get("ATLAS_CLOUD_DEV_NO_BILLING", "").strip().lower() in ("1", "true", "yes")


def tier_limits(user: dict[str, Any], mode: str | None = None) -> dict[str, Any]:
    """Free / Pro / Turbo / Self-Host entitlements including the elastic RPM speed budget."""
    effective_mode = (mode or (user or {}).get("mode") or "").strip().lower() or None
    tier = "turbo" if _dev_no_billing_enabled(effective_mode) else str((user or {}).get("tier") or "free").strip().lower()
    fallback = _fallback_tier_limits(tier, mode=effective_mode)
    try:
        from vinted_platform.scheduler import tier_speed_budget

        ctx_user = {**(user or {}), "tier": tier}
        if effective_mode:
            ctx_user["mode"] = effective_mode
        result = tier_speed_budget(ctx_user)
        if isinstance(result, dict):
            return {**fallback, **result}
    except Exception:
        pass
    return fallback


def _speed_plan(user: dict[str, Any], watchlists: list[dict[str, Any]], mode: str | None = None) -> dict[str, Any]:
    """Effective poll plan from the scheduler, with a clean stdlib fallback."""
    effective_mode = (mode or (user or {}).get("mode") or "").strip().lower() or None
    ctx_user = {**(user or {}), "mode": effective_mode} if effective_mode else (user or {})
    try:
        from vinted_platform.scheduler import compute_effective_poll_plan

        result = compute_effective_poll_plan(ctx_user, watchlists or [])
        if isinstance(result, dict):
            return result
    except Exception:
        pass
    limits = tier_limits(user, mode=effective_mode)
    active = [w for w in (watchlists or []) if w and w.get("enabled", True)]
    weights = [2.0 if w.get("priority") else 1.0 for w in active]
    rpm = float(limits.get("rpm_budget") or 0)
    min_poll = int(limits.get("min_poll_sec") or 60)
    total = sum(weights)
    interval = max(min_poll, math.ceil(60.0 * total / rpm)) if (rpm > 0 and total) else min_poll
    per = {w.get("id", i): interval for i, w in enumerate(active)}
    return {
        **limits,
        "active_watchlists": len(active),
        "effective_poll_sec": interval,
        "priority_poll_sec": interval,
        "used_rpm": round(sum(60.0 / s for s in per.values()), 2),
        "throttled": False,
        "slowdown_message": "",
        "upgrade_hint": "",
        "per_watchlist_sec": per,
    }


def _is_selfhost(mode: str) -> bool:
    return mode == "selfhost"


def _is_active_now(user: dict[str, Any]) -> tuple[bool, str]:
    """Returns (active, human hint) using scheduler helper when available."""
    if not user.get("active_hours_enabled"):
        return True, "24/7"
    try:
        from vinted_platform.scheduler import is_within_active_hours

        result = is_within_active_hours(user)
        if isinstance(result, tuple):
            allowed = bool(result[0])
            reason = str(result[1]) if len(result) > 1 else "scheduled"
            return allowed, reason
        return bool(result), "scheduled"
    except Exception:
        pass
    # Fallback: interpret the user's timezone manually.
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(user.get("timezone") or "UTC")
        hour = datetime.now(tz).hour
        start = _int(user.get("active_start_hour"), 7)
        end = _int(user.get("active_end_hour"), 23)
        if start == end:
            return True, "24/7"
        if start < end:
            return start <= hour < end, "scheduled"
        return hour >= start or hour < end, "scheduled"
    except Exception:
        return True, "scheduled"


def sanitize_user(user: dict[str, Any], mode: str, base_url: str) -> dict[str, Any]:
    out = {k: v for k, v in user.items() if k not in ("password_hash",)}
    raw_key = out.pop("byok_api_key", "") or ""
    out["has_byok_key"] = bool(raw_key)
    out["byok_api_key_masked"] = _mask(raw_key) if raw_key else ""
    out["mode"] = mode
    out["mcp_url"] = f"{base_url}/mcp"
    out["mcp_token_masked"] = _mask(user.get("mcp_token", ""))
    out["tier_limits"] = tier_limits(user, mode=mode)
    active, hint = _is_active_now(user)
    out["active_now"] = active
    out["active_hint"] = hint
    out["server_time"] = time.time()
    return out


def public_account(acct: dict[str, Any], spend: dict[str, Any] | None = None) -> dict[str, Any]:
    """Never leak raw cookie values — only count + cookie names."""
    cookies = acct.get("cookies") or {}
    out = {k: v for k, v in acct.items() if k != "cookies"}
    out["cookie_names"] = sorted(list(cookies.keys()))[:24]
    if spend:
        out["spend_stats"] = spend
    return out


# --------------------------------------------------------------------------- starter presets
# Accurate, real-world US resale targets (used-market sold medians, late 2026).
# ``fee_pct`` is the selling fee assumed for the net-profit preview.
_PHONE_EXCLUDES = ["icloud locked", "carrier locked", "parts", "cracked", "broken", "box only", "case only", "read description"]
STARTER_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "iphone-15-pro-128", "name": "iPhone 15 Pro 128GB", "category": "Phones",
        "queries": ["iphone 15 pro 128gb"], "max_price": 480.0, "min_price": 250.0,
        "target_resale_price": 690.0, "min_profit": 60.0, "poll_interval_sec": 30, "fee_pct": 13.25,
        "sites": ["facebook", "offerup", "mercari", "craigslist"], "exclude_keywords": _PHONE_EXCLUDES,
        "grading_rubric": "A: unlocked, 85%+ battery health, no cracks, clean IMEI. B: light scuffs. F: iCloud/carrier locked, cracked glass, Pro Max or Plus mislabels.",
    },
    {
        "id": "iphone-14-pro-128", "name": "iPhone 14 Pro 128GB", "category": "Phones",
        "queries": ["iphone 14 pro 128gb"], "max_price": 320.0, "min_price": 160.0,
        "target_resale_price": 490.0, "min_profit": 50.0, "poll_interval_sec": 30, "fee_pct": 13.25,
        "sites": ["facebook", "offerup", "mercari", "craigslist"], "exclude_keywords": _PHONE_EXCLUDES,
        "grading_rubric": "A: unlocked, 85%+ battery, no cracks. B: minor wear. F: locked, cracked, Face ID broken.",
    },
    {
        "id": "iphone-13-128", "name": "iPhone 13 128GB", "category": "Phones",
        "queries": ["iphone 13 128gb"], "max_price": 180.0, "min_price": 90.0,
        "target_resale_price": 310.0, "min_profit": 40.0, "poll_interval_sec": 60, "fee_pct": 13.25,
        "sites": ["facebook", "offerup", "mercari", "craigslist"], "exclude_keywords": _PHONE_EXCLUDES + ["mini"],
        "grading_rubric": "A: unlocked, 80%+ battery, clean screen. F: mini or Pro mislabels, locked, cracked.",
    },
    {
        "id": "ps5-slim-disc", "name": "PS5 Slim Disc", "category": "Gaming",
        "queries": ["ps5 slim disc"], "max_price": 260.0, "min_price": 150.0,
        "target_resale_price": 395.0, "min_profit": 50.0, "poll_interval_sec": 30, "fee_pct": 13.25,
        "sites": ["facebook", "offerup", "craigslist", "mercari"], "exclude_keywords": ["digital", "controller only", "box only", "broken", "hdmi port"],
        "grading_rubric": "A: disc edition, controller + cables included, powers on. F: digital edition, banned console, HDMI damage.",
    },
    {
        "id": "macbook-air-m2-13", "name": "MacBook Air M2 13\"", "category": "Laptops",
        "queries": ["macbook air m2 13"], "max_price": 450.0, "min_price": 250.0,
        "target_resale_price": 680.0, "min_profit": 70.0, "poll_interval_sec": 60, "fee_pct": 13.25,
        "sites": ["facebook", "offerup", "craigslist", "mercari"], "exclude_keywords": ["mdm", "icloud locked", "activation lock", "parts", "cracked", "15 inch"],
        "grading_rubric": "A: no activation lock or MDM, under 300 cycles, clean screen. F: locked, liquid damage, cracked display.",
    },
    {
        "id": "switch-oled", "name": "Nintendo Switch OLED", "category": "Gaming",
        "queries": ["nintendo switch oled"], "max_price": 150.0, "min_price": 80.0,
        "target_resale_price": 245.0, "min_profit": 35.0, "poll_interval_sec": 60, "fee_pct": 13.25,
        "sites": ["facebook", "offerup", "craigslist", "mercari"], "exclude_keywords": ["lite", "case only", "dock only", "banned", "broken"],
        "grading_rubric": "A: OLED model, dock + Joy-Cons, no drift. F: Lite or V1 mislabels, banned, screen burn.",
    },
    {
        "id": "airpods-pro-2-usbc", "name": "AirPods Pro 2 USB-C", "category": "Audio",
        "queries": ["airpods pro 2 usb-c"], "max_price": 95.0, "min_price": 45.0,
        "target_resale_price": 165.0, "min_profit": 25.0, "poll_interval_sec": 60, "fee_pct": 13.25,
        "sites": ["facebook", "offerup", "mercari", "craigslist"], "exclude_keywords": ["case only", "left only", "right only", "replica", "lightning"],
        "grading_rubric": "A: USB-C case, serial visible, both buds. F: replicas, lightning case, single bud.",
    },
    {
        "id": "cars-civic-camry", "name": "Clean-Title Honda Civic / Toyota Camry", "category": "Cars",
        "queries": ["honda civic", "toyota camry"], "max_price": 5500.0, "min_price": 2500.0,
        "target_resale_price": 8200.0, "min_profit": 1200.0, "poll_interval_sec": 15, "fee_pct": 3.0,
        "sites": ["facebook", "craigslist", "offerup"], "exclude_keywords": ["salvage", "rebuilt", "no title", "parts only", "flood", "lien"],
        "grading_rubric": "A: clean title in hand, under 160k miles, runs and drives. F: salvage or rebuilt title, no title, flood, major mechanical.",
    },
)


def preset_profit(max_price: float, resale: float, fee_pct: float) -> dict[str, float]:
    net = round(float(resale) * (1.0 - float(fee_pct) / 100.0) - float(max_price), 2)
    roi = round(net / float(max_price) * 100.0, 1) if max_price else 0.0
    return {"est_net_profit": net, "roi_pct": roi}


def public_preset(preset: dict[str, Any]) -> dict[str, Any]:
    out = dict(preset)
    out.setdefault("currency", "USD")  # the starter presets are priced in US dollars
    out["exclude_keywords"] = list(preset.get("exclude_keywords") or [])
    out.update(preset_profit(preset["max_price"], preset["target_resale_price"], preset["fee_pct"]))
    return out


def _mask_secret(raw: str) -> str:
    raw = str(raw or "")
    if not raw:
        return ""
    return f"{raw[:4]}••••{raw[-3:]}" if len(raw) > 10 else "••••"


def public_prefs(prefs: dict[str, Any]) -> dict[str, Any]:
    """Preferences safe for the browser: telegram token + proxy creds masked."""
    out = dict(prefs or {})
    tok = str(out.pop("telegram_bot_token", "") or "")
    out["has_telegram_token"] = bool(tok)
    out["telegram_bot_token_masked"] = _mask_secret(tok)
    lines = [ln.strip() for ln in str(out.get("proxy_list") or "").splitlines() if ln.strip()]
    masked = []
    for ln in lines:
        if "@" in ln and ":" in ln.split("@", 1)[0].split("//")[-1]:
            scheme, _, rest = ln.rpartition("//")
            creds, _, host = rest.partition("@")
            user = creds.split(":", 1)[0]
            masked.append(f"{scheme + '//' if scheme else ''}{user}:••••@{host}")
        else:
            masked.append(ln)
    out["proxy_list"] = "\n".join(masked)
    out["proxy_count"] = len(lines)
    return out


# --------------------------------------------------------------------------- app factory
def create_app(db_path: Path | str | None = None, mode: str | None = None, start_background: bool = False) -> Starlette:
    resolved_mode = (mode or os.environ.get("VINTED_MODE") or config.MODE or "selfhost").strip().lower()
    if resolved_mode not in ("selfhost", "hosted"):
        resolved_mode = "selfhost"
    resolved_db = Path(db_path) if db_path else Path(os.environ.get("VINTED_DB_PATH") or config.DB_PATH)

    def _init_all_schemas() -> None:
        db.init_db(resolved_db)

    _init_all_schemas()
    with contextlib.suppress(Exception):
        if not getattr(_mod("support_log"), "_PROCESS", ""):
            _mod("support_log").set_process("web")

    def _support_log(uid: str, level: str, source: str, message: str, **kw: Any) -> None:
        """One line for the Logs page (redacted inside support_log). Never raises."""
        with contextlib.suppress(Exception):
            _mod("support_log").record(uid, level, source, message, db_path=resolved_db, **kw)

    def _cookie_secure(request: Request) -> bool:
        pub = os.environ.get("VINTED_PUBLIC_URL") or config.PUBLIC_BASE_URL
        return request.url.scheme == "https" or str(pub).startswith("https://")


    def _require_autobuy_tier(user: dict[str, Any]) -> None:
        if _is_selfhost(resolved_mode):
            # The free build (self-host and the open-source export) has no autobuy at all.
            raise ApiError("autobuy_unavailable_in_oss", status=403, extra={"upgrade": "cloud"})
        if not tier_limits(user, mode=resolved_mode).get("autobuy_allowed", False):
            raise ApiError(
                "autobuy_unavailable_in_oss",
                status=402,
                extra={"tier": str(user.get("tier") or "free"), "upgrade": "pro"},
            )

    def _raise_domain_value_error(exc: ValueError) -> None:
        msg = str(exc) or "invalid_request"
        low = msg.lower()
        status = 404 if ("not found" in low or "not_found" in low) else 400
        raise ApiError(msg, status=status) from exc

    # ------------------------------------------------------------- auth
    auth_rate_limiter = _AuthRateLimiter()

    def _client_ip(request: Request) -> str:
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            first = xff.split(",", 1)[0].strip()
            if first:
                return first
        xri = (request.headers.get("x-real-ip") or "").strip()
        if xri:
            return xri
        client = getattr(request, "client", None)
        host = getattr(client, "host", None) if client is not None else None
        return str(host or "unknown")

    def _enforce_auth_rate_limit(request: Request, bucket: str) -> None:
        if _is_selfhost(resolved_mode):
            return
        limit = _int(os.environ.get("VINTED_AUTH_RATE_LIMIT"), 30)
        if limit <= 0:
            return
        window_sec = max(1.0, _float(os.environ.get("VINTED_AUTH_RATE_WINDOW_SEC"), 60.0))
        key = f"{bucket}:{_client_ip(request)}"
        allowed, retry_after = auth_rate_limiter.check(key, limit=limit, window_sec=window_sec)
        if not allowed:
            raise ApiError(
                "rate_limited",
                status=429,
                extra={"retry_after_sec": retry_after},
                headers={"Retry-After": str(retry_after)},
            )

    def _candidate_tokens(request: Request) -> list[str]:
        tokens: list[str] = []
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            tokens.append(auth[7:].strip())
        cookie = request.cookies.get(COOKIE_NAME) or ""
        if cookie:
            tokens.append(cookie.strip())
        qp = request.query_params.get("token")
        if qp:
            tokens.append(qp.strip())
        return [t for t in tokens if t]

    def _resolve_user(request: Request) -> dict[str, Any] | None:
        for token in _candidate_tokens(request):
            user = db.get_user_by_api_token(token, db_path=resolved_db)
            if user:
                return user
        return None

    def _migrate_atlas_ai_key(user: dict[str, Any] | None) -> dict[str, Any] | None:
        # Older versions kept the Atlas AI key in byok_api_key; move it to its own slot once.
        if user and str(user.get("byok_api_key") or "").startswith("atl_ai_"):
            with contextlib.suppress(Exception):
                return _mod("atlas_ai_client").migrate_legacy_key(user, resolved_db) or user
        return user

    def _ensure_dev_cloud_user() -> dict[str, Any]:
        dev_email = os.environ.get("ATLAS_CLOUD_DEV_EMAIL", "dev@resellatlas.local").strip().lower() or "dev@resellatlas.local"
        existing = db.get_user_by_email(dev_email, db_path=resolved_db)
        if existing:
            patch: dict[str, Any] = {}
            if str(existing.get("tier") or "").lower() != "turbo":
                patch["tier"] = "turbo"
            if not existing.get("ai_credits_enabled"):
                patch["ai_credits_enabled"] = True
            if int(existing.get("ai_daily_check_cap") or 0) < 10000:
                patch["ai_daily_check_cap"] = 10000
            if patch:
                existing = db.update_user(existing["id"], patch, db_path=resolved_db) or existing
            return existing
        created = db.create_user(dev_email, secrets.token_urlsafe(24), tier="turbo", ai_credits_balance=5000, db_path=resolved_db)
        return db.update_user(created["id"], {"ai_credits_enabled": True, "ai_daily_check_cap": 10000}, db_path=resolved_db) or created

    def get_current_user(request: Request, required: bool = True) -> dict[str, Any] | None:
        user = _resolve_user(request)
        if user:
            return _migrate_atlas_ai_key(user)
        if _is_selfhost(resolved_mode):
            return _migrate_atlas_ai_key(db.ensure_selfhost_user(db_path=resolved_db))
        if _dev_no_billing_enabled(resolved_mode) and os.environ.get("ATLAS_CLOUD_DEV_AUTO_USER", "").strip().lower() in ("1", "true", "yes"):
            return _migrate_atlas_ai_key(_ensure_dev_cloud_user())
        if required:
            raise ApiError("unauthorized", status=401)
        return None

    def _require_admin(request: Request) -> None:
        if _is_selfhost(resolved_mode):
            return
        secret = os.environ.get("VINTED_ADMIN_SECRET") or config.ADMIN_SECRET
        supplied = request.headers.get("x-admin-secret") or ""
        if not secret or not hmac.compare_digest(supplied, secret):
            raise ApiError("admin_forbidden", status=403)

    # ------------------------------------------------------------- auth routes
    async def api_signup(request: Request) -> Response:
        _enforce_auth_rate_limit(request, "signup")
        if not _is_selfhost(resolved_mode) and os.environ.get("VINTED_ALLOW_SIGNUP", "1") == "0":
            raise ApiError("signup_disabled", status=403)
        if _is_selfhost(resolved_mode):
            raise ApiError("signup_unavailable_in_selfhost_mode", status=403)
        body = await _json_body(request)
        email = str(body.get("email") or "").strip().lower()
        password = str(body.get("password") or "")
        if "@" not in email or len(email) < 3:
            raise ApiError("invalid_email", status=400)
        if len(password) < 8:
            raise ApiError("password_too_short_min_8", status=400)
        if db.get_user_by_email(email, db_path=resolved_db):
            raise ApiError("email_already_registered", status=409)
        tier = str(body.get("tier") or "free").strip().lower()
        if tier not in ("free", "pro"):
            tier = "free"
        if tier == "pro" and not _bool(os.environ.get("VINTED_ALLOW_SELF_UPGRADE"), False):
            tier = "free"
        try:
            user = db.create_user(email, password, tier=tier, db_path=resolved_db)
        except Exception as exc:
            raise ApiError(f"signup_failed:{exc}", status=400) from exc
        db.log_audit(user["id"], "auth.signup", user["id"], {"tier": tier}, db_path=resolved_db)
        resp = _ok(
            user=sanitize_user(user, resolved_mode, _base_url(request)),
            api_token=user["api_token"],
            mcp_token=user["mcp_token"],
        )
        resp.set_cookie(
            COOKIE_NAME, user["api_token"], max_age=COOKIE_MAX_AGE, httponly=True,
            samesite="lax", secure=_cookie_secure(request), path="/",
        )
        return resp

    async def api_login(request: Request) -> Response:
        _enforce_auth_rate_limit(request, "login")
        body = await _json_body(request)
        email = str(body.get("email") or "").strip().lower()
        password = str(body.get("password") or "")
        user = db.get_user_by_email(email, db_path=resolved_db) if email else None
        if not user or not db.verify_password(password, user.get("password_hash", "")):
            raise ApiError("invalid_credentials", status=401)
        db.log_audit(user["id"], "auth.login", user["id"], {}, db_path=resolved_db)
        resp = _ok(
            user=sanitize_user(user, resolved_mode, _base_url(request)),
            api_token=user["api_token"],
            mcp_token=user["mcp_token"],
        )
        resp.set_cookie(
            COOKIE_NAME, user["api_token"], max_age=COOKIE_MAX_AGE, httponly=True,
            samesite="lax", secure=_cookie_secure(request), path="/",
        )
        return resp

    async def api_logout(request: Request) -> Response:
        resp = _ok({"logged_out": True})
        resp.delete_cookie(COOKIE_NAME, path="/")
        return resp

    async def api_me(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        base = _base_url(request)
        return _ok(
            user=sanitize_user(user, resolved_mode, base),
            mode=resolved_mode,
            mcp_url=f"{base}/mcp",
            version=__version__,
            domains=list(config.VINTED_DOMAINS.keys()),
            tier_limits=tier_limits(user, mode=resolved_mode),
            speed_plan=_speed_plan(user, db.list_watchlists(user["id"], db_path=resolved_db), mode=resolved_mode),
            ai=_ai_bundle(user),
            source_url=getattr(config, "ATLAS_SOURCE_URL", "") or "",
        )

    async def api_update_settings(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        patch: dict[str, Any] = {}

        if "timezone" in body:
            tz = str(body.get("timezone") or "").strip()
            if tz:
                try:
                    from zoneinfo import ZoneInfo

                    ZoneInfo(tz)
                except Exception as exc:
                    raise ApiError("unknown_timezone", status=400) from exc
                patch["timezone"] = tz
        for key in ("active_hours_enabled", "ai_credits_enabled", "cloud_agent_enabled", "dry_run_global"):
            if key in body:
                patch[key] = _bool(body.get(key))
        if "active_start_hour" in body:
            patch["active_start_hour"] = max(0, min(23, _int(body.get("active_start_hour"), 7)))
        if "active_end_hour" in body:
            patch["active_end_hour"] = max(0, min(24, _int(body.get("active_end_hour"), 23)))
        if "ai_mode" in body:
            ai_mode = str(body.get("ai_mode") or "").strip().lower()
            alias = {"in_house_credits": "credits", "in_house": "credits", "programmatic_only": "programmatic", "rules": "programmatic"}
            ai_mode = alias.get(ai_mode, ai_mode)
            if ai_mode not in ("agent", "credits", "byok", "programmatic"):
                raise ApiError("invalid_ai_mode", status=400)
            patch["ai_mode"] = ai_mode
        if "ai_daily_check_cap" in body:
            patch["ai_daily_check_cap"] = max(0, _int(body.get("ai_daily_check_cap"), 50))
        for key in ("byok_base_url", "byok_model", "discord_webhook"):
            if key in body:
                patch[key] = str(body.get(key) or "").strip()
        if "byok_api_key" in body:
            raw = str(body.get("byok_api_key") or "").strip()
            if raw and "•" not in raw and "…" not in raw:
                patch["byok_api_key"] = raw
            elif body.get("clear_byok_key"):
                patch["byok_api_key"] = ""
        if _bool(body.get("clear_byok_key"), False):
            patch["byok_api_key"] = ""
        # Settings > AI Model & Keys: one model + key powers Side Chat AND Photo Verify.
        if "ai_model" in body:
            patch["byok_model"] = str(body.get("ai_model") or "").strip()[:160]
        if "ai_base_url" in body:
            patch["byok_base_url"] = str(body.get("ai_base_url") or "").strip()[:300]
        atlas_key_new = ""
        if "byok_api_key" in patch and str(patch["byok_api_key"]).startswith("atl_ai_"):
            atlas_key_new = str(patch.pop("byok_api_key"))
        if "ai_api_key" in body:
            raw_ai = str(body.get("ai_api_key") or "").strip()
            # A pasted Atlas AI key may come with quotes, spaces or line breaks around it.
            raw_ai = _mod("atlas_ai_client").clean_pasted_key(raw_ai) or raw_ai
            if raw_ai and "•" not in raw_ai and "…" not in raw_ai:
                if raw_ai.startswith("atl_ai_"):
                    # Atlas AI keys go to their own slot; the user's own key is left alone.
                    atlas_key_new = raw_ai
                elif str(body.get("ai_provider") or "").strip().lower() == "atlas":
                    raise ApiError("atlas_ai_key_format", status=400)
                else:
                    patch["byok_api_key"] = raw_ai
        if atlas_key_new:
            if len(atlas_key_new) > 200 or not all((c.isascii() and c.isalnum()) or c in "_-" for c in atlas_key_new):
                raise ApiError("atlas_ai_key_format", status=400)
            # Free balance check first, so a mistyped key never replaces a working one. If the
            # gateway cannot be reached the key is saved anyway (it is checked again on use).
            aic_check = _mod("atlas_ai_client")
            key_to_check = atlas_key_new
            try:
                await run_in_threadpool(lambda: aic_check.check_key(key_to_check))
            except aic_check.AtlasAIError as exc:
                if exc.atlas_code in ("atlas_ai_key_invalid", "atlas_ai_request_rejected"):
                    raise ApiError("atlas_ai_key_invalid", status=400) from exc
                if exc.atlas_code == "atlas_ai_key_blocked":
                    raise ApiError("atlas_ai_key_blocked", status=400) from exc
            body = {**body, "ai_provider": "atlas"}

        pref_patch = _apply_pref_patch(user, body)
        if atlas_key_new:
            aic = _mod("atlas_ai_client")
            aic.save_key(user["id"], atlas_key_new, resolved_db)
            db.log_audit(user["id"], "atlas_ai.key_saved", user["id"], {"key_hint": aic.key_hint(atlas_key_new)},
                         db_path=resolved_db)
            pref_patch = {**pref_patch, "atlas_ai_key": "saved"}
        elif _bool(body.get("clear_atlas_ai_key"), False):
            _mod("atlas_ai_client").save_key(user["id"], "", resolved_db)
            pref_patch = {**pref_patch, "atlas_ai_key": "cleared"}
        updated = db.update_user(user["id"], patch, db_path=resolved_db) if patch else user
        updated = updated or user
        db.log_audit(user["id"], "settings.update", user["id"], {"keys": sorted([*patch, *pref_patch])}, db_path=resolved_db)
        if {"byok_api_key", "byok_model", "byok_base_url", "ai_provider", "atlas_ai_key", "auto_photo_check"} & {*patch, *pref_patch}:
            # A new key, model or provider may be the fix for a paused automatic check.
            with contextlib.suppress(Exception):
                _mod("autocheck").resume(user["id"], why="AI settings changed", db_path=resolved_db)
        return _ok(
            user=sanitize_user(updated, resolved_mode, _base_url(request)),
            mode=resolved_mode,
            ai=_ai_bundle(updated),
        )

    async def api_rotate_mcp_token(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        token = db.rotate_mcp_token(user["id"], db_path=resolved_db)
        db.log_audit(user["id"], "mcp_token.rotate", user["id"], {}, db_path=resolved_db)
        base = _base_url(request)
        return _ok(mcp_token=token, mcp_token_masked=_mask(token), mcp_url=f"{base}/mcp")

    async def api_rotate_api_token(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        try:
            token = db.rotate_api_token(user["id"], db_path=resolved_db)
        except ValueError as exc:
            _raise_domain_value_error(exc)
        resp = _ok(api_token=token, api_token_masked=_mask(token))
        if request.cookies.get(COOKIE_NAME):
            resp.set_cookie(
                COOKIE_NAME,
                token,
                max_age=COOKIE_MAX_AGE,
                httponly=True,
                samesite="lax",
                secure=_cookie_secure(request),
                path="/",
            )
        return resp

    async def api_change_password(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        if _is_selfhost(resolved_mode):
            raise ApiError("password_change_unavailable_in_selfhost_mode", status=403)
        body = await _json_body(request)
        current_password = str(body.get("current_password") or "")
        new_password = str(body.get("new_password") or "")
        rotate_token = _bool(body.get("rotate_token"), True)
        res = db.change_user_password(
            user["id"],
            current_password,
            new_password,
            rotate_token=rotate_token,
            db_path=resolved_db,
        )
        if not res.get("ok"):
            err = str(res.get("error") or "password_change_failed")
            raise ApiError(err, status=404 if err == "user_not_found" else 400)
        resp = _ok(
            user=sanitize_user(res["user"], resolved_mode, _base_url(request)),
            api_token=res["api_token"],
            sessions_revoked=res.get("sessions_revoked", 0),
        )
        if request.cookies.get(COOKIE_NAME):
            resp.set_cookie(
                COOKIE_NAME,
                res["api_token"],
                max_age=COOKIE_MAX_AGE,
                httponly=True,
                samesite="lax",
                secure=_cookie_secure(request),
                path="/",
            )
        return resp

    async def api_password_reset_request(request: Request) -> Response:
        _enforce_auth_rate_limit(request, "password_reset_request")
        body = await _json_body(request)
        email = str(body.get("email") or "").strip().lower()
        created = db.create_password_reset_token(email, db_path=resolved_db) if email else None
        payload: dict[str, Any] = {"sent": True}
        if created and os.environ.get("VINTED_EXPOSE_RESET_TOKEN_FOR_TEST") == "1":
            payload["reset_token"] = created["token"]
            payload["expires_at"] = created["expires_at"]
        return _ok(payload)

    async def api_password_reset_confirm(request: Request) -> Response:
        _enforce_auth_rate_limit(request, "password_reset_confirm")
        body = await _json_body(request)
        raw_token = str(body.get("token") or body.get("reset_token") or "").strip()
        new_password = str(body.get("new_password") or "")
        res = db.confirm_password_reset(raw_token, new_password, db_path=resolved_db)
        if not res.get("ok"):
            raise ApiError(str(res.get("error") or "invalid_or_expired_token"), status=400)
        return _ok(
            user=sanitize_user(res["user"], resolved_mode, _base_url(request)),
            api_token=res["api_token"],
            sessions_revoked=res.get("sessions_revoked", 0),
        )

    async def api_export_me(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        data = db.export_user_data(user["id"], db_path=resolved_db)
        if not data.get("ok"):
            raise ApiError(str(data.get("error") or "user_not_found"), status=404)
        return _ok({k: v for k, v in data.items() if k != "ok"})

    async def api_delete_me(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        if _is_selfhost(resolved_mode):
            raise ApiError("account_delete_unavailable_in_selfhost_mode", status=403)
        body = await _json_body(request)
        password = str(body.get("password") or "")
        if not password or not db.verify_password(password, str(user.get("password_hash") or "")):
            raise ApiError("invalid_password", status=400)
        purged_media = 0
        summary = db.delete_user_cascade(user["id"], db_path=resolved_db)
        if not summary.get("ok"):
            raise ApiError(str(summary.get("error") or "user_not_found"), status=404)
        resp = _ok(
            deleted=True,
            user_id=summary["user_id"],
            deleted_counts=summary.get("deleted_counts", {}),
            purged_media_count=purged_media,
        )
        resp.delete_cookie(COOKIE_NAME, path="/")
        return resp

    async def api_credits(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        today = time.strftime("%Y-%m-%d", time.gmtime())
        checks_today = _int(user.get("ai_checks_today"), 0) if user.get("ai_checks_day") == today else 0
        ledger = db.list_credit_ledger(user["id"], limit=40, db_path=resolved_db)
        return _ok(
            balance=_int(user.get("ai_credits_balance"), 0),
            enabled=bool(user.get("ai_credits_enabled")),
            checks_today=checks_today,
            daily_cap=_int(user.get("ai_daily_check_cap"), 50),
            ai_mode=user.get("ai_mode") or "agent",
            ledger=ledger,
        )


    def _call_worker(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Call a lazily imported collaborator, tolerating narrower signatures."""
        try:
            params = inspect.signature(fn).parameters
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kwargs = {k: v for k, v in kwargs.items() if k in params}
            return fn(*args, **kwargs)
        except TypeError:
            return fn(*args)

    async def api_admin_grant(request: Request) -> Response:
        _require_admin(request)
        body = await _json_body(request)
        target = str(body.get("user_id") or "").strip()
        target_user = db.get_user(target, db_path=resolved_db) if target else None
        if not target_user:
            email = str(body.get("email") or "").strip().lower()
            target_user = db.get_user_by_email(email, db_path=resolved_db) if email else None
        if not target_user:
            raise ApiError("target_user_not_found", status=404)
        target = target_user["id"]

        tier_override = body.get("tier")
        updated_user = target_user
        if tier_override is not None and str(tier_override).strip():
            norm_tier = str(tier_override).strip().lower()
            if norm_tier not in ("free", "pro", "turbo"):
                raise ApiError("invalid_tier", status=400)
            patch: dict[str, Any] = {"tier": norm_tier}
            if norm_tier in ("pro", "turbo"):
                patch["ai_credits_enabled"] = True
            updated_user = db.update_user(target, patch, db_path=resolved_db) or target_user
            db.log_audit(target, "tier.admin_override", "admin", {"tier": norm_tier}, db_path=resolved_db)

        has_delta = "delta" in body and body.get("delta") not in (None, "")
        has_amount = "amount" in body and body.get("amount") not in (None, "")
        set_balance = _bool(body.get("set_balance"), False)
        result: dict[str, Any] = {
            "user_id": target,
            "balance": _int(updated_user.get("ai_credits_balance"), 0),
            "delta": 0,
            "tier": updated_user.get("tier"),
        }
        if has_delta or has_amount:
            if set_balance:
                desired = max(0, _int(body.get("amount") if has_amount else body.get("delta"), 0))
                current_bal = _int(updated_user.get("ai_credits_balance"), 0)
                delta = desired - current_bal
            else:
                delta = _int(body.get("delta"), 0) if has_delta else _int(body.get("amount"), 0)
                if delta == 0 and tier_override is None:
                    raise ApiError("delta_required", status=400)
            reason = str(body.get("reason") or ("admin_set_balance" if set_balance else "admin_grant"))[:120]
            if delta != 0:
                result = db.adjust_credits(target, delta, reason, str(body.get("ref_id") or "admin"), db_path=resolved_db)
                result["tier"] = updated_user.get("tier")
                db.log_audit(
                    target,
                    "credits.grant",
                    "admin",
                    {"delta": delta, "reason": reason, "set_balance": set_balance},
                    db_path=resolved_db,
                )
        elif tier_override is None:
            raise ApiError("delta_required", status=400)
        return _ok(result)

    def _proxy_demand() -> float:
        """Sum the effective RPM demand of every enabled watchlist on the host."""
        total = 0.0
        for other in db.list_users(db_path=resolved_db):
            wls = db.list_watchlists(other["id"], enabled_only=True, db_path=resolved_db)
            if not wls:
                continue
            plan = _speed_plan(other, wls)
            used = plan.get("used_rpm")
            if used is None:
                per = plan.get("per_watchlist_sec") or {}
                used = sum(60.0 / max(1, int(v)) for v in per.values())
            total += float(used or 0.0)
        return round(total, 2)

    async def api_admin_proxies(request: Request) -> Response:
        _require_admin(request)
        module = _mod("proxy_pool")
        status = _fn(module, "pool_status")
        demand = _proxy_demand()
        try:
            result = await run_in_threadpool(lambda: _call_worker(status, active_rpm_demand=demand))
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(f"proxy_status_failed:{exc}", status=502) from exc
        return JSONResponse({"ok": True, "status": _jsonable(result), "active_rpm_demand": demand})

    async def api_admin_proxies_refresh(request: Request) -> Response:
        _require_admin(request)
        module = _mod("proxy_pool")
        refresh = _fn(module, "refresh_proxies")
        try:
            refreshed = await run_in_threadpool(lambda: _call_worker(refresh, force=True))
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(f"proxy_refresh_failed:{exc}", status=502) from exc
        status_fn = getattr(module, "pool_status", None)
        status: Any = refreshed
        if callable(status_fn):
            try:
                status = await run_in_threadpool(
                    lambda: _call_worker(status_fn, active_rpm_demand=_proxy_demand())
                )
            except Exception:
                status = refreshed
        return JSONResponse({"ok": True, "status": _jsonable(status)})


    # ------------------------------------------------ sites / ops / AI support
    async def api_sites(request: Request) -> Response:
        """OSS site catalog (8 free marketplaces, optionally filtered by region)."""
        region = request.query_params.get("region", "")
        allowed = set(CLOUD_PRO_SITE_IDS)
        try:
            module = _mod("sites")
            list_sites = _fn(module, "list_sites")
            result = await run_in_threadpool(lambda: _call_worker(list_sites, region=region))
        except ApiError as exc:
            if exc.status != 503:
                raise
            result = _sites_fallback(region)
        if isinstance(result, str):
            with contextlib.suppress(Exception):
                result = json.loads(result)
        if isinstance(result, dict):
            if isinstance(result.get("sites"), list):
                filtered = [
                    s for s in result["sites"]
                    if isinstance(s, dict) and str(s.get("id") or "").lower() in allowed
                ]
                result = {**result, "sites": filtered, "total": len(filtered)}
            return _ok(result)
        if isinstance(result, list):
            result = [
                s for s in result
                if isinstance(s, dict) and str(s.get("id") or "").lower() in allowed
            ]
        return _ok(sites=result, region=region)















    async def api_support_ask(request: Request) -> Response:
        """In-app AI support answer, scoped to the signed-in tenant."""
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        message = str(body.get("message") or "").strip()
        if not message:
            raise ApiError("message_required", status=400)
        if len(message) > 4000:
            raise ApiError("message_too_long", status=400)
        module = _mod("support_ai")
        answer = _fn(module, "answer_support_query")
        try:
            result = await run_in_threadpool(
                lambda: _call_worker(
                    answer, message,
                    user_id=user["id"],
                    user_email=str(user.get("email") or ""),
                    channel="app",
                    db_path=resolved_db,
                )
            )
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(f"support_failed:{exc}", status=502) from exc
        if isinstance(result, dict):
            reply = result.get("reply") or result.get("answer") or result.get("message") or ""
            category = result.get("category") or ""
            needs_human = _bool(result.get("needs_human"), False)
        else:
            reply, category, needs_human = result, "", False
        return _ok(reply=str(reply), category=str(category), needs_human=needs_human)

    async def api_support_email_webhook(request: Request) -> Response:
        """Inbound support email -> AI triage; 401 on a bad webhook secret."""
        payload = await _json_body(request)
        headers = dict(request.headers)
        secret = os.environ.get("SUPPORT_EMAIL_WEBHOOK_SECRET") or ""
        if secret:
            supplied = (
                headers.get("x-webhook-secret")
                or headers.get("x-support-webhook-secret")
                or headers.get("x-support-email-secret")
                or headers.get("x-webhook-token")
                or ""
            )
            auth = headers.get("authorization") or ""
            if not supplied and auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
            signature_present = any(
                key in headers
                for key in ("x-webhook-signature", "x-support-signature", "x-hub-signature-256")
            )
            if not signature_present and not (
                supplied and hmac.compare_digest(supplied, secret)
            ):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        module = _mod("support_ai")
        handler = _fn(module, "handle_inbound_email_webhook")
        try:
            result = await run_in_threadpool(
                lambda: _call_worker(handler, payload, headers, db_path=resolved_db)
            )
        except ApiError:
            raise
        except Exception as exc:
            message = str(exc).lower()
            if any(k in message for k in ("signature", "unauthor", "secret", "forbidden")):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            raise ApiError(f"support_email_webhook_failed:{exc}", status=400) from exc
        if isinstance(result, dict):
            error = str(result.get("error") or "").lower()
            if result.get("ok") is False and any(
                k in error for k in ("signature", "unauthor", "secret", "forbidden")
            ):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            return JSONResponse(_jsonable(result), status_code=200)
        return _ok(result=result)

    # ------------------------------------------------------------- watchlists
    async def api_list_watchlists(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        rows = db.list_watchlists(user["id"], db_path=resolved_db)
        limits = tier_limits(user, mode=resolved_mode)
        return _ok(
            watchlists=rows,
            count=len(rows),
            tier_limits=limits,
            speed_plan=_speed_plan(user, rows, mode=resolved_mode),
            accounts=[public_account(a) for a in db.list_accounts(user["id"], db_path=resolved_db)],
        )

    _DOMAIN_SHORTHAND = {
        "us": "www.vinted.com", "com": "www.vinted.com", "uk": "www.vinted.co.uk",
        "gb": "www.vinted.co.uk", "fr": "www.vinted.fr", "de": "www.vinted.de",
        "es": "www.vinted.es", "it": "www.vinted.it", "nl": "www.vinted.nl",
        "pl": "www.vinted.pl",
    }

    def _domain_is_supported(raw: Any) -> bool:
        value = str(raw or "").strip().lower()
        if not value:
            return True
        value = value.replace("https://", "").replace("http://", "").split("/", 1)[0]
        if value in config.VINTED_DOMAINS or value in _DOMAIN_SHORTHAND:
            return True
        bare = value[4:] if value.startswith("www.") else value
        return f"www.{bare}" in config.VINTED_DOMAINS

    def _validate_watchlist_input(body: dict[str, Any], user: dict[str, Any], *, existing: int = 0) -> dict[str, Any]:
        limits = tier_limits(user, mode=resolved_mode)
        data = dict(body)
        # Multi-site selector: 8 OSS sites + 3 paid sites (Vinted by default) + optional city/location.
        data["sites"] = _normalize_sites(data.get("sites"))
        if not _is_selfhost(resolved_mode) and str(limits.get("tier") or user.get("tier") or "free").strip().lower() == "free":
            blocked_sites = [s for s in data["sites"] if s in PAID_SITE_IDS]
            if blocked_sites:
                raise ApiError(
                    "paid_sites_require_pro_tier",
                    status=402,
                    extra={"sites": blocked_sites, "tier": "free", "upgrade": "pro"},
                )
        data["location"] = str(data.get("location") or "").strip()[:80]
        if not _domain_is_supported(data.get("domain")):
            raise ApiError("unsupported_domain", status=400, extra={"domains": list(config.VINTED_DOMAINS)})
        data["domain"] = config.normalize_domain(data.get("domain"))
        query = str(data.get("query") or "").strip()
        if not query:
            raise ApiError("query_required", status=400)
        if not data.get("name"):
            data["name"] = query[:60]
        max_price = _float(data.get("max_price"), 0)
        if max_price <= 0:
            raise ApiError("max_price_required", status=400)
        data["max_price"] = max_price
        if data.get("target_resale_price") in (None, ""):
            data["target_resale_price"] = None
        else:
            data["target_resale_price"] = _float(data.get("target_resale_price"), 0) or None
        grade = str(data.get("min_grade") or "B").upper()
        if grade not in ("A", "B", "C", "D", "F"):
            raise ApiError("invalid_min_grade", status=400)
        data["min_grade"] = grade
        mode_val = str(data.get("detection_mode") or "inherit").lower()
        allowed_det = ("inherit", "rules", "ai", "off", "agent", "credits", "in_house_credits", "byok", "programmatic", "programmatic_only")
        if mode_val not in allowed_det:
            raise ApiError("invalid_detection_mode", status=400)
        data["detection_mode"] = mode_val
        data["auto_photo_check"] = db.normalize_auto_photo_check(data.get("auto_photo_check"))
        min_poll = (
            int(config.SELFHOST_MIN_POLL_SEC)
            if _is_selfhost(resolved_mode)
            else int(limits["min_poll_sec"])
        )
        default_poll = max(min_poll, 60)
        raw_poll = data.get("poll_interval_sec")
        poll = default_poll if raw_poll in (None, "") else _int(raw_poll, default_poll)
        data["poll_interval_sec"] = max(min_poll, poll)
        # Tier 1 launch: plain-language grading, profit floor, paid comps query,
        # and a 2x share of the user's elastic RPM speed budget.
        data["grading_rubric"] = str(data.get("grading_rubric") or "").strip()[:2000]
        raw_min_profit = data.get("min_profit")
        if raw_min_profit in (None, ""):
            data["min_profit"] = None
        else:
            try:
                profit = float(raw_min_profit)
            except (TypeError, ValueError) as exc:
                raise ApiError("invalid_min_profit", status=400) from exc
            if not math.isfinite(profit):
                raise ApiError("invalid_min_profit", status=400)
            data["min_profit"] = profit
        data["ebay_query"] = str(data.get("ebay_query") or "").strip()[:200]
        data["priority"] = _bool(data.get("priority"), False)
        if _bool(data.get("autobuy_enabled"), False) and _is_selfhost(resolved_mode):
            raise ApiError("autobuy_unavailable_in_oss", status=403, extra={"upgrade": "cloud"})
        if _bool(data.get("autobuy_enabled"), False) and not limits["autobuy_allowed"]:
            raise ApiError(
                "autobuy_unavailable_in_oss", status=402,
                extra={"tier": limits["tier"], "upgrade": "pro"},
            )
        if existing >= limits["max_watchlists"]:
            raise ApiError(
                "watchlist_limit_reached", status=402,
                extra={"limit": limits["max_watchlists"], "tier": limits["tier"]},
            )
        if "currency" in data:
            raw_cur = str(data.get("currency") or "").strip()
            if raw_cur and not _fx.norm_code(raw_cur):
                raise ApiError("invalid_currency", status=400)
            data["currency"] = _fx.norm_code(raw_cur)
        return data

    def _default_snipe_currency(user: dict[str, Any], data: dict[str, Any]) -> str:
        """Currency a new snipe's max price is in, when the client did not say.

        The user's "Show prices in" currency; with "each listing's own currency",
        the snipe's marketplace currency if all its sites share one; else '' (each
        listing's own currency, the pre-currency behaviour)."""
        try:
            prefs = _det().load_user_prefs(user["id"], db_path=resolved_db)
        except Exception:
            prefs = {}
        shown = _fx.user_display_currency(prefs)
        if shown:
            return shown
        sites = data.get("sites") or [data.get("site") or "vinted"]
        curs = {
            _fx.site_currency(s, data.get("domain") if s == "vinted" else "", data.get("location") or "")
            for s in sites
        }
        return curs.pop() if len(curs) == 1 else ""

    async def api_create_watchlist(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        existing = len(db.list_watchlists(user["id"], db_path=resolved_db))
        data = _validate_watchlist_input(body, user, existing=existing)
        if "currency" not in body:
            data["currency"] = _default_snipe_currency(user, data)
        wl = db.create_watchlist(user["id"], data, db_path=resolved_db)
        db.log_audit(user["id"], "watchlist.create", wl["id"], {"query": wl["query"]}, db_path=resolved_db)
        return _ok(watchlist=wl, status=201)

    async def api_update_watchlist(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        wid = request.path_params["watchlist_id"]
        current = db.get_watchlist(user["id"], wid, db_path=resolved_db)
        if not current:
            raise ApiError("watchlist_not_found", status=404)
        body = await _json_body(request)
        merged = {**current, **body}
        if _is_selfhost(resolved_mode) and "autobuy_enabled" not in body:
            # A snipe saved before the free build dropped autobuy: editing it switches it off.
            merged["autobuy_enabled"] = False
        data = _validate_watchlist_input(merged, user, existing=0)
        patch = {k: data[k] for k in data if k in {
            "name", "domain", "query", "brand", "size", "max_price", "min_price",
            "target_resale_price", "min_grade", "detection_mode", "autobuy_enabled",
            "account_id", "dry_run", "poll_interval_sec", "enabled",
            "grading_rubric", "min_profit", "ebay_query", "priority",
            "sites", "location", "currency", "auto_photo_check",
        }}
        if "exclude_keywords" in body:
            patch["exclude_keywords"] = body.get("exclude_keywords") or []
        if "must_include" in body:
            patch["must_include"] = body.get("must_include") or []
        if "enabled" in body:
            patch["enabled"] = _bool(body.get("enabled"))
        wl = db.update_watchlist(user["id"], wid, patch, db_path=resolved_db)
        db.log_audit(user["id"], "watchlist.update", wid, {"keys": sorted(patch)}, db_path=resolved_db)
        return _ok(watchlist=wl)

    async def api_delete_watchlist(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        wid = request.path_params["watchlist_id"]
        deleted = db.delete_watchlist(user["id"], wid, db_path=resolved_db)
        if not deleted:
            raise ApiError("watchlist_not_found", status=404)
        db.log_audit(user["id"], "watchlist.delete", wid, {}, db_path=resolved_db)
        return _ok(deleted=True, id=wid)

    async def api_scan_watchlist(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        wid = request.path_params["watchlist_id"]
        wl = db.get_watchlist(user["id"], wid, db_path=resolved_db)
        if not wl:
            raise ApiError("watchlist_not_found", status=404)
        monitor = _mod("monitor")
        scan = _fn(monitor, "scan_watchlist")
        try:
            result = await run_in_threadpool(
                lambda: _call_scan(scan, user["id"], wid, resolved_db)
            )
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(f"scan_failed:{exc}", status=502) from exc
        db.log_audit(user["id"], "watchlist.scan", wid, {"query": wl["query"]}, db_path=resolved_db)
        return _ok(scan=_jsonable(result))

    # ------------------------------------------------------------- deals
    def _with_snipe_max_price(user_id: str, deals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Add ``watchlist_max_price`` (the snipe's max price, or None) to each deal.

        The deal cards compare the asking price with it ("Saves $X vs your max $Y")."""
        if not deals:
            return deals
        try:
            snipes = db.list_watchlists(user_id, db_path=resolved_db)
            caps = {str(w.get("id")): w.get("max_price") for w in snipes}
            cap_curs = {str(w.get("id")): _fx.norm_code(w.get("currency")) for w in snipes}
        except Exception:
            caps, cap_curs = {}, {}
        out = []
        for d in deals:
            cap = caps.get(str(d.get("watchlist_id") or ""))
            try:
                cap = float(cap) if cap is not None and float(cap) > 0 else None
            except (TypeError, ValueError):
                cap = None
            # watchlist_currency '' = legacy snipe: its max is read in the deal's own currency.
            out.append({**d, "watchlist_max_price": cap,
                        "watchlist_currency": cap_curs.get(str(d.get("watchlist_id") or ""), "")})
        return out

    async def api_list_deals(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        qp = request.query_params
        deals = db.list_deals(
            user["id"],
            status=(qp.get("status") or None),
            min_grade=(qp.get("min_grade") or None),
            watchlist_id=(qp.get("watchlist_id") or None),
            limit=max(1, min(300, _int(qp.get("limit"), 60))),
            db_path=resolved_db,
        )
        deals = _with_snipe_max_price(user["id"], deals)
        return _ok(deals=deals, count=len(deals))

    async def api_get_deal(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        deal = db.get_deal(user["id"], request.path_params["deal_id"], db_path=resolved_db)
        if not deal:
            raise ApiError("deal_not_found", status=404)
        watchlist = db.get_watchlist(user["id"], deal["watchlist_id"], db_path=resolved_db) if deal.get("watchlist_id") else None
        deal = _with_snipe_max_price(user["id"], [deal])[0]
        return _ok(deal=deal, watchlist=watchlist)

    async def api_evaluate_deal(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        deal = db.get_deal(user["id"], request.path_params["deal_id"], db_path=resolved_db)
        if not deal:
            raise ApiError("deal_not_found", status=404)
        limits = tier_limits(user, mode=resolved_mode)
        if str(user.get("ai_mode") or "agent") == "programmatic" and limits["tier"] == "free":
            raise ApiError("ai_mode_programmatic_has_no_llm", status=409)
        watchlist = db.get_watchlist(user["id"], deal["watchlist_id"], db_path=resolved_db) if deal.get("watchlist_id") else None
        detector = _mod("detector")
        evaluate = _fn(detector, "evaluate_deal_stage2")
        try:
            verdict = await run_in_threadpool(
                lambda: _call_evaluate(evaluate, user["id"], deal, watchlist, resolved_db)
            )
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(f"evaluation_failed:{exc}", status=502) from exc
        fresh = db.get_deal(user["id"], deal["id"], db_path=resolved_db)
        db.log_audit(user["id"], "deal.evaluate", deal["id"], {"status": deal.get("stage2_status")}, db_path=resolved_db)
        return _ok(deal=fresh or deal, verdict=_jsonable(verdict))



    def _pick_account(user_id: str, account_id: str | None, deal: dict[str, Any]) -> dict[str, Any]:
        if account_id:
            acct = db.get_account(user_id, account_id, include_cookies=True, db_path=resolved_db)
            if not acct:
                raise ApiError("account_not_found", status=404)
            return acct
        wl = db.get_watchlist(user_id, deal["watchlist_id"], db_path=resolved_db) if deal.get("watchlist_id") else None
        if wl and wl.get("account_id"):
            acct = db.get_account(user_id, wl["account_id"], include_cookies=True, db_path=resolved_db)
            if acct:
                return acct
        accts = db.list_accounts(user_id, include_cookies=True, db_path=resolved_db)
        live = [a for a in accts if a.get("status") == "active"] or accts
        if not live:
            raise ApiError("no_vinted_account_connected", status=409)
        return live[0]

    def _effective_dry_run(user: dict[str, Any], account: dict[str, Any], body: dict[str, Any]) -> bool:
        if body.get("dry_run") is not None:
            return _bool(body.get("dry_run"))
        if body.get("live") is True:
            return False
        return bool(user.get("dry_run_global", True)) or bool(account.get("dry_run", True))

    async def _oss_cloud_only_notice(request: Request) -> Response:
        return JSONResponse(
            {
                "ok": False,
                "error": "oss_feature_disabled",
                "message": (
                    "Vinted Autobuy, eBay automation, and cloud billing are Atlas Cloud "
                    "features and are intentionally excluded from the Atlas OSS distribution."
                ),
            },
            status_code=501,
        )


    async def api_dismiss_deal(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        deal = db.get_deal(user["id"], request.path_params["deal_id"], db_path=resolved_db)
        if not deal:
            raise ApiError("deal_not_found", status=404)
        updated = db.update_deal(user["id"], deal["id"], {"status": "dismissed"}, db_path=resolved_db)
        db.log_audit(user["id"], "deal.dismiss", deal["id"], {}, db_path=resolved_db)
        return _ok(deal=updated)

    # ------------------------------------------------------------- accounts
    async def api_list_accounts(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        accts = db.list_accounts(user["id"], db_path=resolved_db)
        out = []
        for a in accts:
            stats = db.get_spend_stats(a["id"], include_dry_run=False, db_path=resolved_db)
            stats_all = db.get_spend_stats(a["id"], include_dry_run=True, db_path=resolved_db)
            row = public_account(a, stats)
            row["spend_stats_all"] = stats_all
            cap = _float(a.get("daily_spend_cap"), 0)
            row["spend_cap_pct"] = round(min(100.0, (stats["spent_24h"] / cap) * 100), 1) if cap > 0 else 0.0
            out.append(row)
        return _ok(accounts=out, count=len(out))

    def _parse_cookies(raw: Any) -> dict[str, str]:
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items()}
        text: Any = raw
        if not isinstance(raw, (list, tuple)):
            text = str(raw or "").strip()
        if not text:
            raise ApiError("cookies_required", status=400)
        accounts = _mod("accounts")
        parse = _fn(accounts, "parse_cookies_input")
        try:
            parsed = parse(text)
        except Exception as exc:
            raise ApiError(f"could_not_parse_cookies: {exc}", status=400) from exc
        if isinstance(parsed, tuple):
            parsed = next((p for p in parsed if isinstance(p, dict)), {})
        if not isinstance(parsed, dict) or not parsed:
            raise ApiError("could_not_parse_cookies", status=400)
        return {str(k): str(v) for k, v in parsed.items()}

    async def api_create_account(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        cookies = _parse_cookies(body.get("cookies_raw") or body.get("cookies"))
        acct = db.create_account(
            user["id"],
            str(body.get("label") or "Vinted Account"),
            domain=config.normalize_domain(body.get("domain")),
            cookies=cookies,
            proxy_url=str(body.get("proxy_url") or ""),
            daily_spend_cap=_float(body.get("daily_spend_cap"), 100.0),
            max_buys_per_hour=_int(body.get("max_buys_per_hour"), 3),
            dry_run=_bool(body.get("dry_run"), True),
            db_path=resolved_db,
        )
        db.log_audit(user["id"], "account.create", acct["id"], {"domain": acct["domain"], "cookies": len(cookies)}, db_path=resolved_db)
        fresh = db.get_account(user["id"], acct["id"], include_cookies=True, db_path=resolved_db) or acct
        return _ok(account=public_account(fresh), status=201)

    async def api_update_account(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        aid = request.path_params["account_id"]
        existing = db.get_account(user["id"], aid, db_path=resolved_db)
        if not existing:
            raise ApiError("account_not_found", status=404)
        body = await _json_body(request)
        patch: dict[str, Any] = {}
        for key in ("label", "proxy_url", "status"):
            if key in body:
                patch[key] = str(body.get(key) or "")
        if "domain" in body:
            if not _domain_is_supported(body.get("domain")):
                raise ApiError("unsupported_domain", status=400, extra={"domains": list(config.VINTED_DOMAINS)})
            patch["domain"] = config.normalize_domain(body.get("domain"))
        if "daily_spend_cap" in body:
            patch["daily_spend_cap"] = _float(body.get("daily_spend_cap"), 100.0)
        if "max_buys_per_hour" in body:
            patch["max_buys_per_hour"] = max(1, _int(body.get("max_buys_per_hour"), 3))
        if "dry_run" in body:
            patch["dry_run"] = _bool(body.get("dry_run"), True)
        if body.get("cookies_raw") or body.get("cookies"):
            patch["cookies"] = _parse_cookies(body.get("cookies_raw") or body.get("cookies"))
        acct = db.update_account(user["id"], aid, patch, db_path=resolved_db)
        db.log_audit(user["id"], "account.update", aid, {"keys": sorted(patch)}, db_path=resolved_db)
        fresh = db.get_account(user["id"], aid, include_cookies=True, db_path=resolved_db)
        return _ok(account=public_account(fresh or acct or existing))

    async def api_delete_account(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        aid = request.path_params["account_id"]
        deleted = db.delete_account(user["id"], aid, db_path=resolved_db)
        if not deleted:
            raise ApiError("account_not_found", status=404)
        db.log_audit(user["id"], "account.delete", aid, {}, db_path=resolved_db)
        return _ok(deleted=True, id=aid)

    async def api_account_health(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        aid = request.path_params["account_id"]
        acct = db.get_account(user["id"], aid, db_path=resolved_db)
        if not acct:
            raise ApiError("account_not_found", status=404)
        accounts_mod = _mod("accounts")
        check = _fn(accounts_mod, "check_account_health")
        try:
            result = await run_in_threadpool(lambda: check(user["id"], aid, db_path=resolved_db))
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(f"health_check_failed:{exc}", status=502) from exc
        db.log_audit(user["id"], "account.health", aid, {"result": _jsonable(result)}, db_path=resolved_db)
        fresh = db.get_account(user["id"], aid, include_cookies=True, db_path=resolved_db) or acct
        return _ok(health=_jsonable(result), account=public_account(fresh))

    # ------------------------------------------------------------- locks / audit / holds
    async def api_locks(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        limit = max(1, min(200, _int(request.query_params.get("limit"), 60)))
        return _ok(locks=db.list_buy_locks(user["id"], limit=limit, db_path=resolved_db))

    async def api_audit(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        limit = max(1, min(300, _int(request.query_params.get("limit"), 80)))
        return _ok(audit=db.list_audit(user["id"], limit=limit, db_path=resolved_db))

    async def api_holds(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        limit = max(1, min(100, _int(request.query_params.get("limit"), 25)))
        rows: list[dict[str, Any]] = []
        try:
            with db.connect(resolved_db) as conn:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM holds WHERE user_id=? ORDER BY held_at DESC LIMIT ?",
                        (user["id"], limit),
                    ).fetchall()
                ]
        except Exception:
            rows = []
        latest = db.get_latest_hold(user["id"], db_path=resolved_db)
        return _ok(holds=rows, latest=latest, count=len(rows))


    # ------------------------------------------------------------- opencode / mcp
    def _opencode_config(mcp_url: str, mcp_token: str, mode_val: str) -> dict[str, Any]:
        # ``build_opencode_config`` speaks transport modes (remote|stdio), not
        # deployment modes (selfhost|hosted) — always ship the remote config.
        try:
            from vinted_platform.opencode_kit.generate_config import build_opencode_config

            cfg = build_opencode_config(mcp_url, mcp_token, "remote")
            if isinstance(cfg, dict):
                return _jsonable(cfg)
        except Exception:
            pass
        return {
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                "vinted": {
                    "type": "remote",
                    "url": mcp_url,
                    "enabled": True,
                    "headers": {"Authorization": f"Bearer {mcp_token}"},
                }
            },
        }

    async def api_opencode_config(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        base = _base_url(request)
        mcp_url = f"{base}/mcp"
        cfg = _opencode_config(mcp_url, user.get("mcp_token", ""), resolved_mode)
        return _ok(
            mcp_url=mcp_url,
            mcp_token=user.get("mcp_token", ""),
            mcp_token_masked=_mask(user.get("mcp_token", "")),
            mode=resolved_mode,
            opencode_config=cfg,
            config_json=json.dumps(cfg, indent=2),
        )


    # ------------------------------------------------------------- health / events
    async def api_health(request: Request) -> Response:
        db_ok = True
        try:
            with db.connect(resolved_db) as conn:
                conn.execute("SELECT 1").fetchone()
        except Exception:
            db_ok = False
        return JSONResponse({
            "ok": db_ok,
            "mode": resolved_mode,
            "db_ok": db_ok,
            "domains": list(config.VINTED_DOMAINS.keys()),
            "version": __version__,
            "ts": time.time(),
        })

    # ------------------------------------------------------------- support logs
    LOG_HOST_ONLY_KEYS = ("traceback", "process")

    def _log_scope(user: dict[str, Any]) -> dict[str, Any]:
        """What this user may read: their own rows; host rows only in the self-host build."""
        return {"include_host": _is_selfhost(resolved_mode)}

    def _public_event(ev: dict[str, Any]) -> dict[str, Any]:
        if _is_selfhost(resolved_mode):
            return ev
        out = {k: v for k, v in ev.items() if k not in LOG_HOST_ONLY_KEYS}
        if isinstance(out.get("details"), dict):
            out["details"] = {k: v for k, v in out["details"].items() if k not in LOG_HOST_ONLY_KEYS}
        return out

    def _log_sites_and_snipes(uid: str) -> tuple[list[str], list[dict[str, Any]], dict[str, Any]]:
        prefs = _det().load_user_prefs(uid, db_path=resolved_db)
        wls = db.list_watchlists(uid, db_path=resolved_db)
        sites: list[str] = []
        for s_id in [*(prefs.get("enabled_sites") or []), *[x for w in wls for x in (w.get("sites") or [w.get("site")])]]:
            k = str(s_id or "").strip().lower()
            if k and k not in sites:
                sites.append(k)
        snipes = [{"id": w["id"], "name": w.get("name") or w.get("query") or "", "enabled": bool(w.get("enabled"))} for w in wls]
        return sites, snipes, prefs

    async def api_logs(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        qp = request.query_params
        sl = _mod("support_log")
        uid = user["id"]
        scope = _log_scope(user)

        def _load() -> dict[str, Any]:
            sites, snipes, _prefs = _log_sites_and_snipes(uid)
            events = sl.list_events(
                uid,
                include_host=scope["include_host"],
                source=str(qp.get("source") or "")[:24],
                site=str(qp.get("site") or "")[:24],
                snipe_id=str(qp.get("snipe") or "")[:40],
                level=str(qp.get("level") or "")[:8],
                since_id=_int(qp.get("since"), 0),
                before_id=_int(qp.get("before"), 0),
                after_ts=_float(qp.get("after"), 0.0),
                q=str(qp.get("q") or "")[:80],
                limit=max(1, min(500, _int(qp.get("limit"), 200))),
                db_path=resolved_db,
            )
            health = sl.site_health(uid, include_host=scope["include_host"], db_path=resolved_db, sites=sites)
            return {
                "events": [_public_event(e) for e in events],
                "latest_id": max([int(e.get("id") or 0) for e in events] or [_int(qp.get("since"), 0)]),
                "health": health,
                "sites": sites,
                "snipes": snipes,
                "autocheck": _autocheck_state(uid),
            }

        return _ok(**_jsonable(await run_in_threadpool(_load)))

    async def api_logs_bundle(request: Request) -> Response:
        """Everything support needs, as one plain-text block (redacted)."""
        user = get_current_user(request)
        assert user is not None
        sl = _mod("support_log")
        uid = user["id"]
        scope = _log_scope(user)
        n = max(10, min(400, _int(request.query_params.get("lines"), 80)))

        def _build() -> dict[str, Any]:
            det = _det()
            sites, snipes, prefs = _log_sites_and_snipes(uid)
            events = [_public_event(e) for e in sl.list_events(uid, include_host=scope["include_host"], limit=n, db_path=resolved_db)]
            if not _is_selfhost(resolved_mode):
                for e in events:
                    if isinstance(e.get("details"), dict):
                        e["details"].pop("traceback", None)
            health = sl.site_health(uid, include_host=scope["include_host"], db_path=resolved_db, sites=sites)
            fresh_user = db.get_user(uid, db_path=resolved_db) or user
            try:
                ai_provider = str(det.public_ai_model(det.resolve_ai_model(fresh_user, prefs, db_path=resolved_db)).get("provider") or "")
            except Exception:
                ai_provider = str(prefs.get("ai_provider") or "")
            proxies = [ln for ln in str(prefs.get("proxy_list") or "").splitlines() if ln.strip()]
            with contextlib.suppress(Exception):
                proxies += [a for a in db.list_accounts(uid, db_path=resolved_db) if str(a.get("proxy_url") or "").strip()]
            text = sl.support_bundle(
                version=str(__version__),
                build="free self-host" if _is_selfhost(resolved_mode) else "hosted",
                mode=resolved_mode,
                enabled_sites=sites,
                health=health,
                snipe_count=len(snipes),
                ai_provider=ai_provider,
                proxy_count=len(proxies),
                events=events,
                autocheck=_autocheck_state(uid),
            )
            return {"text": text, "discord": sl.discord_block(text), "lines": len(events)}

        return _ok(**await run_in_threadpool(_build))

    async def api_autocheck(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        return _ok(autocheck=_autocheck_state(user["id"]))

    async def api_autocheck_resume(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        await run_in_threadpool(lambda: _mod("autocheck").resume(user["id"], why="resumed by you", db_path=resolved_db))
        return _ok(autocheck=_autocheck_state(user["id"]))

    async def api_events(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        uid = user["id"]
        interval = max(2.0, _float(os.environ.get("VINTED_SSE_INTERVAL"), 6.0))
        keepalive_sec = _float(os.environ.get("VINTED_SSE_KEEPALIVE_SEC"), 15.0)

        def snapshot() -> dict[str, Any]:
            get_user_fn = getattr(db, "get_user_by_id", db.get_user)
            fresh_user = get_user_fn(uid, db_path=resolved_db) or user
            deals = db.list_deals(uid, limit=40, db_path=resolved_db)
            counts: dict[str, int] = {}
            for d in deals:
                counts[d.get("status") or "new"] = counts.get(d.get("status") or "new", 0) + 1
            slim = [
                {
                    "id": d["id"],
                    "item_id": d["item_id"],
                    "title": d["title"],
                    "price": d["price"],
                    "currency": d.get("currency"),
                    "estimated_total": d.get("estimated_total"),
                    "stage1_grade": d.get("stage1_grade"),
                    "stage2_status": d.get("stage2_status"),
                    "status": d.get("status"),
                    "photo_url": d.get("photo_url"),
                    "url": d.get("url"),
                    "watchlist_id": d.get("watchlist_id"),
                    "updated_at": d.get("updated_at"),
                }
                for d in deals[:40]
            ]
            pending_approvals_count = 0
            return {
                "type": "tick",
                "ts": time.time(),
                "counts": counts,
                "total": len(deals),
                "deals": slim,
                "active_now": _is_active_now(fresh_user)[0],
                "dry_run_global": bool(fresh_user.get("dry_run_global", True)),
                "pending_approvals_count": pending_approvals_count,
            }

        async def gen():
            yield "retry: 5000\n\n"
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = await run_in_threadpool(snapshot)
                        yield f"data: {json.dumps(_jsonable(payload))}\n\n"
                    except Exception:
                        yield "event: error\ndata: {\"type\":\"error\"}\n\n"
                    try:
                        if keepalive_sec > 0 and interval > keepalive_sec:
                            remaining = interval
                            while remaining > 0:
                                step = min(remaining, keepalive_sec)
                                await asyncio.sleep(step)
                                remaining -= step
                                if await request.is_disconnected():
                                    return
                                if remaining > 0:
                                    yield ": keepalive\n\n"
                        else:
                            await asyncio.sleep(interval)
                    except asyncio.CancelledError:
                        break
            except asyncio.CancelledError:
                return
            finally:
                with contextlib.suppress(Exception):
                    yield "event: bye\ndata: {}\n\n"

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )


    # ------------------------------------------------------------- starter presets
    async def api_starter_presets(request: Request) -> Response:
        presets = [public_preset(p) for p in STARTER_PRESETS]
        return _ok(presets=presets, count=len(presets), default_fee_pct=round(config.EBAY_FEE_PCT * 100, 2))

    async def api_apply_starter_presets(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        wanted = body.get("ids")
        ids = [str(x) for x in wanted] if isinstance(wanted, list) and wanted else [p["id"] for p in STARTER_PRESETS]
        overrides = body.get("overrides") if isinstance(body.get("overrides"), dict) else {}
        existing_wls = db.list_watchlists(user["id"], db_path=resolved_db)
        existing_queries = {str(w.get("query") or "").strip().lower() for w in existing_wls}
        created: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        by_id = {p["id"]: p for p in STARTER_PRESETS}
        for pid in ids:
            preset = by_id.get(pid)
            if not preset:
                skipped.append({"id": pid, "reason": "unknown_preset"})
                continue
            ov = overrides.get(pid) if isinstance(overrides.get(pid), dict) else {}
            for query in preset["queries"]:
                if query.lower() in existing_queries:
                    skipped.append({"id": pid, "query": query, "reason": "already_exists"})
                    continue
                payload = {
                    "query": query,
                    "name": preset["name"] if len(preset["queries"]) == 1 else f"{preset['name']} · {query.title()}",
                    "sites": list(preset["sites"]),
                    "max_price": _float(ov.get("max_price"), preset["max_price"]),
                    "min_price": preset["min_price"],
                    "target_resale_price": _float(ov.get("target_resale_price"), preset["target_resale_price"]),
                    "min_profit": _float(ov.get("min_profit"), preset["min_profit"]),
                    "poll_interval_sec": _int(ov.get("poll_interval_sec"), preset["poll_interval_sec"]),
                    "min_grade": "B",
                    "grading_rubric": preset["grading_rubric"],
                    "exclude_keywords": list(preset["exclude_keywords"]),
                    "dry_run": True,
                }
                try:
                    data = _validate_watchlist_input(payload, user, existing=len(existing_wls) + len(created))
                    data["min_price"] = preset["min_price"]
                    # Preset prices are US dollars: other listings are converted before comparing.
                    data["currency"] = str(preset.get("currency") or "USD")
                    data["exclude_keywords"] = list(preset["exclude_keywords"])
                except ApiError as exc:
                    skipped.append({"id": pid, "query": query, "reason": exc.message})
                    continue
                wl = db.create_watchlist(user["id"], data, db_path=resolved_db)
                existing_queries.add(query.lower())
                created.append(wl)
        if created:
            db.log_audit(user["id"], "starter_presets.apply", user["id"], {"ids": ids, "created": len(created)}, db_path=resolved_db)
        return _ok(created=created, skipped=skipped, count=len(created))

    # ------------------------------------------------------------- AI model & keys
    def _det():
        return _mod("detector")

    def _ai_bundle(user: dict[str, Any]) -> dict[str, Any]:
        det = _det()
        prefs = det.load_user_prefs(user["id"], db_path=resolved_db)
        resolved = det.resolve_ai_model(user, prefs, db_path=resolved_db)
        shown_prefs = dict(prefs)
        eff_provider = getattr(det, "effective_ai_provider", None)
        if callable(eff_provider):
            shown_prefs["ai_provider"] = eff_provider(user, prefs, db_path=resolved_db)
        own_key = str(user.get("byok_api_key") or "")
        own_key = "" if own_key.startswith("atl_ai_") else own_key
        try:
            aic = _mod("atlas_ai_client")
            atlas_key = aic.user_key(user, resolved_db)
            atlas_hint = aic.key_hint(atlas_key)
        except Exception:  # noqa: BLE001
            atlas_key, atlas_hint = "", ""
        return {
            "prefs": public_prefs(shown_prefs),
            "effective": det.public_ai_model(resolved),
            # Atlas AI is managed: the gateway picks the model, so the UI hides model/base URL.
            "providers": [{"id": k, **v, "managed": k == "atlas"} for k, v in det.AI_PROVIDERS.items()],
            "models": det.AI_MODEL_CATALOG,
            "byok_model": user.get("byok_model") or "",
            "byok_base_url": user.get("byok_base_url") or "",
            # Own (bring-your-own) key; the Atlas AI key is a separate slot, shown only as a hint.
            "has_key": bool(own_key),
            "key_masked": _mask(own_key) if own_key else "",
            "atlas_has_key": bool(atlas_key),
            "atlas_key_hint": atlas_hint,
            "fx": _fx_bundle(),
            "autocheck": _autocheck_state(user["id"]),
        }

    def _autocheck_state(uid: str) -> dict[str, Any]:
        try:
            st = _mod("autocheck").get_state(uid, db_path=resolved_db)
        except Exception:
            return {}
        return {k: st.get(k) for k in ("enabled", "cap", "check_all", "used", "remaining", "paused_reason", "paused_message", "retry_at", "queued")}

    def _fx_bundle() -> dict[str, Any]:
        """Exchange rates + the choices Settings offers. Never waits on the network."""
        rates = _fx.get_rates(resolved_db)
        return {
            **rates,
            "display_currencies": list(_fx.DISPLAY_CURRENCIES),
            "ebay_marketplaces": _fx.ebay_marketplace_options(),
        }

    async def api_fx(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        return _ok(fx=_fx_bundle())

    async def api_ai_settings(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        return _ok(**_ai_bundle(user))

    def _apply_pref_patch(user: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        det = _det()
        patch: dict[str, Any] = {}
        if "ai_provider" in body:
            prov = str(body.get("ai_provider") or "").strip().lower()
            if prov not in det.AI_PROVIDERS:
                raise ApiError("invalid_ai_provider", status=400)
            patch["ai_provider"] = prov
        if "resale_fee_pct" in body:
            patch["resale_fee_pct"] = max(0.0, min(40.0, _float(body.get("resale_fee_pct"), 13.25)))
        if "min_net_profit" in body:
            patch["min_net_profit"] = max(0.0, _float(body.get("min_net_profit"), 40.0))
        if "currency" in body:
            cur = _fx.norm_code(body.get("currency"))
            patch["currency"] = cur if cur in _fx.DISPLAY_CURRENCIES else "USD"
        if "display_currency" in body:
            # '' = each listing's own currency; else convert every price to this one.
            cur = _fx.norm_code(body.get("display_currency"))
            patch["display_currency"] = cur if cur in _fx.DISPLAY_CURRENCIES else ""
            if patch["display_currency"]:
                patch["currency"] = patch["display_currency"]
        if "ebay_marketplace" in body:
            # '' = follow each listing's country; else one eBay site for every comp.
            patch["ebay_marketplace"] = _fx.normalize_ebay_host(body.get("ebay_marketplace"))
        if "enabled_sites" in body:
            patch["enabled_sites"] = _normalize_sites(body.get("enabled_sites")) if body.get("enabled_sites") else []
        if "default_poll_sec" in body:
            patch["default_poll_sec"] = max(10, min(3600, _int(body.get("default_poll_sec"), 60)))
        if "proxy_list" in body:
            raw = str(body.get("proxy_list") or "")
            if "•" not in raw:
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
                if _is_selfhost(resolved_mode) and (len(lines) > 500 or any(
                    not _mod("monitor").valid_scan_proxy(line) for line in lines
                )):
                    raise ApiError("invalid_proxy_list", status=400)
                patch["proxy_list"] = "\n".join(lines)
        if "telegram_chat_id" in body:
            patch["telegram_chat_id"] = str(body.get("telegram_chat_id") or "").strip()[:64]
        if "auto_photo_check" in body:
            patch["auto_photo_check"] = _bool(body.get("auto_photo_check"), False)
        if "auto_photo_check_cap" in body:
            patch["auto_photo_check_cap"] = max(1, min(1000, _int(body.get("auto_photo_check_cap"), 50)))
        if "auto_photo_check_all" in body:
            patch["auto_photo_check_all"] = _bool(body.get("auto_photo_check_all"), False)
        if "telegram_bot_token" in body:
            tok = str(body.get("telegram_bot_token") or "").strip()
            if "•" not in tok:
                patch["telegram_bot_token"] = tok[:200]
        if patch:
            det.save_user_prefs(user["id"], patch, db_path=resolved_db)
        return patch

    async def api_ai_test(request: Request) -> Response:
        """Tiny round-trip against the chosen model (unsaved form values allowed)."""
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        det = _det()
        prefs = det.load_user_prefs(user["id"], db_path=resolved_db)
        trial = dict(user)
        if body.get("ai_provider"):
            prefs = {**prefs, "ai_provider": str(body["ai_provider"]).strip().lower()}
        for src, dst in (("ai_model", "byok_model"), ("ai_base_url", "byok_base_url"), ("ai_api_key", "byok_api_key")):
            val = str(body.get(src) or "").strip()
            if val and "•" not in val and "…" not in val:
                if dst == "byok_api_key" and val.startswith("atl_ai_"):
                    dst = "atlas_ai_key"  # tests the pasted Atlas AI key, not the saved own key
                trial[dst] = val
        resolved = det.resolve_ai_model(trial, prefs, db_path=resolved_db)
        if not resolved.get("configured"):
            return _ok(ok=False, error="no_api_key", effective=det.public_ai_model(resolved))
        started = time.monotonic()
        if resolved.get("provider") == "atlas":
            # Free check against the gateway balance endpoint: never spends a credit.
            aic = _mod("atlas_ai_client")
            try:
                bal = await run_in_threadpool(lambda: aic.check_key(resolved["api_key"]))
            except aic.AtlasAIError as exc:
                _support_log(user["id"], "warn", "atlas_ai", f"Atlas AI test failed: {exc.atlas_code}",
                             details={"error": exc.atlas_code, "status": exc.status, "detail": str(exc.detail or "")[:300]})
                return _ok(ok=False, error=exc.atlas_code, detail=exc.friendly, effective=det.public_ai_model(resolved))
            return _ok(ok=True, reply="OK", balance=_int(bal.get("balance"), 0),
                       latency_ms=int((time.monotonic() - started) * 1000), effective=det.public_ai_model(resolved))
        try:
            reply = await run_in_threadpool(
                lambda: det.default_llm_caller(
                    [{"role": "user", "content": "Reply with the single word OK."}],
                    resolved["model"], resolved["base_url"], resolved["api_key"], timeout=20.0,
                )
            )
        except Exception as exc:
            _support_log(user["id"], "warn", "photo_check", f"AI model test failed: {type(exc).__name__}",
                         details={"error_type": type(exc).__name__, "error": str(exc)[:300], "provider": resolved.get("provider"),
                                  "base_url": resolved.get("base_url")})
            return _ok(ok=False, error=f"connection_failed:{type(exc).__name__}", detail=str(exc)[:160],
                       effective=det.public_ai_model(resolved))
        return _ok(ok=True, reply=str(reply)[:80], latency_ms=int((time.monotonic() - started) * 1000),
                   effective=det.public_ai_model(resolved))

    async def api_discord_test(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        url = str(body.get("url") or user.get("discord_webhook") or "").strip()
        if not url.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/",
                               "https://canary.discord.com/api/webhooks/", "https://ptb.discord.com/api/webhooks/")):
            raise ApiError("invalid_discord_webhook", status=400)
        payload = json.dumps({
            "username": "Atlas",
            "embeds": [{
                "title": "Atlas alerts connected",
                "description": "Test alert from your Atlas deal radar. Real Grade A/B drops will land here.",
                "color": 0x3EE07A,
            }],
        }).encode("utf-8")

        def _post() -> int:
            import urllib.request

            req = urllib.request.Request(url, data=payload, method="POST",
                                         headers={"content-type": "application/json", "user-agent": "atlas-platform/1.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - validated https discord host
                return int(resp.status)

        try:
            status = await run_in_threadpool(_post)
        except Exception as exc:
            return _ok(ok=False, error=f"discord_failed:{type(exc).__name__}")
        return _ok(ok=200 <= status < 300, status_code=status)

    async def api_mcp_local_config(request: Request) -> Response:
        """Copy-paste MCP configs for Claude Code, Cursor, OpenCode, Grok and Gemini."""
        user = get_current_user(request)
        assert user is not None
        base = _base_url(request)
        mcp_url = f"{base}/mcp"
        token = str(user.get("mcp_token") or "")
        if getattr(sys, "frozen", False):
            project_dir = str(Path(sys.executable).resolve().parent)  # packaged app: the folder Atlas sits in
        else:
            project_dir = str(Path(__file__).resolve().parent.parent)
        stdio = {
            "command": sys.executable or "python3",
            "args": ["-m", "vinted_platform.mcp_server"],
            "cwd": project_dir,
            "env": {"VINTED_DB_PATH": str(resolved_db)},
        }
        remote_headers = {"Authorization": f"Bearer {token}"}
        configs = {
            "claude_code": {"mcpServers": {"atlas": {"type": "stdio", **stdio}}},
            "cursor": {"mcpServers": {"atlas": stdio}},
            "opencode": {
                "$schema": "https://opencode.ai/config.json",
                "mcp": {"atlas": {"type": "local", "command": [stdio["command"], *stdio["args"]],
                                  "enabled": True, "environment": stdio["env"]}},
            },
            "grok": {"mcpServers": {"atlas": {"url": mcp_url, "headers": remote_headers}}},
            "gemini": {"mcpServers": {"atlas": {"httpUrl": mcp_url, "headers": remote_headers}}},
        }
        return _ok(
            mcp_url=mcp_url,
            mcp_token_masked=_mask(token),
            mode=resolved_mode,
            configs=configs,
            claude_code_cli="claude mcp add atlas -- "
            + (f'"{stdio["command"]}"' if " " in str(stdio["command"]) else str(stdio["command"]))
            + " -m vinted_platform.mcp_server",
        )

    # ------------------------------------------------------------- Atlas AI (client side, ships everywhere)
    def _atlas_ai_raise(exc: Exception) -> None:
        code = str(getattr(exc, "atlas_code", "") or "atlas_ai_unreachable")
        status = _int(getattr(exc, "status", 0), 0)
        if code in ("atlas_ai_unreachable",) or status < 400 or status >= 600:
            status = 502
        if code == "atlas_ai_checkout_unavailable":
            status = 503
        raise ApiError(code, status=status) from exc

    async def api_atlas_ai_status(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        aic = _mod("atlas_ai_client")
        prefs = _det().load_user_prefs(user["id"], db_path=resolved_db)
        force = _bool(request.query_params.get("refresh"), False)
        data = await run_in_threadpool(lambda: aic.status(user, prefs, db_path=resolved_db, force=force))
        return _ok(**data)

    async def api_atlas_ai_checkout(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        aic = _mod("atlas_ai_client")
        origin = _base_url(request)
        try:
            res = await run_in_threadpool(
                lambda: aic.start_checkout(user, str(body.get("pack_id") or ""), origin, db_path=resolved_db)
            )
        except aic.AtlasAIError as exc:
            _atlas_ai_raise(exc)
        db.log_audit(user["id"], "atlas_ai.checkout", user["id"], {"pack_id": str(body.get("pack_id") or "")[:32]},
                     db_path=resolved_db)
        # session_id lets the page that opened the checkout poll /api/atlas-ai/claim until it is paid.
        return _ok(url=res["url"], session_id=res.get("session_id") or "")

    async def api_atlas_ai_claim(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        aic = _mod("atlas_ai_client")
        try:
            res = await run_in_threadpool(
                lambda: aic.claim(user, str(body.get("session_id") or ""), db_path=resolved_db)
            )
        except aic.AtlasAIError as exc:
            _atlas_ai_raise(exc)
        return _ok(**res)

    async def api_atlas_ai_handoff(request: Request) -> Response:
        """Install a key bought on the website from its one-use hand-off code (never the key itself)."""
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        aic = _mod("atlas_ai_client")
        try:
            res = await run_in_threadpool(
                lambda: aic.handoff(user, str(body.get("code") or ""), replace=_bool(body.get("replace"), False),
                                    db_path=resolved_db)
            )
        except aic.AtlasAIError as exc:
            _atlas_ai_raise(exc)
        return _ok(**res)

    async def api_atlas_ai_key(request: Request) -> Response:
        """Paste an Atlas AI key. Works wherever the key was bought; quotes, spaces and line breaks are fine."""
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        aic = _mod("atlas_ai_client")
        try:
            res = await run_in_threadpool(lambda: aic.install_key(user, body.get("key"), db_path=resolved_db))
        except aic.AtlasAIError as exc:
            _atlas_ai_raise(exc)
        with contextlib.suppress(Exception):
            _mod("autocheck").resume(user["id"], why="AI settings changed", db_path=resolved_db)
        return _ok(**res)

    async def api_atlas_ai_trial(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        body = await _json_body(request)
        aic = _mod("atlas_ai_client")
        try:
            res = await run_in_threadpool(
                lambda: aic.start_trial(user, turnstile_token=str(body.get("turnstile_token") or ""), db_path=resolved_db)
            )
        except aic.AtlasAIError as exc:
            _atlas_ai_raise(exc)
        return _ok(**res)

    def _atlas_ai_gateway_routes() -> list[Any]:
        """The hosted Atlas AI gateway is not part of Atlas OSS (the client is)."""
        return []

    async def api_verify_photo(request: Request) -> Response:
        """Single-call AI photo verification using the Side Chat model."""
        user = get_current_user(request)
        assert user is not None
        deal = db.get_deal(user["id"], request.path_params["deal_id"], db_path=resolved_db)
        if not deal:
            raise ApiError("deal_not_found", status=404)
        body = await _json_body(request)
        watchlist = db.get_watchlist(user["id"], deal["watchlist_id"], db_path=resolved_db) if deal.get("watchlist_id") else None
        det = _det()
        prefs = det.load_user_prefs(user["id"], db_path=resolved_db)
        ai = det.resolve_ai_model(user, prefs, model_override=str(body.get("model") or ""), db_path=resolved_db)
        result = await run_in_threadpool(
            lambda: det.verify_deal_photo(user["id"], deal, watchlist, ai=ai, prefs=prefs, db_path=resolved_db)
        )
        fresh = db.get_deal(user["id"], deal["id"], db_path=resolved_db)
        d_obj = fresh or deal
        res_d = result if isinstance(result, dict) else {}
        if res_d.get("ok"):
            _support_log(user["id"], "info", "photo_check", f"Photo checked: grade {res_d.get('grade')}, {res_d.get('score')}/100",
                         site=str(d_obj.get("site") or ""), snipe_id=str(d_obj.get("watchlist_id") or ""),
                         snipe_name=str((watchlist or {}).get("name") or ""),
                         details={"deal": d_obj.get("id"), "ms": res_d.get("duration_ms"), "provider": res_d.get("provider")})
        else:
            code = str(res_d.get("error_code") or res_d.get("error") or "verify_failed")
            _support_log(user["id"], "error", "atlas_ai" if code.startswith("atlas_ai") else "photo_check",
                         f"Photo check failed: {code}", site=str(d_obj.get("site") or ""),
                         snipe_id=str(d_obj.get("watchlist_id") or ""), snipe_name=str((watchlist or {}).get("name") or ""),
                         details={"deal": d_obj.get("id"), "error": code, "provider": res_d.get("provider"),
                                  "notes": res_d.get("authenticity_notes"), "ms": res_d.get("duration_ms")})
            if code in ("atlas_ai_no_credits", "atlas_ai_key_invalid", "atlas_ai_key_on_hold", "atlas_ai_key_blocked"):
                with contextlib.suppress(Exception):
                    _mod("autocheck").pause(user["id"], "out_of_credits" if code == "atlas_ai_no_credits" else "key_invalid",
                                            error=code, db_path=resolved_db)
        return _ok(verification=_jsonable(result), deal=d_obj)

    # ------------------------------------------------------------- chat SSE & demo feed
    async def api_demo_feed(request: Request) -> Response:
        limit = max(1, min(20, _int(request.query_params.get("limit"), 6)))
        cs = _mod("chat_stream")
        items = await run_in_threadpool(cs.get_public_demo_feed, resolved_db, limit)
        return JSONResponse({"ok": True, "items": _jsonable(items)})

    async def _chat_json_body(request: Request, limit: int) -> dict[str, Any]:
        """The chat request body. Only this route takes pictures, so only this route has this
        limit: anything larger is refused while it arrives, before it is held in memory."""
        declared = str(request.headers.get("content-length") or "")
        if declared.isdigit() and int(declared) > limit:
            raise ApiError("request_too_large", status=413)
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise ApiError("request_too_large", status=413)
            chunks.append(chunk)
        raw = b"".join(chunks)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except Exception as exc:
            raise ApiError("invalid_json_body", status=400) from exc
        if not isinstance(data, dict):
            raise ApiError("json_body_must_be_object", status=400)
        return data

    async def api_chat_commands(request: Request) -> Response:
        """The slash commands that work in this build for this user (the chat menu and /help
        read the same list the parser uses), plus the limits for pictures in chat."""
        user = get_current_user(request)
        assert user is not None
        cs = _mod("chat_stream")
        detector = _mod("detector")

        def _build() -> dict[str, Any]:
            try:
                prefs = detector.load_user_prefs(user["id"], db_path=resolved_db)
                ai = detector.resolve_ai_model(user, prefs, db_path=resolved_db)
            except Exception:  # noqa: BLE001
                ai = {}
            atlas = cs.atlas_is_active(ai)
            cmds = cs.available_commands(resolved_mode, user, atlas_active=atlas)
            return {
                "groups": list(cs.COMMAND_GROUPS),
                "commands": [cs.public_command(c) for c in cmds],
                "ai": {"ready": cs.ai_is_ready(ai), "atlas": atlas},
                "pictures": {"max": cs.CHAT_MAX_IMAGES, "max_bytes": cs.CHAT_IMAGE_MAX_BYTES,
                             "max_total_bytes": cs.CHAT_IMAGES_TOTAL_MAX_BYTES, "max_side": cs.CHAT_IMAGE_MAX_SIDE,
                             "deal_photos": cs.CHAT_DEAL_PHOTOS, "default_question": cs.DEFAULT_IMAGE_QUESTION},
            }

        return _ok(await run_in_threadpool(_build))

    async def api_chat_stream(request: Request) -> Response:
        user = get_current_user(request)
        assert user is not None
        cs = _mod("chat_stream")
        body = await _chat_json_body(request, int(cs.CHAT_BODY_MAX_BYTES))
        message = str(body.get("message") or "").strip()
        try:
            # Checked here whatever the browser did: count, size, real type, dimensions.
            images = cs.validate_chat_images(body.get("images"))
        except cs.ChatImageError as exc:
            raise ApiError(exc.code, status=exc.status, extra={"message": str(exc)}) from exc
        if not message and not images:
            raise ApiError("message_required", status=400)
        history = body.get("history") if isinstance(body.get("history"), list) else []
        # How many listing photos the browser priced in before sending (absent = the server's own cap).
        raw_photos = body.get("deal_photos")
        deal_photos = max(0, min(int(raw_photos), 4)) if isinstance(raw_photos, int) and not isinstance(raw_photos, bool) else None

        def _collect() -> list[str]:
            return [
                cs.format_sse(ev, payload)
                for ev, payload in cs.stream_chat_events(
                    user,
                    message,
                    history=history,
                    db_path=resolved_db,
                    mode=resolved_mode,
                    model=str(body.get("model") or ""),
                    images=images,
                    deal_id=str(body.get("deal_id") or "")[:80],
                    deal_photos=deal_photos,
                )
            ]

        async def gen():
            frames = await run_in_threadpool(_collect)
            for frame in frames:
                if await request.is_disconnected():
                    break
                yield frame

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )














    # ------------------------------------------------------------- static
    async def landing_page(request: Request) -> Response:
        path = STATIC_DIR / "landing.html"
        if not path.exists():
            return await app_shell(request)
        return FileResponse(path, media_type="text/html")

    async def app_shell(request: Request) -> Response:
        path = STATIC_DIR / "index.html"
        if not path.exists():
            return PlainTextResponse("Atlas Vinted UI not installed", status_code=500)
        return FileResponse(path, media_type="text/html")

    async def index(request: Request) -> Response:
        if (
            resolved_mode == "hosted"
            and _resolve_user(request) is None
            and not request.query_params.get("app")
            and (STATIC_DIR / "landing.html").exists()
        ):
            return FileResponse(STATIC_DIR / "landing.html", media_type="text/html")
        return await app_shell(request)

    async def manifest(request: Request) -> Response:
        path = STATIC_DIR / "manifest.webmanifest"
        if not path.exists():
            return JSONResponse({"name": "Atlas Vinted", "short_name": "Atlas"}, status_code=200)
        return FileResponse(path, media_type="application/manifest+json")

    async def service_worker(request: Request) -> Response:
        path = STATIC_DIR / "sw.js"
        if not path.exists():
            return PlainTextResponse("", media_type="application/javascript")
        return FileResponse(
            path,
            media_type="application/javascript",
            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
        )

    _FAVICON_SVG = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#0b1120"/>'
        '<path d="M14 46 32 16l18 30h-7.5L32 29.5 21.5 46z" fill="#38bdf8"/>'
        '<circle cx="32" cy="45" r="4.5" fill="#34d399"/>'
        '</svg>'
    )

    async def favicon(request: Request) -> Response:
        return Response(_FAVICON_SVG, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})

    # ------------------------------------------------------------- MCP mount
    mcp_app = None
    try:
        mcp_server = _mod("mcp_server")
        factory = _fn(mcp_server, "create_mcp_http_app")
        try:
            mcp_app = factory(db_path=resolved_db, mode=resolved_mode)
        except TypeError:
            mcp_app = factory(db_path=resolved_db)
        _normalize_mcp_routes(mcp_app)
        print(f"[atlas] remote MCP server mounted at /mcp ({resolved_db})", flush=True)
    except Exception as exc:  # pragma: no cover - depends on parallel worker output
        print(f"[atlas] MCP mount skipped: {exc}", flush=True)
        mcp_app = None

    class _MCPRootForward:
        """Serve the MCP app at exactly `/mcp` (no trailing-slash redirect)."""

        def __init__(self, inner: Any) -> None:
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope.get("type") in ("http", "websocket"):
                scope = dict(scope)
                scope["path"] = "/"
                scope["raw_path"] = b"/"
                scope["root_path"] = (scope.get("root_path") or "") + "/mcp"
            await self.inner(scope, receive, send)

    # ------------------------------------------------------------- lifespan
    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        _init_all_schemas()
        mcp_cm = None
        if mcp_app is not None:
            try:
                mcp_cm = mcp_app.router.lifespan_context(mcp_app)
                await mcp_cm.__aenter__()
            except Exception as exc:  # pragma: no cover
                print(f"[atlas] MCP lifespan failed: {exc}", flush=True)
                mcp_cm = None

        bg_task: asyncio.Task | None = None
        bg_runner = None
        if start_background:
            bg_runner, bg_task = await _start_background(resolved_db)
            print("[atlas] background workers started", flush=True)

        try:
            yield
        finally:
            if bg_task is not None:
                bg_task.cancel()
                with contextlib.suppress(Exception):
                    await bg_task
            if bg_runner is not None:
                with contextlib.suppress(Exception):
                    stop = getattr(bg_runner, "stop", None)
                    if callable(stop):
                        res = stop()
                        if inspect.isawaitable(res):
                            await res
            if mcp_cm is not None:
                with contextlib.suppress(Exception):
                    await mcp_cm.__aexit__(None, None, None)

    raw_cors = str(os.environ.get("VINTED_CORS_ORIGINS") or "").strip()
    cors_origins = (
        [x.strip() for x in raw_cors.split(",") if x.strip()]
        if raw_cors
        else list(config.CORS_ORIGINS or [])
    )
    middleware = [
        Middleware(
            CORSMiddleware,
            allow_origins=cors_origins if cors_origins else ["*"],
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["mcp-session-id", "Mcp-Session-Id"],
            allow_credentials=bool(cors_origins),
        )
    ]

    routes: list[Any] = [
        # static / PWA
        Route("/", index),
        Route("/landing", landing_page),
        Route("/app", app_shell),
        Route("/manifest.webmanifest", manifest),
        Route("/manifest.json", manifest),
        Route("/sw.js", service_worker),
        Route("/favicon.ico", favicon),
        Route("/icon.svg", favicon),
        # auth & account lifecycle
        Route("/api/auth/signup", api_signup, methods=["POST"]),
        Route("/api/auth/login", api_login, methods=["POST"]),
        Route("/api/auth/logout", api_logout, methods=["POST"]),
        Route("/api/auth/password-reset/request", api_password_reset_request, methods=["POST"]),
        Route("/api/auth/password-reset/confirm", api_password_reset_confirm, methods=["POST"]),
        Route("/api/me", api_me, methods=["GET"]),
        Route("/api/me", api_delete_me, methods=["DELETE"]),
        Route("/api/me/settings", api_update_settings, methods=["PATCH", "PUT"]),
        Route("/api/me/settings", api_me, methods=["GET"]),
        Route("/api/me/mcp-token/rotate", api_rotate_mcp_token, methods=["POST"]),
        Route("/api/me/api-token/rotate", api_rotate_api_token, methods=["POST"]),
        Route("/api/me/password", api_change_password, methods=["POST"]),
        Route("/api/me/export", api_export_me, methods=["GET"]),
        Route("/api/me/credits", api_credits, methods=["GET"]),
        Route("/api/admin/credits/grant", api_admin_grant, methods=["POST"]),
        Route("/api/admin/proxies", api_admin_proxies, methods=["GET"]),
        Route("/api/admin/proxies/refresh", api_admin_proxies_refresh, methods=["POST"]),
        Route("/api/webhooks/support-email", api_support_email_webhook, methods=["POST"]),
        Route("/api/support/ask", api_support_ask, methods=["POST"]),
        Route("/api/sites", api_sites, methods=["GET"]),
        Route("/api/fx", api_fx, methods=["GET"]),
        # watchlists
        Route("/api/watchlists", api_list_watchlists, methods=["GET"]),
        Route("/api/watchlists", api_create_watchlist, methods=["POST"]),
        Route("/api/watchlists/{watchlist_id}", api_update_watchlist, methods=["PATCH", "PUT"]),
        Route("/api/watchlists/{watchlist_id}", api_delete_watchlist, methods=["DELETE"]),
        Route("/api/watchlists/{watchlist_id}/scan", api_scan_watchlist, methods=["POST"]),
        # deals
        Route("/api/deals", api_list_deals, methods=["GET"]),
        Route("/api/deals/{deal_id}", api_get_deal, methods=["GET"]),
        Route("/api/deals/{deal_id}/evaluate", api_evaluate_deal, methods=["POST"]),
        Route("/api/deals/{deal_id}/dismiss", api_dismiss_deal, methods=["POST"]),
        # accounts & safety
        Route("/api/accounts", api_list_accounts, methods=["GET"]),
        Route("/api/accounts", api_create_account, methods=["POST"]),
        Route("/api/accounts/{account_id}", api_update_account, methods=["PATCH", "PUT"]),
        Route("/api/accounts/{account_id}", api_delete_account, methods=["DELETE"]),
        Route("/api/accounts/{account_id}/health", api_account_health, methods=["POST"]),
        Route("/api/locks", api_locks, methods=["GET"]),
        Route("/api/audit", api_audit, methods=["GET"]),
        Route("/api/holds", api_holds, methods=["GET"]),
        # opencode / agent
        Route("/api/opencode/config", api_opencode_config, methods=["GET"]),
        # chat SSE & public demo feed
        Route("/api/chat/stream", api_chat_stream, methods=["POST"]),
        Route("/api/chat/commands", api_chat_commands, methods=["GET"]),
        Route("/api/starter-presets", api_starter_presets, methods=["GET"]),
        Route("/api/starter-presets/apply", api_apply_starter_presets, methods=["POST"]),
        Route("/api/settings/ai", api_ai_settings, methods=["GET"]),
        Route("/api/settings/ai/test", api_ai_test, methods=["POST"]),
        Route("/api/atlas-ai/status", api_atlas_ai_status, methods=["GET"]),
        Route("/api/atlas-ai/checkout", api_atlas_ai_checkout, methods=["POST"]),
        Route("/api/atlas-ai/claim", api_atlas_ai_claim, methods=["POST"]),
        Route("/api/atlas-ai/handoff", api_atlas_ai_handoff, methods=["POST"]),
        Route("/api/atlas-ai/key", api_atlas_ai_key, methods=["POST"]),
        Route("/api/atlas-ai/trial", api_atlas_ai_trial, methods=["POST"]),
        Route("/api/alerts/discord/test", api_discord_test, methods=["POST"]),
        Route("/api/mcp/local-config", api_mcp_local_config, methods=["GET"]),
        Route("/api/deals/{deal_id}/verify-photo", api_verify_photo, methods=["POST"]),
        Route("/api/demo/feed", api_demo_feed, methods=["GET"]),
        # health & live
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/events", api_events, methods=["GET"]),
        Route("/api/logs", api_logs, methods=["GET"]),
        Route("/api/logs/bundle", api_logs_bundle, methods=["GET"]),
        Route("/api/autocheck", api_autocheck, methods=["GET"]),
        Route("/api/autocheck/resume", api_autocheck_resume, methods=["POST"]),
    ]

    routes.extend(_atlas_ai_gateway_routes())

    if mcp_app is not None:
        routes.insert(0, Route("/mcp", endpoint=_MCPRootForward(mcp_app)))
        routes.insert(1, Mount("/mcp", app=mcp_app))

    if STATIC_DIR.exists():
        routes.append(Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"))

    application = Starlette(
        routes=routes,
        middleware=middleware,
        lifespan=lifespan,
        exception_handlers={ApiError: _api_error_handler, HTTPException: _api_error_handler},
    )
    application.state.mode = resolved_mode
    application.state.db_path = resolved_db
    application.state.mcp_app = mcp_app
    return application


# --------------------------------------------------------------------------- worker shims
def _call_scan(scan: Callable[..., Any], user_id: str, watchlist_id: str, db_path: Path) -> Any:
    """Call monitor.scan_watchlist with force, tolerating either parameter name."""
    try:
        return scan(user_id, watchlist_id, db_path=db_path, force=True)
    except TypeError:
        try:
            return scan(user_id, watchlist_id, db_path=db_path)
        except TypeError:
            return scan(user_id, watchlist_id)


def _call_evaluate(
    evaluate: Callable[..., Any], user_id: str, deal: dict[str, Any], watchlist: dict[str, Any] | None, db_path: Path
) -> Any:
    try:
        return evaluate(user_id, deal, watchlist or {}, db_path=db_path)
    except TypeError:
        return evaluate(user_id, deal, watchlist)


def _normalize_mcp_routes(mcp_app: Any) -> None:
    """Mounting at /mcp must not double-prefix an inner /mcp route."""
    for route in list(getattr(mcp_app, "routes", []) or []):
        path = getattr(route, "path", None)
        if not isinstance(path, str) or not path.startswith("/mcp"):
            continue
        new_path = path[len("/mcp"):] or "/"
        try:
            route.path = new_path
            route.path_regex, route.path_format, route.param_convertors = compile_path(new_path)
        except Exception:
            continue


async def _start_background(db_path: Path):
    """Start scheduler.BackgroundRunner when available, else a minimal internal loop."""
    tick_seconds = max(10, _int(os.environ.get("VINTED_BG_TICK_SEC"), 30))
    try:
        from vinted_platform.scheduler import BackgroundRunner  # type: ignore

        runner = BackgroundRunner(lambda: _bg_tick(db_path), tick_sec=tick_seconds)
        start = getattr(runner, "start", None)
        if callable(start):
            res = start()
            if inspect.isawaitable(res):
                await res
            return runner, None
    except Exception as exc:
        print(f"[atlas] scheduler.BackgroundRunner unavailable ({exc}); using builtin loop", flush=True)

    async def loop() -> None:
        while True:
            try:
                await run_in_threadpool(_bg_tick, db_path)
            except asyncio.CancelledError:
                raise
            except Exception:
                traceback.print_exc()
            await asyncio.sleep(tick_seconds)

    task = asyncio.create_task(loop())
    return None, task


def _bg_tick(db_path: Path) -> None:
    """OSS background tick: polls due watchlists only (no autobuy or ops watchdog)."""
    users = db.list_users(db_path=db_path)
    scan_due = None
    with contextlib.suppress(Exception):
        from vinted_platform.monitor import scan_due_watchlists  # type: ignore

        scan_due = scan_due_watchlists

    active_users = []
    for user in users:
        try:
            active, _ = _is_active_now(user)
        except Exception:
            active = True
        if active:
            active_users.append(user)

    if scan_due is not None and active_users:
        with contextlib.suppress(Exception):
            scan_due(db_path=db_path)


# --------------------------------------------------------------------------- module app
app = create_app(start_background=False)


def _main() -> None:
    import uvicorn

    mode = (os.environ.get("VINTED_MODE") or config.MODE or "selfhost").strip().lower()
    background = os.environ.get("VINTED_NO_BG", "0") not in ("1", "true", "yes")
    application = create_app(mode=mode, start_background=background)
    uvicorn.run(application, host=config.HOST, port=config.PORT, log_level="info")


if __name__ == "__main__":
    _main()
