# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Atlas AI client: how a local Atlas install talks to the hosted Atlas AI gateway.

Ships everywhere (including the open-source export) and never imports the gateway.
It only knows the gateway's public machine API under ``ATLAS_AI_BASE_URL``:

* ``GET  /packs``     credit packs, per-task costs, trial availability
* ``GET  /balance``   balance for a key (free; used by status and Test connection)
* ``POST /checkout``  start a purchase tied to the hash of a local claim secret
* ``POST /claim``     exchange session id + claim secret for the key (once)
* ``POST /trial``     a small free trial key
* ``POST /handoff``   exchange a one-use code from the public buy page for the key

The plain key is stored server-side in its own slot (table ``atlas_ai_client_keys``),
separate from the user's own bring-your-own key in ``users.byok_api_key``, and is never
returned to the browser. The provider select only chooses which of the two is used.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from vinted_platform import config, db

PROVIDER_ID = "atlas"
KEY_PREFIX = "atl_ai_"
STATUS_CACHE_SEC = 20.0
CATALOG_CACHE_SEC = 300.0

# Friendly copy for each stable error code (chat stream, photo verify, settings).
ERROR_MESSAGES: dict[str, str] = {
    "atlas_ai_no_credits": "Not enough credits for this request. Top up in Settings → AI model.",
    "atlas_ai_key_invalid": "Atlas AI did not accept this key. Check it in Settings, AI model.",
    "atlas_ai_unreachable": "Atlas AI could not be reached. Try again in a minute.",
    "atlas_ai_rate_limited": "Atlas AI is getting too many requests from you. Wait a moment and try again.",
    "atlas_ai_request_rejected": "Atlas AI could not process this request.",
    "atlas_ai_key_on_hold": "This Atlas AI key is on hold while a payment dispute is open. It will work again once the dispute is settled.",
    "atlas_ai_key_format": "That does not look like an Atlas AI key. A key starts with atl_ai_ and is 50 characters long. Copy the whole key and paste it again.",
    "atlas_ai_key_blocked": "This Atlas AI key has been blocked. Contact support.",
}

# Which kind of call a request is, said through the model id. The gateway sets the price.
CHAT_MODEL = "atlas-auto"
PHOTO_CHECK_MODEL = "atlas-photo-check"


def request_cost(costs: dict[str, Any] | None, *, task: str = "chat", images: int = 0) -> int:
    """Credits one call will cost, from the ``costs`` in :func:`status` (same rule as the gateway).

    A photo check is one flat price. A chat reply costs the chat price plus the photo-check
    price for each image attached to it.
    """
    costs = costs or {}
    photo = int(costs.get("photo_check", 1) or 1)
    if task == "photo_check":
        return photo
    return int(costs.get("chat", 5) or 5) + photo * max(0, int(images or 0))


def pack_covers(pack: dict[str, Any], costs: dict[str, Any] | None = None) -> dict[str, int]:
    """``{"photo_checks": X, "chat_replies": Y}`` for "X photo checks and Y chat replies".

    The gateway sends it with each pack. For a gateway that does not, the same rule is applied
    here: half the credits at the photo-check price, half at the chat price, each rounded down
    to two leading digits. One shared balance either way; this only describes it.
    """
    given = pack.get("covers") if isinstance(pack, dict) else None
    if isinstance(given, dict):
        try:
            return {"photo_checks": int(given["photo_checks"]), "chat_replies": int(given["chat_replies"])}
        except (KeyError, TypeError, ValueError):
            pass
    costs = costs or {}

    def clean(n: float) -> int:
        n = int(n)
        if n < 100:
            return n
        step = 10 ** (len(str(n)) - 2)
        return n // step * step

    try:
        half = int((pack or {}).get("credits") or 0) / 2
    except (TypeError, ValueError):
        half = 0
    return {"photo_checks": clean(half / max(1, int(costs.get("photo_check", 1) or 1))),
            "chat_replies": clean(half / max(1, int(costs.get("chat", 5) or 5)))}


