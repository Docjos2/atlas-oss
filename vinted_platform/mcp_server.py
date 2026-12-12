# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Atlas OSS MCP server - local multi-marketplace deal radar and AI photo grading.

Connect any MCP-compatible AI agent (Claude, Grok, Gemini, Cursor, OpenCode) over
local stdio or Streamable HTTP.

Tool surface (16 tools, all returning clean JSON strings):

  watchlists      vinted_watchlist_list / add / update / delete, vinted_sites_list
  monitor+deals   vinted_scan_now, vinted_deals_list, vinted_deal_detail,
                  vinted_dismiss_deal, vinted_item_info, vinted_evaluate_deal
  settings        vinted_accounts_list, vinted_account_health, vinted_ai_settings,
                  vinted_set_active_hours, vinted_speed_status
  marketplaces    Facebook Marketplace, Vinted, Wallapop, Craigslist, OfferUp,
                  Mercari, Kijiji, Marktplaats (8 OSS sites)

eBay automation, CJ dropshipping and the extra Cloud marketplaces are not in this build.
"""
from __future__ import annotations

import argparse
import contextvars
import functools
import inspect
import json
import math
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Allow `python vinted_platform/mcp_server.py` (no package context) to work.
if __package__ in (None, ""):  # pragma: no cover - direct execution shim
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastmcp import FastMCP

from vinted_platform import config, db
from vinted_platform import fx as _fx

# --------------------------------------------------------------------------- #
# Per-request tenant context
# --------------------------------------------------------------------------- #
#: ``user_id`` of the tenant that owns the current MCP request.
#: Set by ``MCPBearerAuthMiddleware`` for HTTP requests; falls back to the
#: self-host user (or ``$VINTED_USER_ID``) for local stdio usage.
CURRENT_USER_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vinted_mcp_user_id", default=None
)
#: Optional DB path override for the current request (tests / per-tenant DBs).
CURRENT_DB_PATH: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vinted_mcp_db_path", default=None
)
#: Deployment mode of the current HTTP request (when mounted by the PWA app).
CURRENT_MODE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "vinted_mcp_mode", default=None
)

# 8 free OSS marketplaces.
OSS_SITE_IDS = ('facebook', 'vinted', 'wallapop', 'craigslist', 'offerup', 'mercari', 'kijiji', 'marktplaats')
PAID_SITE_IDS: tuple[str, ...] = ()
SITE_IDS = OSS_SITE_IDS
# Backward-compatible alias
# Free OSS marketplaces supported by local Atlas watchlists.
CLOUD_PRO_SITE_IDS = ('facebook', 'vinted', 'wallapop', 'craigslist', 'offerup', 'mercari', 'kijiji', 'marktplaats')

_SITE_LABELS: dict[str, tuple[str, str]] = {'facebook': ('Facebook Marketplace', 'oss'), 'vinted': ('Vinted', 'oss'), 'wallapop': ('Wallapop', 'oss'), 'craigslist': ('Craigslist', 'oss'), 'offerup': ('OfferUp', 'oss'), 'mercari': ('Mercari', 'oss'), 'kijiji': ('Kijiji', 'oss'), 'marktplaats': ('Marktplaats', 'oss')}


def _normalize_sites(value: Any) -> list[str]:
    """Normalize a tool-provided site list to allowed OSS + paid site ids."""
    if value is None:
        return ["vinted"]
    raw = value.split(",") if isinstance(value, str) else (
        list(value) if isinstance(value, (list, tuple, set)) else [value]
    )
    out: list[str] = []
    for item in raw:
        for part in str(item or "").split(","):
            site = part.strip().lower()
            if site in SITE_IDS and site not in out:
                out.append(site)
    return out or ["vinted"]


def _min_poll_for_user(uid: str) -> int:
    """Return the minimum allowed poll_interval_sec for this tenant."""
    mode = str(CURRENT_MODE.get() or config.MODE or "selfhost").strip().lower()
    if mode != "hosted":
        return max(10, int(getattr(config, "SELFHOST_MIN_POLL_SEC", 10)))
    user = db.get_user(uid, db_path=_db_path()) or {"tier": "free"}
    try:
        from vinted_platform.scheduler import tier_speed_budget

        return max(10, int(tier_speed_budget(user).get("min_poll_sec") or 60))
    except Exception:
        tier = str(user.get("tier") or "free").strip().lower()
        if tier == "turbo":
            return int(config.TURBO_MIN_POLL_SEC)
        if tier == "pro":
            return int(config.PRO_MIN_POLL_SEC)
        return int(config.FREE_MIN_POLL_SEC)


UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)

_SECRET_KEYS = {
    "cookies", "cookies_json", "password_hash", "byok_api_key", "api_token",
    "api_key", "apiKey", "access_token", "accessToken", "refresh_token", "refreshToken",
    "client_secret", "clientSecret", "user_token", "userAccessToken", "authToken", "mcpToken",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _db_path() -> str | None:
    return CURRENT_DB_PATH.get()


def _resolve_user_id() -> str:
    """Resolve the tenant for the current tool call.

    Order: request context (HTTP Bearer token) -> ``$VINTED_USER_ID`` ->
    auto-provisioned self-host user. Hosted deployments never fall back to the
    self-host tenant: an unauthenticated call is a bug, not a free pass.
    """
    uid = CURRENT_USER_ID.get()
    if uid:
        return uid
    if (config.MODE or "selfhost").strip().lower() != "hosted":
        env_uid = (os.environ.get("VINTED_USER_ID") or "").strip()
        if env_uid:
            return env_uid
        return db.ensure_selfhost_user(_db_path())["id"]
    raise RuntimeError(
        "no authenticated user for this MCP request (hosted mode requires a "
        "valid Authorization: Bearer <mcp_token> header)"
    )


def _json_default(obj: Any) -> Any:
    for attr in ("model_dump", "to_dict", "as_dict", "dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                pass
    if isinstance(obj, (set, frozenset, tuple)):
        return list(obj)
    return str(obj)


def _j(payload: Any) -> str:
    """Serialize any payload to a compact, agent-friendly JSON string."""
    return json.dumps(payload, ensure_ascii=False, default=_json_default, sort_keys=False)


def _as_dict(obj: Any) -> dict[str, Any]:
    """Best-effort coercion of collaborator return values into a dict."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, (str, int, float, bool, list, tuple)):
        return {"result": obj}
    for attr in ("model_dump", "to_dict", "as_dict", "dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                out = fn()
                if isinstance(out, dict):
                    return out
            except Exception:
                pass
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in vars(obj).items() if not k.startswith("_")}
    return {"result": str(obj)}


def _clean(obj: Any) -> Any:
    """Recursively drop secrets (cookies / api keys / password hashes)."""
    if isinstance(obj, dict):
        return {
            k: _clean(v)
            for k, v in obj.items()
            if k not in _SECRET_KEYS
        }
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return obj


def _ok(**fields: Any) -> str:
    return _j({"ok": True, **fields})


def _op_ok(result: dict[str, Any]) -> bool:
    """Top-level ``ok`` mirrors the collaborator's own ``ok`` when it reports one."""
    value = result.get("ok")
    return True if value is None else bool(value)


def _guard(fn):
    """Never raise out of a tool: agents get ``{"ok": false, "error": ...}``."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - tool boundary
            return _j(
                {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "tool": fn.__name__,
                }
            )

    # Preserve the declared signature/annotations so FastMCP builds the right
    # JSON schema (the wrapper is ``*args/**kwargs``).
    wrapper.__signature__ = inspect.signature(fn)  # type: ignore[attr-defined]
    wrapper.__annotations__ = dict(getattr(fn, "__annotations__", {}))
    return wrapper


def _item_id_from_url(url: str) -> int:
    m = re.search(r"items/(\d+)", str(url)) or re.search(r"^(\d{4,})$", str(url).strip())
    if not m:
        raise ValueError(f"not a vinted item url/id: {url}")
    return int(m.group(1))


def _domain_from_url(url: str) -> str:
    host = urllib.parse.urlparse(str(url)).netloc or ""
    return config.normalize_domain(host) if host else "www.vinted.com"


def _list_accounts(uid: str) -> list[dict[str, Any]]:
    return db.list_accounts(uid, include_cookies=False, db_path=_db_path())


def _require_account(uid: str, account_id: str = "") -> dict[str, Any]:
    """Return the requested account, or the default (first active) account."""
    if account_id:
        acct = db.get_account(uid, account_id, include_cookies=False, db_path=_db_path())
        if not acct:
            raise ValueError(f"account not found for this user: {account_id}")
        return acct
    accounts = _list_accounts(uid)
    if not accounts:
        raise ValueError(
            "no Vinted account configured for this user; add one in the dashboard "
            "(Settings > Accounts) first"
        )
    for acct in accounts:
        if (acct.get("status") or "active") == "active":
            return acct
    return accounts[0]


def _resolve_deal(uid: str, deal_id_or_item_id: str) -> dict[str, Any]:
    deal = db.get_deal(uid, deal_id_or_item_id, db_path=_db_path())
    if not deal:
        raise ValueError(f"deal not found: {deal_id_or_item_id}")
    return deal


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    """User row minus every secret, plus derived flags."""
    safe = {k: v for k, v in _clean(user).items() if k not in {"mcp_token"}}
    safe["mcp_token_set"] = bool(user.get("mcp_token"))
    safe["byok_configured"] = bool(user.get("byok_api_key"))
    safe["credits_source"] = "in_house" if user.get("ai_credits_enabled") else "byok"
    return safe


# --------------------------------------------------------------------------- #
# FastMCP instance
# --------------------------------------------------------------------------- #
INSTRUCTIONS = """Atlas OSS - local multi-marketplace deal radar, AI photo grading, and MCP server.

Typical loop:
  1. vinted_sites_list()                        -> inspect the 7 supported OSS marketplaces
  2. vinted_deals_list(status="new")            -> new candidate deals (Stage 1 graded)
  3. vinted_deal_detail(deal_id)                -> full deal + watchlist caps
  4. vinted_item_info(item_url)                 -> read-only live price/stock check
  5. vinted_evaluate_deal(deal_id)              -> Stage 2 AI photo grading (BYO key)
  6. vinted_dismiss_deal(deal_id, reason=...)   -> dismiss fakes, junk, or overpriced listings