class AtlasAIError(RuntimeError):
    """A failed Atlas AI call with a stable ``atlas_code`` (never contains the key)."""

    def __init__(self, atlas_code: str, status: int = 0, detail: str = "") -> None:
        self.atlas_code = atlas_code
        self.status = int(status or 0)
        self.detail = detail
        super().__init__(ERROR_MESSAGES.get(atlas_code, atlas_code))

    @property
    def friendly(self) -> str:
        return ERROR_MESSAGES.get(self.atlas_code, self.atlas_code)


# --------------------------------------------------------------------------- basics
def is_atlas_key(key: Any) -> bool:
    return str(key or "").strip().startswith(KEY_PREFIX)


_PASTED_KEY_RE = re.compile(r"(?<![A-Za-z0-9_-])atl_ai_[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])")
_PASTE_JUNK_RE = re.compile(r"[\s\u200b-\u200f\u2028-\u202f\u2060\ufeff\u00a0]+")


def clean_pasted_key(raw: Any) -> str:
    """The Atlas AI key inside whatever was pasted, or ``''`` when there is none.

    People paste keys with quotes, spaces, line breaks (a key wrapped over two lines in an
    email), a label in front ("Key: atl_ai_...") or invisible characters around them. All of
    that is tolerated; what comes back is exactly the key.
    """
    text = str(raw or "")[:2000]
    for candidate in (text, _PASTE_JUNK_RE.sub("", text)):
        found = _PASTED_KEY_RE.findall(candidate)
        if len(set(found)) == 1:
            return found[0]
    return ""


def key_hint(key: Any) -> str:
    k = str(key or "").strip()
    return f"{KEY_PREFIX}…{k[-4:]}" if is_atlas_key(k) and len(k) > len(KEY_PREFIX) + 4 else ""


def gateway_base() -> str:
    return str(getattr(config, "ATLAS_AI_BASE_URL", "") or "https://api.resellatlas.com/v1").rstrip("/")


def buy_url() -> str:
    base = gateway_base()
    root = base[: -len("/v1")] if base.endswith("/v1") else base
    return f"{root}/atlas-ai"


def find_key_url() -> str:
    """The gateway's "Find my key" page, worked out from its address (used until it tells us)."""
    return f"{buy_url()}/find-key"


def _timeout() -> float:
    try:
        return max(1.0, float(getattr(config, "ATLAS_AI_CLIENT_TIMEOUT_SEC", 4) or 4))
    except (TypeError, ValueError):
        return 4.0


def map_status(status: int, gateway_code: str = "") -> str:
    """HTTP status (+ gateway code) -> stable client error code."""
    code = str(gateway_code or "")
    if code == "key_on_hold":
        return "atlas_ai_key_on_hold"
    if code == "key_blocked":
        return "atlas_ai_key_blocked"
    if status == 402 or code == "insufficient_credits":
        return "atlas_ai_no_credits"
    if status in (401, 403) or code == "invalid_api_key":
        return "atlas_ai_key_invalid"
    if status == 429:
        return "atlas_ai_rate_limited"
    if 400 <= status < 500 and status not in (408,):
        return "atlas_ai_request_rejected"
    return "atlas_ai_unreachable"


def map_exception(exc: BaseException) -> AtlasAIError:
    """Turn any transport failure from an Atlas AI call into an :class:`AtlasAIError`."""
    if isinstance(exc, AtlasAIError):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        gw_code = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace") or "{}")
            err = payload.get("error") if isinstance(payload, dict) else None
            gw_code = str(err.get("code") if isinstance(err, dict) else err or "")
        except Exception:  # noqa: BLE001
            pass
        return AtlasAIError(map_status(int(exc.code), gw_code), int(exc.code))
    code = getattr(exc, "code", None)
    if isinstance(code, int) and 100 <= code < 600:
        return AtlasAIError(map_status(code), code)
    return AtlasAIError("atlas_ai_unreachable", 0, type(exc).__name__)


# --------------------------------------------------------------------------- transport
def _http(method: str, url: str, body: dict[str, Any] | None, headers: dict[str, str],
          timeout: float) -> tuple[int, dict[str, Any]]:
    """Single network seam (tests replace it). Returns ``(status, json)``; raises on no response."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - operator-configured gateway
            raw = resp.read().decode("utf-8", "replace")
            status = int(resp.status)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = exc.read().decode("utf-8", "replace")
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except ValueError:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def _call(method: str, path: str, body: dict[str, Any] | None = None, *, key: str = "",
          timeout: float | None = None) -> dict[str, Any]:
    headers = {"accept": "application/json", "user-agent": "atlas-local/1.0"}
    if body is not None:
        headers["content-type"] = "application/json"
    if key:
        headers["authorization"] = f"Bearer {key}"
    try:
        status, payload = _http(method, f"{gateway_base()}{path}", body, headers, timeout or _timeout())
    except Exception as exc:  # noqa: BLE001 - network down, DNS, TLS, timeout
        raise AtlasAIError("atlas_ai_unreachable", 0, type(exc).__name__) from exc
    if 200 <= status < 300:
        return payload
    err = payload.get("error")
    gw_code = str(err.get("code") if isinstance(err, dict) else err or "")
    exc = AtlasAIError(map_status(status, gw_code), status, gw_code)
    exc.gateway_code = gw_code  # type: ignore[attr-defined]
    raise exc


# --------------------------------------------------------------------------- caches
_LOCK = threading.Lock()
_CATALOG: dict[str, Any] = {}
_BALANCES: dict[str, tuple[float, dict[str, Any] | None, str]] = {}


def clear_cache() -> None:
    with _LOCK:
        _CATALOG.clear()
        _BALANCES.clear()


def catalog(*, force: bool = False) -> tuple[dict[str, Any] | None, str]:
    """``(catalog, error_code)``; catalog is None when the gateway is unreachable."""
    base = gateway_base()
    now = time.monotonic()
    with _LOCK:
        hit = _CATALOG.get(base)
        if hit and not force and now - hit[0] < (CATALOG_CACHE_SEC if hit[1] else 15.0):
            return hit[1], hit[2]
    try:
        data = _call("GET", "/packs")
        result: tuple[dict[str, Any] | None, str] = (data, "")
    except AtlasAIError as exc:
        result = (None, exc.atlas_code)
    with _LOCK:
        _CATALOG[base] = (now, result[0], result[1])
    return result


def balance(key: str, *, force: bool = False) -> tuple[dict[str, Any] | None, str]:
    """``(balance_payload, error_code)`` for a key, cached briefly. Free on the gateway."""
    digest = hashlib.sha256(f"{gateway_base()}|{key}".encode("utf-8")).hexdigest()
    now = time.monotonic()
    with _LOCK:
        hit = _BALANCES.get(digest)
        if hit and not force and now - hit[0] < STATUS_CACHE_SEC:
            return hit[1], hit[2]
    try:
        data = _call("GET", "/balance", key=key)
        result: tuple[dict[str, Any] | None, str] = (data, "")
    except AtlasAIError as exc:
        result = (None, exc.atlas_code)
    with _LOCK:
        _BALANCES[digest] = (now, result[0], result[1])
        if len(_BALANCES) > 2000:
            _BALANCES.clear()
    return result


def forget_balance(key: str) -> None:
    """Drop the cached balance for a key (call after a paid call so the next status is fresh)."""
    digest = hashlib.sha256(f"{gateway_base()}|{key}".encode("utf-8")).hexdigest()
    with _LOCK:
        _BALANCES.pop(digest, None)


def check_key(key: str) -> dict[str, Any]:
    """Test connection without spending a credit. Raises :class:`AtlasAIError`."""
    return _call("GET", "/balance", key=key, timeout=max(_timeout(), 10.0))


# --------------------------------------------------------------------------- local state
_STATE_SQL = (
    "CREATE TABLE IF NOT EXISTS atlas_ai_client_claims ("
    "session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, claim_secret TEXT NOT NULL, "
    "pack_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, claimed_at REAL)",
    "CREATE TABLE IF NOT EXISTS atlas_ai_client_state ("
    "user_id TEXT PRIMARY KEY, trial_claimed_at REAL, last_claim_at REAL)",
    # The Atlas AI key slot: one per user, never the same place as the user's own key.
    "CREATE TABLE IF NOT EXISTS atlas_ai_client_keys ("
    "user_id TEXT PRIMARY KEY, api_key TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL)",
)


def _state_conn(db_path: Path | str | None):
    return db.connect(db_path)


def _ensure_state(conn: Any) -> None:
    for sql in _STATE_SQL:
        conn.execute(sql)


def _trial_used_locally(user_id: str, db_path: Path | str | None) -> bool:
    try:
        with _state_conn(db_path) as conn:
            _ensure_state(conn)
            row = conn.execute("SELECT trial_claimed_at FROM atlas_ai_client_state WHERE user_id=?",
                               (str(user_id),)).fetchone()
        return bool(row and row[0])
    except Exception:  # noqa: BLE001
        return False


def stored_key(user_id: Any, db_path: Path | str | None = None) -> str:
    """The Atlas AI key saved for this user ('' when none). Never raises."""
    if not user_id:
        return ""
    try:
        with _state_conn(db_path) as conn:
            _ensure_state(conn)
            row = conn.execute("SELECT api_key FROM atlas_ai_client_keys WHERE user_id=?",
                               (str(user_id),)).fetchone()
        key = str(row[0] or "").strip() if row else ""
        return key if is_atlas_key(key) else ""
    except Exception:  # noqa: BLE001
        return ""


def save_key(user_id: Any, key: str, db_path: Path | str | None = None) -> None:
    """Put a key in the Atlas AI slot (``''`` clears it). Leaves ``users.byok_api_key`` alone."""
    k = str(key or "").strip()
    with _state_conn(db_path) as conn:
        _ensure_state(conn)
        if k:
            conn.execute(
                "INSERT INTO atlas_ai_client_keys (user_id, api_key, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET api_key=excluded.api_key, updated_at=excluded.updated_at",
                (str(user_id), k, time.time()),
            )
        else:
            conn.execute("DELETE FROM atlas_ai_client_keys WHERE user_id=?", (str(user_id),))
    clear_cache()


def migrate_legacy_key(user: dict[str, Any] | None, db_path: Path | str | None = None) -> dict[str, Any] | None:
    """Move an ``atl_ai_`` key that older versions saved in ``users.byok_api_key`` to the Atlas slot.

    Returns the (possibly updated) user. The old version always routed such a key to Atlas AI,
    so the provider is set to ``atlas`` too. Never raises.
    """
    if not user or not user.get("id"):
        return user
    legacy = str(user.get("byok_api_key") or "").strip()
    if not is_atlas_key(legacy):
        return user
    try:
        from vinted_platform import detector

        if not stored_key(user["id"], db_path):
            save_key(user["id"], legacy, db_path)
        updated = db.update_user(user["id"], {"byok_api_key": ""}, db_path=db_path) or {**user, "byok_api_key": ""}
        detector.save_user_prefs(user["id"], {"ai_provider": PROVIDER_ID}, db_path=db_path)
        return updated
    except Exception:  # noqa: BLE001
        return user


def user_key(user: dict[str, Any] | None, db_path: Path | str | None = None) -> str:
    """The Atlas AI key for this user: an explicit ``atlas_ai_key`` on the dict, else the slot,
    else a legacy ``atl_ai_`` key still sitting in ``byok_api_key``."""
    user = user or {}
    if "atlas_ai_key" in user:
        key = str(user.get("atlas_ai_key") or "").strip()
        return key if is_atlas_key(key) else ""
    key = stored_key(user.get("id"), db_path) if user.get("id") else ""
    if not key:
        legacy = str(user.get("byok_api_key") or "").strip()
        key = legacy if is_atlas_key(legacy) else ""
    return key


def _store_key(user: dict[str, Any], key: str, db_path: Path | str | None, *, event: str) -> dict[str, Any]:
    """Save the key in the Atlas AI slot and select Atlas AI. The user's own key is untouched."""
    from vinted_platform import detector

    save_key(user["id"], key, db_path)
    updated = migrate_legacy_key(db.get_user(user["id"], db_path=db_path) or user, db_path) or user
    detector.save_user_prefs(user["id"], {"ai_provider": PROVIDER_ID}, db_path=db_path)
    db.log_audit(user["id"], event, user["id"], {"key_hint": key_hint(key)}, db_path=db_path)
    clear_cache()
    return updated