Buying for you is an Atlas Cloud feature. Here you open the listing and buy it yourself.
"""

mcp = FastMCP("atlas-vinted", instructions=INSTRUCTIONS)


# --------------------------------------------------------------------------- #
# 1-4. Watchlists
# --------------------------------------------------------------------------- #
@mcp.tool
@_guard
def vinted_watchlist_list(enabled_only: bool = False) -> str:
    """List this user's Vinted watchlists (search queries the monitor polls).

    Args:
        enabled_only: Only return watchlists that are currently enabled.
    """
    uid = _resolve_user_id()
    watchlists = db.list_watchlists(uid, enabled_only=enabled_only, db_path=_db_path())
    return _ok(count=len(watchlists), watchlists=watchlists)


@mcp.tool
@_guard
def vinted_watchlist_add(
    query: str,
    max_price: float,
    domain: str = "www.vinted.com",
    name: str = "",
    brand: str = "",
    size: str = "",
    min_price: float = 1.0,
    target_resale_price: float | None = None,
    min_grade: str = "B",
    exclude_keywords: list[str] | None = None,
    must_include: list[str] | None = None,
    detection_mode: str = "inherit",
    poll_interval_sec: int = 60,
    grading_rubric: str = "",
    min_profit: float | None = None,
    ebay_query: str = "",
    priority: bool = False,
    sites: list[str] | None = None,
    location: str = "",
    currency: str = "",
) -> str:
    """Create a watchlist (a saved search the monitor keeps polling).

    Args:
        query: Vinted search text, e.g. "patagonia nano puff".
        max_price: Hard price ceiling for this search (item total).
        domain: Vinted domain, e.g. "www.vinted.com", "www.vinted.co.uk", or "uk".
        name: Optional human label (defaults to the query).
        brand: Optional brand filter.
        size: Optional size filter.
        min_price: Ignore items cheaper than this (scam/junk filter).
        target_resale_price: Expected resale value — drives margin scoring.
        min_grade: Minimum Stage 1 grade to keep: A, B, C, D or F.
        exclude_keywords: Reject titles containing any of these words.
        must_include: Require at least one of these words in the title.
        detection_mode: "inherit" (use account/user mode) or an explicit mode.
        poll_interval_sec: Per-watchlist poll floor in seconds (defaults to 60).
            Set 15 for fast cars/hot drops, 30 for fast, 60 for standard, or
            180+ for slow searches. Slower watchlists automatically donate
            unused RPM to fast 15s searches via water-filling (min 10s self-host,
            15s hosted Pro/Turbo, 180s hosted Free).
        grading_rubric: Plain-language A/B/C/D/F grading rules for this search.
        min_profit: Minimum acceptable net profit, in ``currency`` (optional).
        ebay_query: Optional resale search label.
        priority: Double this watchlist's share of the tier RPM budget (2x speed).
        sites: Sites to scan — 8 OSS (facebook, vinted, wallapop, craigslist,
            offerup, mercari, kijiji, marktplaats);
            defaults to ["vinted"].
        location: Optional city/location, e.g. "phoenix" for Craigslist, or a Dutch
            postcode or city with an optional radius in km for Marktplaats
            ("1012AB", "Utrecht, 10").
        currency: Currency max_price / min_price / target / min_profit are in
            (USD, GBP, EUR, CAD, PLN, ...). Each listing is compared after
            converting to its own currency. Empty = the marketplace's currency
            when every site shares one, else each listing's own currency.
    """
    uid = _resolve_user_id()
    query = (query or "").strip()
    if not query:
        raise ValueError("query is required")
    if float(max_price) <= 0:
        raise ValueError("max_price must be > 0")
    if float(min_price) < 0:
        raise ValueError("min_price must be >= 0")
    if float(min_price) >= float(max_price):
        raise ValueError("min_price must be < max_price")
    grade = (min_grade or "B").strip().upper()
    if grade not in ("A", "B", "C", "D", "F"):
        raise ValueError("min_grade must be one of A, B, C, D, F")
    min_poll = _min_poll_for_user(uid)
    default_poll = max(min_poll, 60)
    effective_poll = max(min_poll, int(poll_interval_sec) if poll_interval_sec is not None else default_poll)
    data = {
        "name": (name or query).strip(),
        "query": query,
        "domain": config.normalize_domain(domain),
        "brand": (brand or "").strip(),
        "size": (size or "").strip(),
        "max_price": float(max_price),
        "min_price": float(min_price),
        "target_resale_price": target_resale_price,
        "min_grade": grade,
        "exclude_keywords": exclude_keywords or [],
        "must_include": must_include or [],
        "detection_mode": (detection_mode or "inherit").strip() or "inherit",
        "autobuy_enabled": False,
        "account_id": None,
        "dry_run": True,
        "poll_interval_sec": effective_poll,
        "enabled": True,
        "grading_rubric": (grading_rubric or "").strip()[:2000],
        "min_profit": float(min_profit) if min_profit not in (None, "") else None,
        "ebay_query": (ebay_query or "").strip()[:200],
        "priority": bool(priority),
        "sites": _normalize_sites(sites),
        "location": (location or "").strip()[:80],
    }
    if currency and not _fx.norm_code(currency):
        raise ValueError("currency must be a 3-letter code such as USD, GBP or EUR")
    if _fx.norm_code(currency):
        data["currency"] = _fx.norm_code(currency)
    else:
        site_curs = {
            _fx.site_currency(s, data["domain"] if s == "vinted" else "", data["location"]) for s in data["sites"]
        }
        data["currency"] = site_curs.pop() if len(site_curs) == 1 else ""
    wl = db.create_watchlist(uid, data, db_path=_db_path())
    db.log_audit(uid, "mcp_watchlist_add", wl["id"], {"data": data}, db_path=_db_path())
    return _ok(watchlist=wl)


@mcp.tool
@_guard
def vinted_watchlist_update(watchlist_id: str, patch: dict) -> str:
    """Patch an existing watchlist (partial update — only send changed fields).

    Allowed keys: name, domain, query, brand, size, max_price, min_price,
    target_resale_price, min_grade, exclude_keywords, must_include,
    detection_mode, poll_interval_sec,
    active_hours_override, enabled, grading_rubric, min_profit, ebay_query,
    priority, sites, location.

    Per-watchlist poll floor: set ``poll_interval_sec`` per item (e.g. 15 for
    cars/hot drops, 30 for fast, 60 for normal, 180+ for slow searches). Slower
    searches automatically donate unused RPM to fast searches under water-filling
    (clamped to tier floor: 10s self-host, 15s Pro/Turbo, 180s Free).

    Allowed ``sites``: 8 OSS (facebook, vinted, wallapop, craigslist, offerup,
    mercari, kijiji, marktplaats).

    Tier 1 extras: ``grading_rubric`` (plain-language rules), ``min_profit``
    (minimum net profit, or null to clear), ``ebay_query`` (optional resale label)
    and ``priority`` (2x share of the elastic RPM speed budget).
    """
    uid = _resolve_user_id()
    if not db.get_watchlist(uid, watchlist_id, db_path=_db_path()):
        raise ValueError(f"watchlist not found: {watchlist_id}")
    if not isinstance(patch, dict) or not patch:
        raise ValueError("patch must be a non-empty object")
    patch = dict(patch)
    for key in ("autobuy_enabled", "account_id", "dry_run"):
        patch.pop(key, None)
    if not patch:
        raise ValueError("patch has nothing this build can change")
    if "poll_interval_sec" in patch and patch["poll_interval_sec"] not in (None, ""):
        min_poll = _min_poll_for_user(uid)
        patch["poll_interval_sec"] = max(min_poll, int(patch["poll_interval_sec"]))
    if "grading_rubric" in patch:
        patch["grading_rubric"] = str(patch["grading_rubric"] or "").strip()[:2000]
    if "ebay_query" in patch:
        patch["ebay_query"] = str(patch["ebay_query"] or "").strip()[:200]
    if "min_profit" in patch and patch["min_profit"] not in (None, ""):
        patch["min_profit"] = float(patch["min_profit"])
    if "priority" in patch:
        patch["priority"] = bool(patch["priority"])
    if "sites" in patch:
        patch["sites"] = _normalize_sites(patch["sites"])
    if "location" in patch:
        patch["location"] = str(patch["location"] or "").strip()[:80]
    updated = db.update_watchlist(uid, watchlist_id, patch, db_path=_db_path())
    db.log_audit(uid, "mcp_watchlist_update", watchlist_id, {"patch": patch}, db_path=_db_path())
    return _ok(watchlist=updated)


@mcp.tool
@_guard
def vinted_watchlist_delete(watchlist_id: str) -> str:
    """Delete a watchlist (its historical deals stay in the DB)."""
    uid = _resolve_user_id()
    deleted = db.delete_watchlist(uid, watchlist_id, db_path=_db_path())
    if not deleted:
        raise ValueError(f"watchlist not found: {watchlist_id}")
    db.log_audit(uid, "mcp_watchlist_delete", watchlist_id, {}, db_path=_db_path())
    return _ok(deleted=watchlist_id)


@mcp.tool
@_guard
def vinted_sites_list(region: str = "") -> str:
    """List the 8 free OSS marketplaces a watchlist can target.

    Args:
        region: Optional region filter (e.g. "us", "eu") passed to the site catalog.
    """
    allowed = set(CLOUD_PRO_SITE_IDS)
    try:
        from vinted_platform import sites  # type: ignore

        list_sites = getattr(sites, "list_sites", None)
        if not callable(list_sites):
            raise RuntimeError("vinted_platform.sites.list_sites is unavailable")
        result = list_sites(region=(region or "").strip())
    except Exception as exc:
        result = {
            "ok": True,
            "region": region,
            "sites": [
                {
                    "id": sid,
                    "name": _SITE_LABELS.get(sid, (sid.capitalize(), "oss"))[0],
                    "label": _SITE_LABELS.get(sid, (sid.capitalize(), "oss"))[0],
                    "tier": "oss",
                }
                for sid in CLOUD_PRO_SITE_IDS
            ],
            "total": len(CLOUD_PRO_SITE_IDS),
            "fallback": str(exc),
        }
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        filtered = [s for s in result if isinstance(s, dict) and str(s.get("id") or "").lower() in allowed]
        result = {"ok": True, "region": region, "sites": filtered, "total": len(filtered)}
    elif isinstance(result, dict) and isinstance(result.get("sites"), list):
        filtered = [s for s in result["sites"] if isinstance(s, dict) and str(s.get("id") or "").lower() in allowed]
        result = {**result, "sites": filtered, "total": len(filtered)}
    return _j(_clean(_as_dict(result)))


# --------------------------------------------------------------------------- #
# 5-10. Monitoring & deals
# --------------------------------------------------------------------------- #
@mcp.tool
@_guard
def vinted_scan_now(watchlist_id: str = "") -> str:
    """Poll Vinted right now for fresh deals (normally the scheduler does this).

    Args:
        watchlist_id: Scan only this watchlist. Empty = every enabled watchlist.
    """
    uid = _resolve_user_id()
    from vinted_platform.monitor import scan_watchlist

    if watchlist_id:
        targets = [db.get_watchlist(uid, watchlist_id, db_path=_db_path())]
        if targets[0] is None:
            raise ValueError(f"watchlist not found: {watchlist_id}")
    else:
        targets = db.list_watchlists(uid, enabled_only=True, db_path=_db_path())
    if not targets:
        return _ok(scanned=[], note="no enabled watchlists to scan")

    scanned: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for wl in targets:
        try:
            res = scan_watchlist(uid, wl["id"], db_path=_db_path(), force=True)
            scanned.append({"watchlist_id": wl["id"], "result": _as_dict(res)})
        except Exception as exc:  # noqa: BLE001 - one bad watchlist must not kill the scan
            errors.append(
                {"watchlist_id": wl["id"], "error": f"{type(exc).__name__}: {exc}"}
            )
    total_new = sum(
        int(_as_dict(item["result"]).get("new_deals") or _as_dict(item["result"]).get("created") or 0)
        for item in scanned
    )
    return _ok(scanned=scanned, errors=errors, total_new=total_new)


def _shown_currency(uid: str) -> str:
    """The user's "Show prices in" currency ('' = each listing's own)."""
    try:
        from vinted_platform import detector as _det

        return _fx.user_display_currency(_det.load_user_prefs(uid, _db_path()))
    except Exception:
        return ""


def _with_price_text(deal: dict[str, Any], shown: str) -> dict[str, Any]:
    """Add ready-to-say money text: ``price_text`` is the exact listed price;
    ``price_display`` is the user's currency, marked approximate with '≈'."""
    if not isinstance(deal, dict):
        return deal
    cur = _fx.resolve_currency(deal)
    out = {**deal, "currency": cur, "price_text": _fx.format_money(deal.get("price"), cur)}
    if shown and shown != cur:
        out["price_display"] = _fx.display_money(deal.get("price"), cur, shown)
        out["price_display_approximate"] = True
    return out