# --------------------------------------------------------------------------- local endpoints
def _user_key(user: dict[str, Any] | None, db_path: Path | str | None = None) -> str:
    return user_key(user, db_path)


def _usage_view(raw: Any) -> dict[str, Any] | None:
    """The gateway's ``usage`` object, numbers only, or None when it sent none (an older gateway)."""
    if not isinstance(raw, dict):
        return None

    def num(value: Any) -> int:
        return int(value) if type(value) in (int, float) and 0 <= value < 1e12 else 0

    def part(value: Any) -> dict[str, int]:
        value = value if isinstance(value, dict) else {}
        return {"requests": num(value.get("requests")), "credits": num(value.get("credits"))}

    return {"days": num(raw.get("days")) or 30, "requests": num(raw.get("requests")),
            "credits_spent": num(raw.get("credits_spent")),
            "photo_checks": part(raw.get("photo_checks")), "chat_replies": part(raw.get("chat_replies"))}


def status(user: dict[str, Any] | None, prefs: dict[str, Any] | None = None, *,
           db_path: Path | str | None = None, force: bool = False) -> dict[str, Any]:
    """The ``GET /api/atlas-ai/status`` payload. Never raises."""
    user = user or {}
    try:
        from vinted_platform import detector

        selected = detector.effective_ai_provider(user, prefs or {}, db_path=db_path) == PROVIDER_ID
    except Exception:  # noqa: BLE001
        selected = str((prefs or {}).get("ai_provider") or "") == PROVIDER_ID
    key = _user_key(user, db_path)
    out: dict[str, Any] = {
        "selected": bool(selected),
        "has_key": bool(key),
        "key_hint": key_hint(key),
        "balance": None,
        "low": False,
        "on_hold": False,
        "pending_checkout": _pending_checkout(user.get("id", ""), db_path),
        "reachable": False,
        "error": "",
        "packs": [],
        "costs": {"photo_check": 1, "chat": 5},
        "credits_expire": False,
        "blocked": False,
        # The buyer's own spending over the last 30 days, as the gateway counts it (None = not known).
        "usage": None,
        "trial": {"available": False, "credits": 0},
        "checkout_available": False,
        "buy_url": buy_url(),
        # Where a buyer recovers a lost key. The gateway's own answer replaces this below;
        # empty means the gateway cannot look purchases up, so no link should be shown.
        "find_key_url": find_key_url(),
    }
    try:
        cat, cat_err = catalog(force=force)
        if cat:
            out["reachable"] = True
            # Packs are only offered when the gateway can actually sell them (payments configured).
            out["checkout_available"] = cat.get("checkout_available") is not False
            if isinstance(cat.get("costs"), dict):
                out["costs"] = {k: int(cat["costs"].get(k, v)) for k, v in out["costs"].items()}
            out["credits_expire"] = bool(cat.get("credits_expire", False))
            fk = cat.get("find_key_url")
            if isinstance(fk, str) and (not fk or (fk.startswith(("https://", "http://")) and len(fk) <= 300)):
                out["find_key_url"] = fk
            out["packs"] = [
                {**{k: p.get(k) for k in ("id", "label", "credits", "price_cents", "currency", "popular")},
                 "covers": pack_covers(p, out["costs"]),
                 # What the gateway says about value. Passed through as given, never worked out here.
                 "credits_per_dollar": p.get("credits_per_dollar"),
                 "extra_per_dollar_pct": p.get("extra_per_dollar_pct"),
                 "credits_expire": bool(p.get("credits_expire", out["credits_expire"]))}
                for p in (cat.get("packs") or []) if isinstance(p, dict)
            ] if out["checkout_available"] else []
            trial = cat.get("trial") if isinstance(cat.get("trial"), dict) else {}
            out["trial"] = {
                "available": bool(trial.get("enabled")) and not key and not _trial_used_locally(user.get("id", ""), db_path),
                "credits": int(trial.get("credits") or 0),
            }
        else:
            out["error"] = cat_err or "atlas_ai_unreachable"
        if key:
            bal, bal_err = balance(key, force=force)
            if bal is not None:
                out["reachable"] = True
                out["balance"] = int(bal.get("balance") or 0)
                out["low"] = bool(bal.get("low"))
                out["on_hold"] = bool(bal.get("on_hold")) or str(bal.get("status") or "") == "disputed"
                out["key_hint"] = str(bal.get("key_hint") or out["key_hint"])
                out["usage"] = _usage_view(bal.get("usage"))
                if out["error"] == "atlas_ai_unreachable":
                    out["error"] = ""
            else:
                out["error"] = bal_err or "atlas_ai_unreachable"
                out["blocked"] = bal_err == "atlas_ai_key_blocked"
                if bal_err and bal_err != "atlas_ai_unreachable":
                    out["reachable"] = True
    except Exception:  # noqa: BLE001 - status must never raise
        out["error"] = out["error"] or "atlas_ai_unreachable"
    return out


def start_checkout(user: dict[str, Any], pack_id: str, origin: str, *,
                   db_path: Path | str | None = None) -> dict[str, Any]:
    """Create a gateway checkout tied to a fresh local claim secret. Returns ``{url}``."""
    pid = str(pack_id or "").strip()[:32]
    if not pid:
        raise AtlasAIError("atlas_ai_invalid_pack", 400)
    secret = secrets.token_urlsafe(32)
    base = str(origin or "").rstrip("/")
    body = {
        "pack_id": pid,
        "claim_secret_hash": hashlib.sha256(secret.encode("utf-8")).hexdigest(),
        # The id goes in the query string, before the #, so it survives whatever a payment page
        # appends to the address on the way back.
        "return_url": f"{base}/app?atlas_session={{CHECKOUT_SESSION_ID}}#settings/ai",
        "cancel_url": f"{base}/app?atlas_checkout=cancelled#settings/ai",
    }
    key = _user_key(user, db_path)
    try:
        res = _call("POST", "/checkout", body, key=key, timeout=max(_timeout(), 20.0))
    except AtlasAIError as exc:
        gw = getattr(exc, "gateway_code", "")
        if gw == "invalid_pack":
            raise AtlasAIError("atlas_ai_invalid_pack", 400) from exc
        if gw == "invalid_return_url":
            raise AtlasAIError("atlas_ai_return_url_rejected", 400) from exc
        if gw == "key_on_hold":
            raise AtlasAIError("atlas_ai_key_on_hold", 403) from exc
        if gw in ("atlas_ai_checkout_unavailable", "atlas_ai_not_configured") or exc.status == 503:
            raise AtlasAIError("atlas_ai_checkout_unavailable", 503) from exc
        raise
    url = str(res.get("url") or "")
    sid = str(res.get("session_id") or "")
    if not url.startswith("https://") and not url.startswith("http://") or not sid:
        raise AtlasAIError("atlas_ai_checkout_unavailable", 502)
    with _state_conn(db_path) as conn:
        _ensure_state(conn)
        conn.execute(
            "INSERT OR REPLACE INTO atlas_ai_client_claims (session_id, user_id, claim_secret, pack_id, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (sid, str(user["id"]), secret, pid, time.time()),
        )
        conn.execute("DELETE FROM atlas_ai_client_claims WHERE created_at < ?", (time.time() - 7 * 86400,))
    # session_id lets the tab that started the purchase poll claim() until the payment lands.
    return {"url": url, "session_id": sid}