@mcp.tool
@_guard
def vinted_deals_list(
    status: str = "", min_grade: str = "", watchlist_id: str = "", limit: int = 25
) -> str:
    """List detected deals, newest first.

    Args:
        status: "new" | "evaluated" | "dismissed" | "expired".
                Empty string = any status.
        min_grade: Keep deals at least this good: A, B, C, D, F (empty = any).
        watchlist_id: Restrict to one watchlist.
        limit: Max rows to return (default 25).
    """
    uid = _resolve_user_id()
    deals = db.list_deals(
        uid,
        status=(status or "").strip() or None,
        min_grade=(min_grade or "").strip() or None,
        watchlist_id=(watchlist_id or "").strip() or None,
        limit=max(1, min(int(limit or 25), 200)),
        db_path=_db_path(),
    )
    shown = _shown_currency(uid)
    return _ok(count=len(deals), deals=[_with_price_text(d, shown) for d in deals],
               prices_shown_in=shown or "each listing's own currency")


@mcp.tool
@_guard
def vinted_deal_detail(deal_id_or_item_id: str) -> str:
    """Full detail for one deal (accepts a deal id like ``deal_ab12`` or a Vinted item id).

    Includes the Stage 1 grade/flags, Stage 2 verdict (if run), and the
    watchlist's price caps so the agent can decide without extra calls.
    """
    uid = _resolve_user_id()
    deal = _resolve_deal(uid, str(deal_id_or_item_id))
    watchlist = (
        db.get_watchlist(uid, deal["watchlist_id"], db_path=_db_path())
        if deal.get("watchlist_id")
        else None
    )
    caps = None
    deal_cur = _fx.resolve_currency(deal)
    if watchlist:
        # Snipe money in the deal's currency so the caps compare like with like.
        watchlist = _fx.localize_watchlist(watchlist, deal_cur)
        caps = {
            "watchlist_id": watchlist["id"],
            "name": watchlist.get("name"),
            "currency": deal_cur,
            "snipe_currency": watchlist.get("original_currency") or watchlist.get("currency") or "",
            "max_price": watchlist.get("max_price"),
            "min_price": watchlist.get("min_price"),
            "target_resale_price": watchlist.get("target_resale_price"),
            "min_grade": watchlist.get("min_grade"),
        }
    target = None
    if watchlist and watchlist.get("target_resale_price") and deal.get("price"):
        target = round(float(watchlist["target_resale_price"]) - float(deal["price"]), 2)
    return _ok(deal=_with_price_text(deal, _shown_currency(uid)), watchlist=caps, estimated_profit=target,
               estimated_profit_currency=deal_cur)