PENDING_CHECKOUT_SEC = 30 * 60


def _pending_checkout(user_id: Any, db_path: Path | str | None) -> dict[str, Any] | None:
    """The newest checkout this user started and has not claimed yet (None when there is none)."""
    if not user_id:
        return None
    try:
        with _state_conn(db_path) as conn:
            _ensure_state(conn)
            row = conn.execute(
                "SELECT session_id, pack_id, created_at FROM atlas_ai_client_claims "
                "WHERE user_id=? AND claimed_at IS NULL AND created_at > ? ORDER BY created_at DESC LIMIT 1",
                (str(user_id), time.time() - PENDING_CHECKOUT_SEC)).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    return {"session_id": str(row[0]), "pack_id": str(row[1]), "age_sec": int(max(0, time.time() - float(row[2])))}


def claim(user: dict[str, Any], session_id: str, *, db_path: Path | str | None = None) -> dict[str, Any]:
    """Exchange a finished checkout for the key, store it, return status + claim info."""
    sid = str(session_id or "").strip()[:255]
    if not sid:
        raise AtlasAIError("atlas_ai_claim_failed", 400)
    with _state_conn(db_path) as conn:
        _ensure_state(conn)
        row = conn.execute(
            "SELECT claim_secret, claimed_at FROM atlas_ai_client_claims WHERE session_id=? AND user_id=?",
            (sid, str(user["id"])),
        ).fetchone()
    if not row:
        raise AtlasAIError("atlas_ai_claim_failed", 404)
    if row[1]:  # already claimed here (e.g. the page was reloaded with the same session id)
        return {**status(user, None, db_path=db_path, force=True), "claimed": True, "credits_added": 0,
                "already_claimed": True}
    try:
        res = _call("POST", "/claim", {"session_id": sid, "claim_secret": row[0]}, timeout=max(_timeout(), 20.0))
    except AtlasAIError as exc:
        gw = getattr(exc, "gateway_code", "")
        if gw == "payment_pending":
            raise AtlasAIError("atlas_ai_payment_pending", 409) from exc
        if gw == "already_claimed" and _user_key(user, db_path):
            return {**status(user, None, db_path=db_path, force=True), "claimed": True, "credits_added": 0,
                    "already_claimed": True}
        if exc.atlas_code == "atlas_ai_unreachable":
            raise
        raise AtlasAIError("atlas_ai_claim_failed", 400, gw) from exc
    key = str(res.get("key") or "")
    if not is_atlas_key(key):
        raise AtlasAIError("atlas_ai_claim_failed", 502)
    updated = _store_key(user, key, db_path, event="atlas_ai.claim")
    with _state_conn(db_path) as conn:
        _ensure_state(conn)
        # Forget the secret; keep the row so a repeat of the same claim is recognised.
        conn.execute("UPDATE atlas_ai_client_claims SET claim_secret='', claimed_at=? WHERE session_id=?",
                     (time.time(), sid))
        conn.execute(
            "INSERT INTO atlas_ai_client_state (user_id, last_claim_at) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET last_claim_at=excluded.last_claim_at",
            (str(user["id"]), time.time()),
        )
    from vinted_platform import detector

    prefs = detector.load_user_prefs(user["id"], db_path=db_path)
    return {**status(updated, prefs, db_path=db_path, force=True), "claimed": True,
            "credits_added": int(res.get("credits_added") or 0), "topped_up": bool(res.get("topped_up"))}