@mcp.tool
@_guard
def vinted_dismiss_deal(deal_id: str, reason: str = "dismissed_by_agent") -> str:
    """Dismiss a deal so it stops showing up as new (junk, fake, or overpriced).

    Args:
        deal_id: Deal id (``deal_...``) or the Vinted item id.
        reason: Free-text reason, stored in the audit log.
    """
    uid = _resolve_user_id()
    deal = _resolve_deal(uid, str(deal_id))
    updated = db.update_deal(uid, deal["id"], {"status": "dismissed"}, db_path=_db_path())
    db.log_audit(
        uid, "mcp_dismiss_deal", deal["id"], {"reason": reason, "item_id": deal.get("item_id")},
        db_path=_db_path(),
    )
    return _ok(deal=updated, reason=reason)


@mcp.tool
@_guard
def vinted_item_info(item_url: str) -> str:
    """Read-only live check of a Vinted item page: price, availability, seller, title.

    Safe: it only reads the page, with no side effects. OSS edition uses the built-in
    read-only item scraper.
    """
    url = str(item_url).strip()
    if not url:
        raise ValueError("item_url is required")
    if not url.startswith("http"):
        url = f"https://www.vinted.com/items/{_item_id_from_url(url)}"
    fallback = _legacy_item_info(url)
    return _j({"ok": _op_ok(fallback), "source": "oss_read_only_scrape", "item": fallback})


def _legacy_item_info(item_url: str) -> dict[str, Any]:
    """Minimal, dependency-free Vinted item scrape (kept as a read-only fallback)."""
    item_id = _item_id_from_url(item_url)
    try:
        req = urllib.request.Request(item_url, headers={"user-agent": UA})
        html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "item_id": item_id, "error": str(exc)}
    blob = html
    try:
        blob += "".join(
            re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S)
        ).encode().decode("unicode_escape", "replace")
    except Exception:  # noqa: BLE001
        pass
    out: dict[str, Any] = {"ok": True, "item_id": item_id, "url": item_url}
    m = re.search(r'"is_closed":(\w+)', blob)
    out["in_stock"] = m.group(1) == "false" if m else None
    m = re.search(r'"price":\{[^{}]*"amount":"?([\d.]+)', blob)
    out["price"] = float(m.group(1)) if m else None
    m = re.search(r'"itemId":\d+,"sellerId":(\d+)', blob) or re.search(r'"sellerId":(\d+)', blob)
    out["seller_id"] = m.group(1) if m else None
    m = re.search(r'"title":"([^"]{3,80})"', blob)
    out["title"] = m.group(1) if m else None
    if out["price"]:
        fee = max(0.30, round(out["price"] * 0.05, 2))
        out["estimated_total"] = round(out["price"] + fee + 0.70, 2)
    return out


@mcp.tool
@_guard
def vinted_evaluate_deal(deal_id: str, force_mode: str = "") -> str:
    """Run the Stage 2 (LLM) evaluation of a deal and return the Stage 1+2 breakdown.

    Args:
        deal_id: Deal id (``deal_...``) or the Vinted item id.
        force_mode: "" / "auto"   -> run Stage 2 only if it has not run yet
                    "stage1"      -> never call the model, just show Stage 1 + data
                    "stage2"/"both"/"force" -> always re-run Stage 2
    """
    uid = _resolve_user_id()
    deal = _resolve_deal(uid, str(deal_id))
    mode = (force_mode or "").strip().lower()
    if mode in ("", "auto"):
        should_stage2 = (deal.get("stage2_status") or "not_needed") not in (
            "done", "completed", "skipped", "ok"
        )
    elif mode in ("stage1", "off", "none", "skip"):
        should_stage2 = False
    else:
        should_stage2 = True

    watchlist = (
        db.get_watchlist(uid, deal["watchlist_id"], db_path=_db_path())
        if deal.get("watchlist_id")
        else None
    )
    out: dict[str, Any] = {
        "deal_id": deal["id"],
        "item_id": deal.get("item_id"),
        "url": deal.get("url"),
        "stage1": {
            "grade": deal.get("stage1_grade"),
            "score": deal.get("stage1_score"),
            "flags": deal.get("stage1_flags") or [],
            "min_grade_required": (watchlist or {}).get("min_grade"),
        },
        "stage2": deal.get("stage2_verdict") or {},
        "ran_stage2": False,
    }
    if watchlist:
        out["watchlist"] = {
            "id": watchlist["id"],
            "name": watchlist.get("name"),
            "max_price": watchlist.get("max_price"),
            "target_resale_price": watchlist.get("target_resale_price"),
            "detection_mode": watchlist.get("detection_mode"),
        }

    if not should_stage2:
        return _ok(**out)

    user = db.get_user(uid, db_path=_db_path()) or {}
    credits: dict[str, Any] | None = None
    if user.get("ai_credits_enabled"):
        credits = db.consume_ai_credit(uid, ref_id=deal["id"], db_path=_db_path())
        out["credits"] = credits

    from vinted_platform.detector import evaluate_deal_stage2

    verdict = _as_dict(evaluate_deal_stage2(uid, deal, watchlist, db_path=_db_path()))
    status = str(verdict.get("status") or verdict.get("stage2_status") or "done")
    try:
        db.update_deal(
            uid,
            deal["id"],
            {"stage2_status": status, "stage2_verdict": verdict},
            db_path=_db_path(),
        )
    except Exception:  # noqa: BLE001 - persistence is best effort
        pass
    out["stage2"] = verdict
    out["stage2_status"] = status
    out["ran_stage2"] = True
    return _ok(**out)


# --------------------------------------------------------------------------- #
# Accounts, AI settings and schedule
# --------------------------------------------------------------------------- #
@mcp.tool
@_guard
def vinted_accounts_list() -> str:
    """List this user's marketplace accounts (labels and status only).

    Raw cookies are NEVER returned: you only get ``cookie_count`` so you can
    tell whether a session is installed.
    """
    uid = _resolve_user_id()
    hidden = {"daily_spend_cap", "max_buys_per_hour", "dry_run"}
    accounts = [{k: v for k, v in _clean(acct).items() if k not in hidden} for acct in _list_accounts(uid)]
    return _ok(count=len(accounts), accounts=accounts)


@mcp.tool
@_guard
def vinted_account_health(account_id: str = "") -> str:
    """Test whether a stored Vinted session still works (login/cookie validity).

    Args:
        account_id: Account to test. Empty = the user's default first account.
    """
    uid = _resolve_user_id()
    acct = _require_account(uid, account_id)
    from vinted_platform.accounts import check_account_health

    result = _as_dict(check_account_health(uid, acct["id"], db_path=_db_path()))
    return _ok(account_id=acct["id"], label=acct.get("label"), health=result)








@mcp.tool
@_guard
def vinted_ai_settings(
    ai_mode: str = "",
    ai_credits_enabled: bool | None = None,
    ai_daily_check_cap: int | None = None,
    cloud_agent_enabled: bool | None = None,
) -> str:
    """Read or update this user's AI settings (never leaks the BYOK API key).

    Args:
        ai_mode: e.g. "agent", "byok", "in_house", "off". Empty = leave unchanged.
        ai_credits_enabled: Use Atlas in-house credits instead of your own key.
        ai_daily_check_cap: Max AI deal checks per day (0 = unlimited).
        cloud_agent_enabled: Allow the hosted cloud agent to review deals for you.
    """
    uid = _resolve_user_id()
    patch: dict[str, Any] = {}
    if (ai_mode or "").strip():
        patch["ai_mode"] = ai_mode.strip().lower()
    if ai_credits_enabled is not None:
        patch["ai_credits_enabled"] = bool(ai_credits_enabled)
    if ai_daily_check_cap is not None:
        if int(ai_daily_check_cap) < 0:
            raise ValueError("ai_daily_check_cap must be >= 0")
        patch["ai_daily_check_cap"] = int(ai_daily_check_cap)
    if cloud_agent_enabled is not None:
        patch["cloud_agent_enabled"] = bool(cloud_agent_enabled)

    user = db.get_user(uid, db_path=_db_path())
    if not user:
        raise ValueError(f"user not found: {uid}")
    if patch:
        user = db.update_user(uid, patch, db_path=_db_path()) or user
        db.log_audit(uid, "mcp_ai_settings", "", patch, db_path=_db_path())
    safe = _public_user(user)
    return _ok(
        updated=bool(patch),
        user_id=safe.get("id"),
        tier=safe.get("tier"),
        ai_mode=safe.get("ai_mode"),
        ai_credits_enabled=safe.get("ai_credits_enabled"),
        ai_credits_balance=safe.get("ai_credits_balance"),
        ai_daily_check_cap=safe.get("ai_daily_check_cap"),
        ai_checks_today=safe.get("ai_checks_today"),
        ai_checks_day=safe.get("ai_checks_day"),
        cloud_agent_enabled=safe.get("cloud_agent_enabled"),
        credits_source=safe.get("credits_source"),
        byok_configured=safe.get("byok_configured"),
        byok_model=safe.get("byok_model"),
        byok_base_url=safe.get("byok_base_url"),
        timezone=safe.get("timezone"),
        active_hours_enabled=safe.get("active_hours_enabled"),
        active_start_hour=safe.get("active_start_hour"),
        active_end_hour=safe.get("active_end_hour"),
    )