def handoff(user: dict[str, Any], code: str, *, replace: bool = False,
            db_path: Path | str | None = None) -> dict[str, Any]:
    """Install a key bought on the public page from its one-use hand-off code. The key never
    reaches the browser.

    A key already saved here is not overwritten unless ``replace`` is true: the caller must
    ask the person first (``atlas_ai_handoff_would_replace``). The code is not used up by
    that refusal.
    """
    c = str(code or "").strip()[:200]
    if not c:
        raise AtlasAIError("atlas_ai_handoff_invalid", 400)
    if _user_key(user, db_path) and not replace:
        raise AtlasAIError("atlas_ai_handoff_would_replace", 409)
    try:
        res = _call("POST", "/handoff", {"code": c}, timeout=max(_timeout(), 20.0))
    except AtlasAIError as exc:
        if exc.atlas_code == "atlas_ai_unreachable":
            raise
        raise AtlasAIError("atlas_ai_handoff_invalid", 400, getattr(exc, "gateway_code", "")) from exc
    key = str(res.get("key") or "")
    if not is_atlas_key(key):
        raise AtlasAIError("atlas_ai_handoff_invalid", 502)
    updated = _store_key(user, key, db_path, event="atlas_ai.handoff")
    from vinted_platform import detector

    prefs = detector.load_user_prefs(user["id"], db_path=db_path)
    return {**status(updated, prefs, db_path=db_path, force=True), "claimed": True,
            "credits_added": int(res.get("credits_added") or 0)}