@mcp.tool
@_guard
def vinted_set_active_hours(
    enabled: bool,
    start_hour: int = 7,
    end_hour: int = 23,
    timezone: str = "America/Phoenix",
) -> str:
    """Restrict when the monitor/agent may act (quiet hours outside this window).

    Args:
        enabled: Enable the active-hours window.
        start_hour: Local start hour, 0-23.
        end_hour: Local end hour, 1-24 (may wrap past midnight, e.g. 22 -> 6).
        timezone: IANA timezone, e.g. "America/Phoenix".
    """
    uid = _resolve_user_id()
    start_hour = int(start_hour)
    end_hour = int(end_hour)
    if not 0 <= start_hour <= 23:
        raise ValueError("start_hour must be 0-23")
    if not 1 <= end_hour <= 24:
        raise ValueError("end_hour must be 1-24")
    if start_hour == end_hour:
        raise ValueError("start_hour and end_hour must differ")
    patch = {
        "active_hours_enabled": bool(enabled),
        "active_start_hour": start_hour,
        "active_end_hour": end_hour,
        "timezone": (timezone or "America/Phoenix").strip(),
    }
    user = db.update_user(uid, patch, db_path=_db_path())
    if not user:
        raise ValueError(f"user not found: {uid}")
    db.log_audit(uid, "mcp_set_active_hours", "", patch, db_path=_db_path())
    within: bool | None = None
    try:
        from vinted_platform.scheduler import is_within_active_hours

        allowed = is_within_active_hours(user)
        within = bool(allowed[0]) if isinstance(allowed, tuple) else bool(allowed)
    except Exception:  # noqa: BLE001 - scheduler is optional here
        within = None
    return _ok(
        enabled=user.get("active_hours_enabled"),
        start_hour=user.get("active_start_hour"),
        end_hour=user.get("active_end_hour"),
        timezone=user.get("timezone"),
        within_active_hours_now=within,
    )


# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #


# eBay and CJ automation tools are not part of the free build.






# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
def _safe_speed_plan(user: dict[str, Any], watchlists: list[dict[str, Any]]) -> dict[str, Any]:
    """Live poll plan from the scheduler, with a dependency-free fallback."""
    mode = str(CURRENT_MODE.get() or config.MODE or "selfhost").strip().lower()
    ctx_user = {**(user or {}), "mode": mode} if mode != "hosted" else (user or {})
    try:
        from vinted_platform.scheduler import compute_effective_poll_plan

        return _as_dict(compute_effective_poll_plan(ctx_user, watchlists or []))
    except Exception:
        tier = str((user or {}).get("tier") or "free").lower()
        defaults = {
            "free": (config.FREE_MAX_WATCHLISTS, config.FREE_MIN_POLL_SEC, config.FREE_RPM_BUDGET, 0),
            "pro": (config.PRO_MAX_WATCHLISTS, config.PRO_MIN_POLL_SEC, config.PRO_RPM_BUDGET, config.DEFAULT_PRO_MONTHLY_CREDITS),
            "turbo": (config.TURBO_MAX_WATCHLISTS, config.TURBO_MIN_POLL_SEC, config.TURBO_RPM_BUDGET, config.DEFAULT_TURBO_MONTHLY_CREDITS),
        }
        max_wl, min_poll, rpm, credits = defaults.get(tier, defaults["free"])
        active = [w for w in (watchlists or []) if w and w.get("enabled", True)]
        weights = [2.0 if w.get("priority") else 1.0 for w in active]
        total = sum(weights) or 0.0
        budget_sec = max(min_poll, math.ceil(60.0 * total / rpm)) if (rpm > 0 and total) else min_poll
        per = {w.get("id", i): budget_sec for i, w in enumerate(active)}
        return {
            "tier": tier,
            "max_watchlists": int(max_wl),
            "min_poll_sec": int(min_poll),
            "rpm_budget": float(rpm),
            "monthly_credits": int(credits),
            "autobuy_allowed": False,
            "ebay_comps_allowed": False,
            "label": tier.capitalize(),
            "active_watchlists": len(active),
            "effective_poll_sec": int(budget_sec),
            "priority_poll_sec": int(budget_sec),
            "used_rpm": round(sum(60.0 / s for s in per.values()), 2),
            "throttled": False,
            "slowdown_message": "",
            "upgrade_hint": "",
            "per_watchlist_sec": per,
        }








@mcp.tool
@_guard
def vinted_speed_status() -> str:
    """Report this user's exact live poll speed and RPM budget.

    Returns the tier's elastic RPM budget, the effective poll interval after
    spreading that budget across active (and priority) watchlists, and how
    much of the budget is currently used.
    """
    uid = _resolve_user_id()
    user = db.get_user(uid, db_path=_db_path()) or {"tier": "free", "id": uid}
    watchlists = db.list_watchlists(uid, db_path=_db_path())
    plan = _safe_speed_plan(user, watchlists)
    return _j({"ok": True, **plan})


# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #


















# --------------------------------------------------------------------------- #
# Remote Streamable HTTP app with per-user Bearer auth
# --------------------------------------------------------------------------- #
def _bearer_token(scope: dict[str, Any]) -> str:
    """Extract a token from ``Authorization: Bearer ...`` or ``?token=...``."""
    for name, value in scope.get("headers") or []:
        if name.lower() == b"authorization":
            raw = value.decode("latin-1").strip()
            parts = raw.split(None, 1)
            if len(parts) == 2 and parts[0].lower() in ("bearer", "token"):
                if parts[1].strip():
                    return parts[1].strip()
    qs = urllib.parse.parse_qs((scope.get("query_string") or b"").decode("latin-1"))
    token = (qs.get("token") or [""])[0].strip()
    if token:
        return token
    # Cloud clients sometimes send the token as a bare api key header.
    for name, value in scope.get("headers") or []:
        if name.lower() == b"x-mcp-token":
            return value.decode("latin-1").strip()
    return ""


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _is_loopback(host: str) -> bool:
    return (host or "").strip().lower() in ("127.0.0.1", "localhost", "::1")