def install_key(user: dict[str, Any], raw: Any, *, db_path: Path | str | None = None) -> dict[str, Any]:
    """Paste a key: the way of installing one that always works, wherever it was bought.

    The pasted text is cleaned (:func:`clean_pasted_key`), checked with the gateway for free,
    then saved. Each way it can fail has its own code:

    * ``atlas_ai_key_format``: what was pasted contains no Atlas AI key.
    * ``atlas_ai_key_invalid``: it has the shape of a key but the gateway does not know it.
    * ``atlas_ai_key_blocked``: the key exists and has been blocked.
    * ``atlas_ai_unreachable``: the gateway could not be asked. If no key is saved yet the
      pasted one is saved anyway (``verified: false``) and checked on first use; a key that
      is already saved is never replaced by one that could not be checked.
    """
    key = clean_pasted_key(raw)
    if not key:
        raise AtlasAIError("atlas_ai_key_format", 400)
    verified, bal = True, {}
    try:
        bal = check_key(key)
    except AtlasAIError as exc:
        if exc.atlas_code in ("atlas_ai_key_invalid", "atlas_ai_key_blocked"):
            raise AtlasAIError(exc.atlas_code, 400, getattr(exc, "gateway_code", "")) from exc
        current = _user_key(user, db_path)
        if current and current != key:
            raise AtlasAIError("atlas_ai_unreachable", 502) from exc
        verified = False
    updated = _store_key(user, key, db_path, event="atlas_ai.key_pasted")
    from vinted_platform import detector

    prefs = detector.load_user_prefs(user["id"], db_path=db_path)
    out = {**status(updated, prefs, db_path=db_path, force=True), "saved": True, "verified": verified}
    if verified and out.get("balance") is None:
        out["balance"] = int(bal.get("balance") or 0)
    return out


def start_trial(user: dict[str, Any], *, turnstile_token: str = "",
                db_path: Path | str | None = None) -> dict[str, Any]:
    if _user_key(user, db_path):
        raise AtlasAIError("atlas_ai_trial_used", 409)
    if _trial_used_locally(user["id"], db_path):
        raise AtlasAIError("atlas_ai_trial_used", 409)
    body = {"turnstile_token": str(turnstile_token or "")[:2048]} if turnstile_token else {}
    try:
        res = _call("POST", "/trial", body, timeout=max(_timeout(), 15.0))
    except AtlasAIError as exc:
        gw = getattr(exc, "gateway_code", "")
        if gw == "trial_used":
            raise AtlasAIError("atlas_ai_trial_used", 409) from exc
        if exc.atlas_code == "atlas_ai_unreachable" and exc.status == 0:
            raise
        raise AtlasAIError("atlas_ai_trial_unavailable", 403, gw) from exc
    key = str(res.get("key") or "")
    if not is_atlas_key(key):
        raise AtlasAIError("atlas_ai_trial_unavailable", 502)
    updated = _store_key(user, key, db_path, event="atlas_ai.trial")
    with _state_conn(db_path) as conn:
        _ensure_state(conn)
        conn.execute(
            "INSERT INTO atlas_ai_client_state (user_id, trial_claimed_at) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET trial_claimed_at=excluded.trial_claimed_at",
            (str(user["id"]), time.time()),
        )
    from vinted_platform import detector

    prefs = detector.load_user_prefs(user["id"], db_path=db_path)
    return {**status(updated, prefs, db_path=db_path, force=True), "claimed": True,
            "credits_added": int(res.get("credits") or res.get("balance") or 0)}


__all__ = [
    "AtlasAIError",
    "ERROR_MESSAGES",
    "PROVIDER_ID",
    "balance",
    "buy_url",
    "catalog",
    "check_key",
    "claim",
    "clear_cache",
    "forget_balance",
    "handoff",
    "is_atlas_key",
    "key_hint",
    "map_exception",
    "map_status",
    "migrate_legacy_key",
    "request_cost",
    "save_key",
    "start_checkout",
    "start_trial",
    "status",
    "stored_key",
    "user_key",
]