class MCPBearerAuthMiddleware:
    """ASGI wrapper that authenticates each MCP request and pins the tenant.

    * ``selfhost`` mode: no token -> the self-host user (zero-friction local
      use); a token, when supplied, is still verified.
    * ``hosted`` mode: a valid ``vp_mcp_...`` token is mandatory (401 otherwise).

    Non-HTTP scopes (``lifespan``, ``websocket``) are forwarded untouched so
    FastMCP's Streamable HTTP session manager starts/stops correctly when this
    app is mounted inside a larger Starlette/FastAPI app.
    """

    def __init__(
        self,
        app: Any,
        *,
        db_path: str | Path | None = None,
        mode: str | None = None,
        exempt_paths: tuple[str, ...] = ("/healthz", "/health"),
        require_token: bool | None = None,
    ) -> None:
        self.app = app
        self.db_path = db_path
        self.mode = (mode or config.MODE or "selfhost").strip().lower()
        # Self-host normally lets a tokenless request in (local use). When the
        # server is reachable from outside, a token must always be sent.
        self.require_token = _env_flag("ATLAS_MCP_REQUIRE_TOKEN") if require_token is None else bool(require_token)
        self.exempt_paths = tuple(exempt_paths)
        # Let `lifespan=wrapped.lifespan` work (Starlette/FastAPI mounting).
        self.lifespan = getattr(app, "lifespan", None)

    def __getattr__(self, name: str) -> Any:
        if name in ("app",) or name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.__dict__["app"], name)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or "/"
        if path in self.exempt_paths:
            mode_tok = CURRENT_MODE.set(self.mode)
            db_tok = CURRENT_DB_PATH.set(str(self.db_path) if self.db_path is not None else None)
            try:
                await self.app(scope, receive, send)
            finally:
                CURRENT_MODE.reset(mode_tok)
                CURRENT_DB_PATH.reset(db_tok)
            return

        token = _bearer_token(scope)
        user: dict[str, Any] | None = None
        if token:
            try:
                user = db.get_user_by_mcp_token(token, self.db_path)
            except Exception:  # noqa: BLE001 - auth failure must never 500 the app
                user = None
        elif self.mode == "selfhost" and not self.require_token:
            try:
                user = db.ensure_selfhost_user(self.db_path)
            except Exception:  # noqa: BLE001
                user = None

        if not user:
            await _reject(send)
            return

        user_tok = CURRENT_USER_ID.set(user["id"])
        db_tok = CURRENT_DB_PATH.set(str(self.db_path) if self.db_path is not None else None)
        mode_tok = CURRENT_MODE.set(self.mode)
        try:
            await self.app(scope, receive, send)
        finally:
            CURRENT_MODE.reset(mode_tok)
            CURRENT_USER_ID.reset(user_tok)
            CURRENT_DB_PATH.reset(db_tok)


async def _reject(send: Any, status: int = 401, error: str = "invalid_or_missing_mcp_token") -> None:
    body = json.dumps({"ok": False, "error": error}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("latin-1")),
        (b"www-authenticate", b'Bearer realm="atlas-vinted"'),
        (b"cache-control", b"no-store"),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


@mcp.custom_route("/healthz", methods=["GET"])
async def _healthz(request: Any) -> Any:  # pragma: no cover - trivial
    from starlette.responses import JSONResponse

    try:
        tool_count = len(await mcp.list_tools())
    except Exception:
        tool_count = 0
    runtime_mode = str(CURRENT_MODE.get() or config.MODE or "selfhost").strip().lower()
    return JSONResponse(
        {
            "ok": True,
            "service": "atlas-vinted-mcp",
            "mode": runtime_mode,
            "tools": tool_count,
        }
    )


def create_mcp_http_app(
    db_path: str | Path | None = None,
    *,
    mode: str | None = None,
    require_token: bool | None = None,
) -> Any:
    """Build the remote MCP ASGI app: Streamable HTTP + per-user Bearer auth.

    Mount it in a Starlette/FastAPI app like::

        mcp_app = create_mcp_http_app()
        app = Starlette(routes=[Mount("/", app=mcp_app)], lifespan=mcp_app.lifespan)
    """
    inner = mcp.http_app(path="/", stateless_http=True, transport="http")
    return MCPBearerAuthMiddleware(inner, db_path=db_path, mode=mode, require_token=require_token)


def serve_http(
    host: str = config.HOST,
    port: int = 8781,
    db_path: str | Path | None = None,
    mode: str | None = None,
    require_token: bool | None = None,
) -> None:
    """Run the remote MCP server with uvicorn (Bearer-auth protected)."""
    import uvicorn

    uvicorn.run(
        create_mcp_http_app(db_path=db_path, mode=mode, require_token=require_token),
        host=host,
        port=int(port),
        log_level="info",
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="vinted-mcp",
        description="Atlas Vinted MCP server (stdio for local agents, HTTP for cloud agents).",
    )
    parser.add_argument(
        "--transport", choices=("stdio", "http"), default="stdio", help="stdio (default) or http"
    )
    parser.add_argument("--host", default=config.HOST, help="HTTP bind host (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8781, help="HTTP bind port (default 8781)")
    parser.add_argument("--db-path", default=None, help="Override the SQLite DB path")
    parser.add_argument("--mode", choices=("selfhost", "hosted"), default=None,
                        help="Override VINTED_MODE for token enforcement")
    parser.add_argument("--require-token", action="store_true",
                        help="Reject requests without a valid token even in self-host mode "
                             "(always on when --host is not a loopback address)")
    parser.add_argument("--show-token", action="store_true",
                        help="Print the MCP token of this Atlas and exit")
    parser.add_argument("--rotate-token", action="store_true",
                        help="Replace the MCP token with a new one, print it and exit")
    args = parser.parse_args(argv)

    if args.rotate_token:
        user = db.ensure_selfhost_user(args.db_path)
        print(db.rotate_mcp_token(user["id"], args.db_path))
        return

    if args.show_token:
        user = db.ensure_selfhost_user(args.db_path)
        print(user["mcp_token"])
        return

    if args.transport == "http":
        require = bool(args.require_token) or not _is_loopback(args.host) or _env_flag("ATLAS_MCP_REQUIRE_TOKEN")
        print(
            f"[atlas-vinted-mcp] Streamable HTTP on http://{args.host}:{args.port}/ "
            f"(mode={args.mode or config.MODE}, token {'required' if require else 'optional'})",
            file=sys.stderr,
            flush=True,
        )
        serve_http(host=args.host, port=args.port, db_path=args.db_path, mode=args.mode,
                   require_token=require)
        return

    if args.db_path:
        CURRENT_DB_PATH.set(str(args.db_path))
    mcp.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
