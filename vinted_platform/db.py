# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""SQLite WAL-mode multi-tenant persistence layer for vinted_platform."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from vinted_platform import config as _cfg
from vinted_platform import fx as _fx
from vinted_platform.config import DB_PATH, DEFAULT_PRO_MONTHLY_CREDITS, normalize_domain

_LOCAL = threading.local()
_INIT_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[str] = set()


def _resolve_db_path(db_path: Path | str | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_p = os.environ.get("VINTED_DB_PATH")
    return Path(env_p) if env_p else DB_PATH


def hash_password(password: str, salt: str | None = None) -> str:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 120_000)
    return f"{s}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    salt, expected = stored.split("$", 1)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return hmac.compare_digest(dk, expected)


def _json_dumps(val: Any) -> str:
    return json.dumps(val, separators=(",", ":"), ensure_ascii=False)


def _json_loads(raw: Any, default: Any):
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;
PRAGMA temp_store=MEMORY;
PRAGMA cache_size=-64000;
PRAGMA wal_autocheckpoint=1000;

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    api_token TEXT UNIQUE NOT NULL,
    mcp_token TEXT UNIQUE NOT NULL,
    tier TEXT NOT NULL DEFAULT 'pro',
    timezone TEXT NOT NULL DEFAULT 'America/Phoenix',
    active_hours_enabled INTEGER NOT NULL DEFAULT 1,
    active_start_hour INTEGER NOT NULL DEFAULT 7,
    active_end_hour INTEGER NOT NULL DEFAULT 23,
    ai_mode TEXT NOT NULL DEFAULT 'agent',
    ai_credits_enabled INTEGER NOT NULL DEFAULT 0,
    ai_credits_balance INTEGER NOT NULL DEFAULT 0,
    ai_daily_check_cap INTEGER NOT NULL DEFAULT 50,
    ai_checks_today INTEGER NOT NULL DEFAULT 0,
    ai_checks_day TEXT NOT NULL DEFAULT '',
    byok_base_url TEXT NOT NULL DEFAULT 'https://openrouter.ai/api/v1',
    byok_api_key TEXT NOT NULL DEFAULT '',
    byok_model TEXT NOT NULL DEFAULT 'deepseek/deepseek-chat',
    cloud_agent_enabled INTEGER NOT NULL DEFAULT 0,
    discord_webhook TEXT NOT NULL DEFAULT '',
    dry_run_global INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS credit_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL,
    ref_id TEXT DEFAULT '',
    created_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS vinted_accounts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    label TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT 'www.vinted.com',
    cookies_json TEXT NOT NULL DEFAULT '{}',
    proxy_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    daily_spend_cap REAL NOT NULL DEFAULT 100.0,
    max_buys_per_hour INTEGER NOT NULL DEFAULT 3,
    dry_run INTEGER NOT NULL DEFAULT 1,
    last_checked_at REAL,
    last_error TEXT DEFAULT '',
    created_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS watchlists (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    site TEXT NOT NULL DEFAULT 'vinted',
    domain TEXT NOT NULL DEFAULT 'www.vinted.com',
    query TEXT NOT NULL,
    brand TEXT DEFAULT '',
    size TEXT DEFAULT '',
    max_price REAL NOT NULL,
    min_price REAL NOT NULL DEFAULT 1.0,
    target_resale_price REAL,
    min_grade TEXT NOT NULL DEFAULT 'B',
    exclude_keywords_json TEXT NOT NULL DEFAULT '[]',
    must_include_json TEXT NOT NULL DEFAULT '[]',
    detection_mode TEXT NOT NULL DEFAULT 'inherit',
    autobuy_enabled INTEGER NOT NULL DEFAULT 0,
    account_id TEXT,
    dry_run INTEGER NOT NULL DEFAULT 1,
    poll_interval_sec INTEGER NOT NULL DEFAULT 60,
    active_hours_override_json TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_polled_at REAL,
    created_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS deals (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    watchlist_id TEXT,
    site TEXT NOT NULL DEFAULT 'vinted',
    domain TEXT NOT NULL DEFAULT 'www.vinted.com',
    item_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    price REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    estimated_total REAL,
    seller_id TEXT,
    seller_name TEXT DEFAULT '',
    seller_rating REAL,
    seller_reviews INTEGER DEFAULT 0,
    photo_url TEXT DEFAULT '',
    stage1_grade TEXT DEFAULT 'C',
    stage1_score INTEGER DEFAULT 50,
    stage1_flags_json TEXT NOT NULL DEFAULT '[]',
    stage2_status TEXT NOT NULL DEFAULT 'not_needed',
    stage2_verdict_json TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(user_id, site, item_id),
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS buy_locks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    price REAL,
    currency TEXT DEFAULT 'USD',
    detail TEXT DEFAULT '',
    created_at REAL NOT NULL,
    UNIQUE(account_id, item_id),
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS spend_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    dry_run INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS holds (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    domain TEXT NOT NULL DEFAULT 'www.vinted.com',
    checkout_sid TEXT NOT NULL,
    checksum TEXT NOT NULL,
    transaction_id INTEGER NOT NULL,
    price REAL,
    currency TEXT DEFAULT 'USD',
    held_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    ref_id TEXT DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ebay_comp_cache (
    cache_key TEXT PRIMARY KEY,
    ebay_host TEXT NOT NULL,
    query TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    sold_count INTEGER NOT NULL DEFAULT 0,
    median_sold REAL,
    p25 REAL,
    p75 REAL,
    low REAL,
    high REAL,
    samples_json TEXT NOT NULL DEFAULT '[]',
    provider TEXT NOT NULL DEFAULT '',
    fetched_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS whop_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    user_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ops_incidents (
    id TEXT PRIMARY KEY,
    component TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'warn',
    status TEXT NOT NULL DEFAULT 'open',
    summary TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    auto_action TEXT NOT NULL DEFAULT '',
    ai_diagnosis TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    resolved_at REAL
);

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL,
    created_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- Support log (Logs page): redacted, capped, shared by the web and poller processes.
CREATE TABLE IF NOT EXISTS app_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    source TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT '',
    snipe_id TEXT NOT NULL DEFAULT '',
    snipe_name TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}',
    process TEXT NOT NULL DEFAULT ''
);

-- Automatic photo checks: one row per user, today's count against the user's cap and
-- why checks are paused (out of credits, bad key) if they are.
CREATE TABLE IF NOT EXISTS ai_autocheck (
    user_id TEXT PRIMARY KEY,
    day TEXT NOT NULL DEFAULT '',
    used INTEGER NOT NULL DEFAULT 0,
    paused_reason TEXT NOT NULL DEFAULT '',
    paused_at REAL,
    retry_at REAL,
    last_error TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_deals_user_status ON deals(user_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_app_events_user ON app_events(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_spend_acct_time ON spend_ledger(account_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user_time ON audit_log(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ebay_comp_expires ON ebay_comp_cache(expires_at);
CREATE INDEX IF NOT EXISTS idx_password_reset_user ON password_reset_tokens(user_id, created_at DESC);
"""

_MIGRATIONS: list[tuple[str, str, str]] = [
    ("watchlists", "grading_rubric", "TEXT NOT NULL DEFAULT ''"),
    ("watchlists", "min_profit", "REAL"),
    ("watchlists", "ebay_query", "TEXT NOT NULL DEFAULT ''"),
    ("watchlists", "priority", "INTEGER NOT NULL DEFAULT 0"),
    ("watchlists", "sites_json", "TEXT NOT NULL DEFAULT '[\"vinted\"]'"),
    ("watchlists", "location", "TEXT NOT NULL DEFAULT ''"),
    # Currency the snipe's max price / target / min profit are entered in. '' = legacy
    # snipe: its numbers are read in each listing's own currency, exactly as before.
    ("watchlists", "currency", "TEXT NOT NULL DEFAULT ''"),
    # Automatic photo checks for this snipe: 'inherit' (the Settings switch), 'on' or 'off'.
    ("watchlists", "auto_photo_check", "TEXT NOT NULL DEFAULT 'inherit'"),
    ("deals", "ebay_median_sold", "REAL"),
    ("deals", "ebay_sold_count", "INTEGER NOT NULL DEFAULT 0"),
    ("deals", "ebay_p25", "REAL"),
    ("deals", "ebay_p75", "REAL"),
    ("deals", "ebay_currency", "TEXT NOT NULL DEFAULT ''"),
    ("deals", "estimated_resale_price", "REAL"),
    ("deals", "estimated_net_profit", "REAL"),
    ("deals", "comp_source", "TEXT NOT NULL DEFAULT ''"),
    ("users", "billing_risk", "TEXT NOT NULL DEFAULT ''"),
    ("users", "billing_risk_at", "REAL"),
    ("users", "paid_since", "REAL"),
]


def _apply_migrations(conn: sqlite3.Connection) -> None:
    for table, col, ddl in _MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


_WAL_CHECKPOINT_MODES: frozenset[str] = frozenset({"PASSIVE", "FULL", "RESTART", "TRUNCATE"})


def _apply_connection_pragmas(conn: sqlite3.Connection, *, set_wal: bool = False) -> None:
    """Apply CX21 multi-process SQLite WAL tuning PRAGMAs on each connection."""
    if set_wal:
        conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA temp_store=MEMORY;")
    for pragma in (
        "PRAGMA cache_size=-64000;",
        "PRAGMA mmap_size=134217728;",
        "PRAGMA wal_autocheckpoint=1000;",
    ):
        try:
            conn.execute(pragma)
        except sqlite3.Error:
            pass


def init_db(db_path: Path | str | None = None) -> Path:
    p = _resolve_db_path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    key = str(p.resolve())
    with _INIT_LOCK:
        conn = sqlite3.connect(str(p), timeout=15)
        try:
            _apply_connection_pragmas(conn, set_wal=True)
            conn.executescript(SCHEMA_SQL)
            _apply_migrations(conn)
            conn.commit()
        finally:
            conn.close()
        _INITIALIZED_PATHS.add(key)
    return p


@contextmanager
def connect(db_path: Path | str | None = None, *, immediate: bool = False):
    p = _resolve_db_path(db_path)
    key = str(p.resolve())
    if key not in _INITIALIZED_PATHS:
        init_db(p)
    conn = sqlite3.connect(
        str(p),
        timeout=15,
        isolation_level=None if immediate else "",
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    _apply_connection_pragmas(conn, set_wal=False)
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if immediate:
            if conn.in_transaction:
                conn.execute("COMMIT")
        else:
            conn.commit()
    except Exception:
        if immediate:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
        else:
            conn.rollback()
        raise
    finally:
        conn.close()


def checkpoint_wal(db_path: Path | str | None = None, mode: str = "TRUNCATE") -> dict[str, Any]:
    """Run ``PRAGMA wal_checkpoint(<mode>)`` safely for maintenance/watchdog tasks."""
    mode_norm = str(mode or "TRUNCATE").strip().upper()
    if mode_norm not in _WAL_CHECKPOINT_MODES:
        raise ValueError(f"unsupported WAL checkpoint mode: {mode!r}")
    p = _resolve_db_path(db_path)
    if not p.exists():
        return {
            "ok": True,
            "mode": mode_norm,
            "busy": 0,
            "log": 0,
            "checkpointed": 0,
            "skipped": "db_missing",
        }
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(p), timeout=15, isolation_level=None, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout=5000;")
        row = conn.execute(f"PRAGMA wal_checkpoint({mode_norm});").fetchone()
        busy, log_frames, checkpointed = (int(row[0]), int(row[1]), int(row[2])) if row else (0, 0, 0)
        return {
            "ok": True,
            "mode": mode_norm,
            "busy": busy,
            "log": log_frames,
            "checkpointed": checkpointed,
        }
    except Exception as exc:
        return {
            "ok": False,
            "mode": mode_norm,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def _hydrate_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    d = _row_to_dict(row)
    if not d:
        return None
    for b in ("active_hours_enabled", "ai_credits_enabled", "cloud_agent_enabled", "dry_run_global"):
        d[b] = bool(d[b])
    d.setdefault("billing_risk", "")
    d.setdefault("billing_risk_at", None)
    d.setdefault("paid_since", None)
    return d


def _hydrate_account(row: sqlite3.Row | None, include_cookies: bool = False) -> dict[str, Any] | None:
    d = _row_to_dict(row)
    if not d:
        return None
    cookies = _json_loads(d.pop("cookies_json", "{}"), {})
    d["dry_run"] = bool(d["dry_run"])
    d["cookie_count"] = len(cookies)
    if include_cookies:
        d["cookies"] = cookies
    return d


def _hydrate_watchlist(row: sqlite3.Row | None) -> dict[str, Any] | None:
    d = _row_to_dict(row)
    if not d:
        return None
    d["exclude_keywords"] = _json_loads(d.pop("exclude_keywords_json", "[]"), [])
    d["must_include"] = _json_loads(d.pop("must_include_json", "[]"), [])
    d["active_hours_override"] = _json_loads(d.pop("active_hours_override_json", None), None)
    d["autobuy_enabled"] = bool(d["autobuy_enabled"])
    d["dry_run"] = bool(d["dry_run"])
    d["enabled"] = bool(d["enabled"])
    d["priority"] = bool(d.get("priority", 0))
    d["sites"] = _json_loads(d.pop("sites_json", None), [d.get("site") or "vinted"]) or ["vinted"]
    d.setdefault("location", "")
    d.setdefault("grading_rubric", "")
    d.setdefault("min_profit", None)
    d.setdefault("ebay_query", "")
    d["auto_photo_check"] = normalize_auto_photo_check(d.get("auto_photo_check"))
    return d


def _hydrate_deal(row: sqlite3.Row | None) -> dict[str, Any] | None:
    d = _row_to_dict(row)
    if not d:
        return None
    d["stage1_flags"] = _json_loads(d.pop("stage1_flags_json", "[]"), [])
    d["stage2_verdict"] = _json_loads(d.pop("stage2_verdict_json", None), None)
    # Old rows carry the column default 'USD' even for Kijiji, Vinted UK, ...: resolve
    # from the site/domain table so they show in the right currency.
    d["currency"] = _fx.resolve_currency(d)
    return d


# ------------------------------------------------------------------ users
def create_user(
    email: str,
    password: str,
    *,
    tier: str = "pro",
    timezone: str = "America/Phoenix",
    ai_credits_balance: int = 0,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    uid = f"usr_{secrets.token_hex(8)}"
    api_tok = f"vp_api_{secrets.token_urlsafe(24)}"
    mcp_tok = f"vp_mcp_{secrets.token_urlsafe(24)}"
    now = time.time()
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO users
            (id, email, password_hash, api_token, mcp_token, tier, timezone,
             ai_credits_balance, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uid, email.strip().lower(), hash_password(password), api_tok, mcp_tok,
             tier, timezone, int(ai_credits_balance), now),
        )
        if ai_credits_balance:
            conn.execute(
                "INSERT INTO credit_ledger (user_id, delta, reason, ref_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (uid, int(ai_credits_balance), "initial_grant", "signup", now),
            )
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return _hydrate_user(row)  # type: ignore[return-value]


def ensure_selfhost_user(db_path: Path | str | None = None) -> dict[str, Any]:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE id='usr_selfhost'").fetchone()
        if row:
            return _hydrate_user(row)  # type: ignore[return-value]
        api_tok = f"vp_api_{secrets.token_urlsafe(24)}"
        mcp_tok = f"vp_mcp_{secrets.token_urlsafe(24)}"
        now = time.time()
        conn.execute(
            """INSERT INTO users
            (id, email, password_hash, api_token, mcp_token, tier, timezone,
             ai_mode, ai_credits_enabled, ai_credits_balance, dry_run_global, created_at)
            VALUES (?, ?, ?, ?, ?, 'pro', 'America/Phoenix', 'agent', 0, ?, 1, ?)""",
            ("usr_selfhost", "local@selfhost", hash_password(secrets.token_hex(16)),
             api_tok, mcp_tok, DEFAULT_PRO_MONTHLY_CREDITS, now),
        )
        row = conn.execute("SELECT * FROM users WHERE id='usr_selfhost'").fetchone()
    return _hydrate_user(row)  # type: ignore[return-value]


def get_user(user_id: str, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        return _hydrate_user(conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


def get_user_by_email(email: str, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        return _hydrate_user(
            conn.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        )


def get_user_by_api_token(token: str, db_path: Path | str | None = None) -> dict[str, Any] | None:
    if not token:
        return None
    with connect(db_path) as conn:
        return _hydrate_user(conn.execute("SELECT * FROM users WHERE api_token=?", (token,)).fetchone())


def get_user_by_mcp_token(token: str, db_path: Path | str | None = None) -> dict[str, Any] | None:
    if not token:
        return None
    with connect(db_path) as conn:
        return _hydrate_user(conn.execute("SELECT * FROM users WHERE mcp_token=?", (token,)).fetchone())


def list_users(db_path: Path | str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY created_at ASC").fetchall()
    return [_hydrate_user(r) for r in rows if r]  # type: ignore[misc]


def update_user(user_id: str, patch: dict[str, Any], db_path: Path | str | None = None) -> dict[str, Any] | None:
    allowed = {
        "tier", "timezone", "active_hours_enabled", "active_start_hour", "active_end_hour",
        "ai_mode", "ai_credits_enabled", "ai_daily_check_cap", "byok_base_url",
        "byok_api_key", "byok_model", "cloud_agent_enabled", "discord_webhook", "dry_run_global",
    }
    bool_cols = {"active_hours_enabled", "ai_credits_enabled", "cloud_agent_enabled", "dry_run_global"}
    sets, vals = [], []
    for k, v in patch.items():
        if k not in allowed:
            continue
        if k in bool_cols:
            v = 1 if v else 0
        sets.append(f"{k}=?")
        vals.append(v)
    if not sets:
        return get_user(user_id, db_path)
    vals.append(user_id)
    with connect(db_path) as conn:
        conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", vals)
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _hydrate_user(row)


def rotate_mcp_token(user_id: str, db_path: Path | str | None = None) -> str:
    tok = f"vp_mcp_{secrets.token_urlsafe(24)}"
    with connect(db_path) as conn:
        conn.execute("UPDATE users SET mcp_token=? WHERE id=?", (tok, user_id))
    return tok


def _hash_reset_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(r[0]) for r in rows}


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r[1]) for r in rows}


def _revoke_mobile_sessions_in_conn(conn: sqlite3.Connection, user_id: str, now: float) -> int:
    if "mobile_sessions" not in _existing_tables(conn):
        return 0
    cols = _table_columns(conn, "mobile_sessions")
    if "user_id" not in cols or "revoked_at" not in cols:
        return 0
    cur = conn.execute(
        "UPDATE mobile_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
        (now, user_id),
    )
    return int(cur.rowcount)


def _strip_proxy_credentials(proxy_url: str) -> str:
    raw = str(proxy_url or "").strip()
    if not raw or "@" not in raw:
        return raw
    scheme_sep = raw.find("://")
    if scheme_sep != -1:
        prefix = raw[: scheme_sep + 3]
        rest = raw[scheme_sep + 3 :]
        if "@" in rest:
            return prefix + rest.split("@", 1)[1]
    return raw.split("@", 1)[-1]


def rotate_api_token(user_id: str, *, db_path: Path | str | None = None) -> str:
    """Generate and atomically persist a fresh vp_api_ token, logging an audit event."""
    tok = f"vp_api_{secrets.token_urlsafe(24)}"
    now = time.time()
    with connect(db_path, immediate=True) as conn:
        cur = conn.execute("UPDATE users SET api_token=? WHERE id=?", (tok, user_id))
        if cur.rowcount == 0:
            raise ValueError(f"user not found: {user_id}")
        conn.execute(
            "INSERT INTO audit_log (user_id, event_type, ref_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, "api_token_rotated", user_id, "{}", now),
        )
    return tok


def change_user_password(
    user_id: str,
    current_password: str,
    new_password: str,
    *,
    rotate_token: bool = True,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Verify current password, enforce >=8 char policy, update password_hash, and optionally rotate token/sessions."""
    now = time.time()
    with connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "user_not_found"}
        if not verify_password(str(current_password or ""), str(row["password_hash"] or "")):
            return {"ok": False, "error": "invalid_current_password"}
        if not isinstance(new_password, str) or len(new_password) < 8:
            return {"ok": False, "error": "password_too_short"}
        new_hash = hash_password(new_password)
        sessions_revoked = 0
        if rotate_token:
            new_api_token = f"vp_api_{secrets.token_urlsafe(24)}"
            conn.execute(
                "UPDATE users SET password_hash=?, api_token=? WHERE id=?",
                (new_hash, new_api_token, user_id),
            )
            sessions_revoked = _revoke_mobile_sessions_in_conn(conn, user_id, now)
        else:
            new_api_token = str(row["api_token"])
            conn.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (new_hash, user_id),
            )
        conn.execute(
            "INSERT INTO audit_log (user_id, event_type, ref_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                user_id,
                "password_changed",
                user_id,
                _json_dumps({"rotate_token": bool(rotate_token), "sessions_revoked": sessions_revoked}),
                now,
            ),
        )
        updated = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return {
        "ok": True,
        "user": _hydrate_user(updated),
        "api_token": new_api_token,
        "sessions_revoked": sessions_revoked,
    }


def create_password_reset_token(
    email: str,
    *,
    ttl_sec: int = 1800,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Mint an atl_rst_ reset token for an existing email, persisting only its SHA-256 hash."""
    clean_email = str(email or "").strip().lower()
    if not clean_email:
        return None
    now = time.time()
    expires_at = now + float(ttl_sec)
    raw_token = f"atl_rst_{secrets.token_urlsafe(32)}"
    token_hash = _hash_reset_token(raw_token)
    reset_id = f"prst_{secrets.token_hex(8)}"
    with connect(db_path, immediate=True) as conn:
        user_row = conn.execute("SELECT id, email FROM users WHERE email=?", (clean_email,)).fetchone()
        if not user_row:
            return None
        user_id = str(user_row["id"])
        conn.execute(
            """INSERT INTO password_reset_tokens
            (id, user_id, token_hash, expires_at, used_at, created_at)
            VALUES (?, ?, ?, ?, NULL, ?)""",
            (reset_id, user_id, token_hash, expires_at, now),
        )
        conn.execute(
            "INSERT INTO audit_log (user_id, event_type, ref_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, "password_reset_requested", reset_id, _json_dumps({"expires_at": expires_at}), now),
        )
    return {
        "reset_id": reset_id,
        "user_id": user_id,
        "email": str(user_row["email"]),
        "token": raw_token,
        "expires_at": expires_at,
    }


def confirm_password_reset(
    raw_token: str,
    new_password: str,
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically consume a password reset token, update password_hash, rotate api_token, and revoke mobile sessions."""
    if not isinstance(new_password, str) or len(new_password) < 8:
        return {"ok": False, "error": "password_too_short"}
    clean_token = str(raw_token or "").strip()
    if not clean_token:
        return {"ok": False, "error": "invalid_or_expired_token"}
    token_hash = _hash_reset_token(clean_token)
    now = time.time()
    with connect(db_path, immediate=True) as conn:
        tok_row = conn.execute(
            "SELECT * FROM password_reset_tokens WHERE token_hash=?",
            (token_hash,),
        ).fetchone()
        if not tok_row:
            return {"ok": False, "error": "invalid_or_expired_token"}
        if tok_row["used_at"] is not None:
            return {"ok": False, "error": "token_already_used"}
        if float(tok_row["expires_at"]) <= now:
            return {"ok": False, "error": "token_expired"}
        user_id = str(tok_row["user_id"])
        user_row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not user_row:
            return {"ok": False, "error": "user_not_found"}
        cur = conn.execute(
            "UPDATE password_reset_tokens SET used_at=? WHERE id=? AND used_at IS NULL",
            (now, tok_row["id"]),
        )
        if cur.rowcount == 0:
            return {"ok": False, "error": "token_already_used"}
        # Invalidate any other unused reset tokens for this user
        conn.execute(
            "UPDATE password_reset_tokens SET used_at=? WHERE user_id=? AND used_at IS NULL",
            (now, user_id),
        )
        new_hash = hash_password(new_password)
        new_api_token = f"vp_api_{secrets.token_urlsafe(24)}"
        conn.execute(
            "UPDATE users SET password_hash=?, api_token=? WHERE id=?",
            (new_hash, new_api_token, user_id),
        )
        sessions_revoked = _revoke_mobile_sessions_in_conn(conn, user_id, now)
        conn.execute(
            "INSERT INTO audit_log (user_id, event_type, ref_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                user_id,
                "password_reset_confirmed",
                str(tok_row["id"]),
                _json_dumps({"sessions_revoked": sessions_revoked}),
                now,
            ),
        )
        updated = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return {
        "ok": True,
        "user_id": user_id,
        "user": _hydrate_user(updated),
        "api_token": new_api_token,
        "sessions_revoked": sessions_revoked,
    }


_OPTIONAL_EXPORT_TABLES: tuple[str, ...] = (
    "bots",
    "bot_rooms",
    "bot_messages",
    "bot_memories",
    "deal_outcomes",
    "mobile_devices",
    "notification_outbox",
)


def export_user_data(user_id: str, *, db_path: Path | str | None = None) -> dict[str, Any]:
    """Return a complete tenant-scoped GDPR export with secrets and credentials stripped."""
    now = time.time()
    with connect(db_path) as conn:
        user_row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not user_row:
            return {"ok": False, "error": "user_not_found"}
        user_data = _hydrate_user(user_row) or {}
        raw_byok = str(user_data.pop("byok_api_key", "") or "")
        for secret_col in ("password_hash", "api_token", "mcp_token", "byok_api_key"):
            user_data.pop(secret_col, None)
        user_data["has_byok_key"] = bool(raw_byok)
        # Atlas AI key slot (atlas_ai_client): exported only as a yes/no, never the key.
        has_atlas_ai_key = False
        if "atlas_ai_client_keys" in _existing_tables(conn):
            try:
                has_atlas_ai_key = bool(conn.execute(
                    "SELECT 1 FROM atlas_ai_client_keys WHERE user_id=? AND api_key<>''", (user_id,)
                ).fetchone())
            except sqlite3.Error:
                has_atlas_ai_key = False
        user_data["has_atlas_ai_key"] = has_atlas_ai_key or raw_byok.startswith("atl_ai_")

        wl_rows = conn.execute(
            "SELECT * FROM watchlists WHERE user_id=? ORDER BY created_at DESC", (user_id,)
        ).fetchall()
        watchlists = [_hydrate_watchlist(r) for r in wl_rows if r]

        deal_rows = conn.execute(
            "SELECT * FROM deals WHERE user_id=? ORDER BY created_at DESC", (user_id,)
        ).fetchall()
        deals = [_hydrate_deal(r) for r in deal_rows if r]

        acct_rows = conn.execute(
            "SELECT * FROM vinted_accounts WHERE user_id=? ORDER BY created_at ASC", (user_id,)
        ).fetchall()
        accounts_out: list[dict[str, Any]] = []
        for r in acct_rows:
            acct = _hydrate_account(r, include_cookies=False)
            if not acct:
                continue
            for k in list(acct.keys()):
                kl = k.lower()
                if k != "cookie_count" and ("cookie" in kl or "token" in kl or "secret" in kl or "password" in kl):
                    acct.pop(k, None)
            if acct.get("proxy_url"):
                acct["proxy_url"] = _strip_proxy_credentials(str(acct["proxy_url"]))
            accounts_out.append(acct)

        credit_rows = conn.execute(
            "SELECT * FROM credit_ledger WHERE user_id=? ORDER BY created_at DESC", (user_id,)
        ).fetchall()
        credit_ledger = [dict(r) for r in credit_rows]

        audit_rows = conn.execute(
            "SELECT * FROM audit_log WHERE user_id=? ORDER BY created_at DESC", (user_id,)
        ).fetchall()
        audit_log: list[dict[str, Any]] = []
        for r in audit_rows:
            d = dict(r)
            d["payload"] = _json_loads(d.pop("payload_json", "{}"), {})
            audit_log.append(d)

        existing = _existing_tables(conn)
        optional_data: dict[str, list[dict[str, Any]]] = {}
        for tbl in _OPTIONAL_EXPORT_TABLES:
            rows_out: list[dict[str, Any]] = []
            if tbl in existing:
                try:
                    cols = _table_columns(conn, tbl)
                    if "user_id" in cols:
                        order_clause = " ORDER BY created_at DESC" if "created_at" in cols else ""
                        q_rows = conn.execute(
                            f"SELECT * FROM {tbl} WHERE user_id=?{order_clause}", (user_id,)
                        ).fetchall()
                        rows_out = [dict(r) for r in q_rows]
                except sqlite3.Error:
                    rows_out = []
            optional_data[tbl] = rows_out

    return {
        "ok": True,
        "exported_at": now,
        "user": user_data,
        "watchlists": watchlists,
        "deals": deals,
        "accounts": accounts_out,
        "credit_ledger": credit_ledger,
        "audit_log": audit_log,
        **optional_data,
    }


_CASCADE_DELETE_OPTIONAL_TABLES: tuple[str, ...] = (
    "bot_room_members",
    "bot_messages",
    "bot_memory_proposals",
    "bot_memories_fts",
    "bot_memories",
    "bot_jobs",
    "bot_handoffs",
    "bot_approvals",
    "deal_outcomes",
    "bot_triggers",
    "bot_events",
    "bot_routines",
    "bot_rooms",
    "bots",
    "notification_outbox",
    "mobile_sessions",
    "mobile_devices",
    "user_media",
    "atlas_user_prefs",
    "atlas_ai_client_keys",
    "atlas_ai_client_claims",
    "atlas_ai_client_state",
    "password_reset_tokens",
    "whop_events",
)

_CASCADE_DELETE_BASE_TABLES: tuple[str, ...] = (
    "holds",
    "spend_ledger",
    "buy_locks",
    "deals",
    "watchlists",
    "vinted_accounts",
    "credit_ledger",
    "audit_log",
)


def delete_user_cascade(user_id: str, *, db_path: Path | str | None = None) -> dict[str, Any]:
    """Atomically delete a user and all tenant-scoped rows across base and optional paid tables."""
    deleted_counts: dict[str, int] = {}
    with connect(db_path, immediate=True) as conn:
        exists_row = conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone()
        if not exists_row:
            return {"ok": False, "error": "user_not_found"}
        existing = _existing_tables(conn)
        for tbl in _CASCADE_DELETE_OPTIONAL_TABLES:
            if tbl not in existing:
                continue
            try:
                cols = _table_columns(conn, tbl)
                if "user_id" not in cols:
                    continue
                cur = conn.execute(f"DELETE FROM {tbl} WHERE user_id=?", (user_id,))
                deleted_counts[tbl] = int(cur.rowcount)
            except sqlite3.Error:
                continue
        for tbl in _CASCADE_DELETE_BASE_TABLES:
            if tbl not in existing:
                continue
            cur = conn.execute(f"DELETE FROM {tbl} WHERE user_id=?", (user_id,))
            deleted_counts[tbl] = int(cur.rowcount)
        cur = conn.execute("DELETE FROM users WHERE id=?", (user_id,))
        deleted_counts["users"] = int(cur.rowcount)
    return {"ok": True, "user_id": user_id, "deleted_counts": deleted_counts}


# ------------------------------------------------------------------ billing risk & activation
BILLING_RISK_VALUES: tuple[str, ...] = ("", "payment_failed", "refunded", "disputed")
_BILLING_RISK_SEVERITY: dict[str, int] = {
    "": 0,
    "payment_failed": 1,
    "refunded": 2,
    "disputed": 3,
}

# Default new-account velocity cap settings (tunable via environment).
DEFAULT_NEW_ACCOUNT_VELOCITY_WINDOW_HOURS: float = 72.0
DEFAULT_NEW_ACCOUNT_VELOCITY_DAILY_CAP: int = 100

_NON_SPEND_DEDUCTION_REASONS: frozenset[str] = frozenset({
    "billing_revocation_clawback",
    "admin_set_balance",
    "admin_revoke",
    "admin_deduct",
})
_CREDIT_REFUND_REASONS: frozenset[str] = frozenset({
    "ai_check_refund",
    "bot_turn_llm_error_refund",
})


class CreditVelocityCapError(ValueError):
    """Raised when a negative credit adjustment exceeds the new-account velocity cap."""

    def __init__(self, details: dict[str, Any]) -> None:
        super().__init__(str(details.get("reason") or "new_account_velocity_cap"))
        self.details = dict(details)


def _velocity_cap_settings() -> tuple[float, int]:
    """Return (window_hours, rolling_24h_cap) from env/config defaults."""
    raw_win = os.environ.get(
        "NEW_ACCOUNT_VELOCITY_WINDOW_HOURS",
        str(getattr(_cfg, "NEW_ACCOUNT_VELOCITY_WINDOW_HOURS", DEFAULT_NEW_ACCOUNT_VELOCITY_WINDOW_HOURS)),
    )
    raw_cap = os.environ.get(
        "NEW_ACCOUNT_VELOCITY_DAILY_CAP",
        str(getattr(_cfg, "NEW_ACCOUNT_VELOCITY_DAILY_CAP", DEFAULT_NEW_ACCOUNT_VELOCITY_DAILY_CAP)),
    )
    try:
        window_hours = float(raw_win)
    except (TypeError, ValueError):
        window_hours = DEFAULT_NEW_ACCOUNT_VELOCITY_WINDOW_HOURS
    try:
        daily_cap = int(raw_cap)
    except (TypeError, ValueError):
        daily_cap = DEFAULT_NEW_ACCOUNT_VELOCITY_DAILY_CAP
    return max(0.0, window_hours), max(0, daily_cap)


def set_billing_risk(
    user_id: str,
    risk: str,
    *,
    timestamp: float | None = None,
    force: bool = False,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Set or clear users.billing_risk; 'disputed' is sticky unless force=True."""
    norm_risk = str(risk or "").strip().lower()
    if norm_risk not in _BILLING_RISK_SEVERITY:
        raise ValueError(f"invalid billing_risk: {risk!r}")
    now = float(time.time() if timestamp is None else timestamp)
    with connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT billing_risk, billing_risk_at FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        current = str(row["billing_risk"] or "").strip().lower()
        if current not in _BILLING_RISK_SEVERITY:
            current = ""
        if not force:
            if current == "disputed" and norm_risk != "disputed":
                full = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
                return _hydrate_user(full)
            if norm_risk != "" and _BILLING_RISK_SEVERITY[current] > _BILLING_RISK_SEVERITY[norm_risk]:
                full = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
                return _hydrate_user(full)
        new_ts = None if norm_risk == "" else now
        conn.execute(
            "UPDATE users SET billing_risk=?, billing_risk_at=? WHERE id=?",
            (norm_risk, new_ts, user_id),
        )
        full = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _hydrate_user(full)


def clear_billing_risk(
    user_id: str,
    *,
    actor: str = "admin",
    reason: str = "",
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Admin helper to clear any billing_risk flag (including sticky 'disputed') and audit it."""
    now = time.time()
    with connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT billing_risk, billing_risk_at FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        prev_risk = str(row["billing_risk"] or "").strip().lower()
        prev_at = row["billing_risk_at"]
        conn.execute(
            "UPDATE users SET billing_risk='', billing_risk_at=NULL WHERE id=?",
            (user_id,),
        )
        conn.execute(
            "INSERT INTO audit_log (user_id, event_type, ref_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                user_id,
                "billing_risk_cleared",
                str(actor or "admin"),
                _json_dumps({
                    "previous_risk": prev_risk,
                    "previous_risk_at": prev_at,
                    "actor": str(actor or "admin"),
                    "reason": str(reason or ""),
                }),
                now,
            ),
        )
        full = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _hydrate_user(full)


def set_paid_since_if_unset(
    user_id: str,
    timestamp: float | None = None,
    *,
    db_path: Path | str | None = None,
) -> float | None:
    """Record a user's first paid activation timestamp without overwriting an existing one."""
    now = float(time.time() if timestamp is None else timestamp)
    with connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT paid_since FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return None
        existing = row["paid_since"]
        if existing is not None:
            return float(existing)
        conn.execute("UPDATE users SET paid_since=? WHERE id=? AND paid_since IS NULL", (now, user_id))
        updated = conn.execute("SELECT paid_since FROM users WHERE id=?", (user_id,)).fetchone()
    return float(updated["paid_since"]) if updated and updated["paid_since"] is not None else None


def _check_velocity_cap_in_conn(
    conn: sqlite3.Connection,
    user_id: str,
    amount: int = 1,
    *,
    now: float | None = None,
    paid_since: float | None = None,
    paid_since_loaded: bool = False,
) -> dict[str, Any]:
    """Atomic in-transaction check of the new-account rolling-24h credit velocity cap."""
    eff_now = float(time.time() if now is None else now)
    req_amount = max(1, int(amount))
    window_hours, daily_cap = _velocity_cap_settings()
    if not paid_since_loaded:
        urow = conn.execute("SELECT paid_since FROM users WHERE id=?", (user_id,)).fetchone()
        if not urow:
            return {"ok": False, "reason": "user_not_found", "in_window": False}
        paid_since = urow["paid_since"]
    if paid_since is None or window_hours <= 0.0 or daily_cap <= 0:
        return {
            "ok": True,
            "in_window": False,
            "spent_24h": 0,
            "cap": daily_cap,
            "window_hours": window_hours,
            "remaining": None,
            "paid_since": float(paid_since) if paid_since is not None else None,
        }
    paid_since_f = float(paid_since)
    elapsed = eff_now - paid_since_f
    if elapsed >= window_hours * 3600.0:
        return {
            "ok": True,
            "in_window": False,
            "spent_24h": 0,
            "cap": daily_cap,
            "window_hours": window_hours,
            "remaining": None,
            "paid_since": paid_since_f,
        }
    cutoff_24h = eff_now - 86400.0
    row = conn.execute(
        """SELECT COALESCE(SUM(
            CASE
                WHEN delta < 0 AND reason NOT IN ('billing_revocation_clawback', 'admin_set_balance', 'admin_revoke', 'admin_deduct')
                    THEN -delta
                WHEN delta > 0 AND reason IN ('ai_check_refund', 'bot_turn_llm_error_refund')
                    THEN -delta
                ELSE 0
            END
        ), 0) AS spent_24h
        FROM credit_ledger
        WHERE user_id=? AND created_at>=?""",
        (user_id, cutoff_24h),
    ).fetchone()
    spent_24h = max(0, int(row["spent_24h"])) if row else 0
    remaining = max(0, daily_cap - spent_24h)
    if spent_24h + req_amount > daily_cap:
        return {
            "ok": False,
            "reason": "new_account_velocity_cap",
            "in_window": True,
            "spent_24h": spent_24h,
            "requested": req_amount,
            "cap": daily_cap,
            "window_hours": window_hours,
            "remaining": remaining,
            "paid_since": paid_since_f,
        }
    return {
        "ok": True,
        "in_window": True,
        "spent_24h": spent_24h,
        "cap": daily_cap,
        "window_hours": window_hours,
        "remaining": remaining,
        "paid_since": paid_since_f,
    }


def check_credit_velocity_cap(
    user_id: str,
    amount: int = 1,
    *,
    now: float | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Reusable check for whether spending `amount` credits fits inside the new-account velocity cap."""
    with connect(db_path) as conn:
        return _check_velocity_cap_in_conn(conn, user_id, amount=amount, now=now)


# ------------------------------------------------------------------ credits
def revoke_user_credits(
    user_id: str,
    *,
    reason: str = "billing_revocation_clawback",
    ref_id: str = "",
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically disable AI credits and remove any remaining balance with an idempotent ledger entry."""
    now = time.time()
    eff_reason = str(reason or "billing_revocation_clawback").strip() or "billing_revocation_clawback"
    eff_ref = str(ref_id or "").strip()
    with connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT ai_credits_balance, ai_credits_enabled FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        if not row:
            return {
                "ok": False,
                "reason": "user_not_found",
                "already_applied": False,
                "balance_before": 0,
                "credits_removed": 0,
                "balance_after": 0,
            }
        bal_before = max(0, int(row["ai_credits_balance"] or 0))
        if eff_ref:
            existing = conn.execute(
                "SELECT 1 FROM credit_ledger WHERE user_id=? AND reason=? AND ref_id=? LIMIT 1",
                (user_id, eff_reason, eff_ref),
            ).fetchone()
            if existing:
                conn.execute("UPDATE users SET ai_credits_enabled=0 WHERE id=?", (user_id,))
                return {
                    "ok": True,
                    "already_applied": True,
                    "balance_before": bal_before,
                    "credits_removed": 0,
                    "balance_after": bal_before,
                }
        if bal_before > 0:
            conn.execute(
                "UPDATE users SET ai_credits_enabled=0, ai_credits_balance=0 WHERE id=?",
                (user_id,),
            )
            conn.execute(
                "INSERT INTO credit_ledger (user_id, delta, reason, ref_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (user_id, -bal_before, eff_reason, eff_ref, now),
            )
            removed = bal_before
            bal_after = 0
        else:
            conn.execute("UPDATE users SET ai_credits_enabled=0 WHERE id=?", (user_id,))
            removed = 0
            bal_after = 0
    return {
        "ok": True,
        "already_applied": False,
        "balance_before": bal_before,
        "credits_removed": removed,
        "balance_after": bal_after,
    }


def adjust_credits(
    user_id: str,
    delta: int,
    reason: str,
    ref_id: str = "",
    db_path: Path | str | None = None,
    *,
    enforce_velocity_cap: bool | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    eff_now = float(time.time() if now is None else now)
    eff_delta = int(delta)
    norm_reason = str(reason or "").strip().lower()
    check_cap = (
        (
            eff_delta < 0
            and norm_reason not in _NON_SPEND_DEDUCTION_REASONS
            and not norm_reason.startswith("admin_")
        )
        if enforce_velocity_cap is None
        else bool(enforce_velocity_cap and eff_delta < 0)
    )
    with connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT ai_credits_balance, paid_since FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"user not found: {user_id}")
        if check_cap:
            vel = _check_velocity_cap_in_conn(
                conn,
                user_id,
                amount=abs(eff_delta),
                now=eff_now,
                paid_since=row["paid_since"],
                paid_since_loaded=True,
            )
            if not vel.get("ok"):
                raise CreditVelocityCapError(vel)
        new_bal = max(0, int(row["ai_credits_balance"]) + eff_delta)
        conn.execute("UPDATE users SET ai_credits_balance=? WHERE id=?", (new_bal, user_id))
        conn.execute(
            "INSERT INTO credit_ledger (user_id, delta, reason, ref_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, eff_delta, reason, ref_id, eff_now),
        )
    return {"user_id": user_id, "balance": new_bal, "delta": eff_delta, "reason": reason}


def consume_ai_credit(
    user_id: str,
    ref_id: str = "",
    db_path: Path | str | None = None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Atomically check risk + host cap + new-account velocity cap + daily cap + balance >= 1, then deduct 1 credit."""
    eff_now = float(time.time() if now is None else now)
    today = time.strftime("%Y-%m-%d", time.gmtime(eff_now))
    day_start = eff_now - (eff_now % 86400)
    host_cap = int(os.environ.get("HOST_MAX_AI_CHECKS_PER_DAY", str(_cfg.HOST_MAX_AI_CHECKS_PER_DAY)))
    with connect(db_path, immediate=True) as conn:
        row = conn.execute(
            "SELECT ai_credits_enabled, ai_credits_balance, ai_daily_check_cap, ai_checks_today, ai_checks_day, billing_risk, paid_since FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        if not row:
            return {"ok": False, "reason": "user_not_found"}
        if str(row["billing_risk"] or "").strip().lower() == "disputed":
            return {"ok": False, "reason": "billing_risk_disputed", "balance": int(row["ai_credits_balance"])}
        if not row["ai_credits_enabled"]:
            return {"ok": False, "reason": "credits_disabled", "balance": int(row["ai_credits_balance"])}
        if host_cap > 0:
            host_row = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN reason='ai_deal_check' THEN 1 WHEN reason='ai_check_refund' THEN -1 ELSE 0 END), 0) AS used FROM credit_ledger WHERE created_at>=?",
                (day_start,),
            ).fetchone()
            host_used = max(0, int(host_row["used"])) if host_row else 0
            if host_used >= host_cap:
                return {"ok": False, "reason": "host_daily_ai_cap_reached", "host_used": host_used, "host_cap": host_cap}
        vel = _check_velocity_cap_in_conn(
            conn,
            user_id,
            amount=1,
            now=eff_now,
            paid_since=row["paid_since"],
            paid_since_loaded=True,
        )
        if not vel.get("ok"):
            return {
                "ok": False,
                "reason": str(vel.get("reason") or "new_account_velocity_cap"),
                "balance": int(row["ai_credits_balance"]),
                "spent_24h": int(vel.get("spent_24h") or 0),
                "cap": int(vel.get("cap") or 0),
                "window_hours": float(vel.get("window_hours") or 0.0),
            }
        checks = int(row["ai_checks_today"]) if row["ai_checks_day"] == today else 0
        cap = int(row["ai_daily_check_cap"])
        if cap > 0 and checks >= cap:
            return {"ok": False, "reason": "daily_check_cap_reached", "checks_today": checks, "cap": cap}
        bal = int(row["ai_credits_balance"])
        if bal < 1:
            return {"ok": False, "reason": "insufficient_credits", "balance": bal}
        new_bal = bal - 1
        new_checks = checks + 1
        conn.execute(
            "UPDATE users SET ai_credits_balance=?, ai_checks_today=?, ai_checks_day=? WHERE id=?",
            (new_bal, new_checks, today, user_id),
        )
        conn.execute(
            "INSERT INTO credit_ledger (user_id, delta, reason, ref_id, created_at) VALUES (?, -1, 'ai_deal_check', ?, ?)",
            (user_id, ref_id, eff_now),
        )
    return {"ok": True, "balance": new_bal, "checks_today": new_checks, "cap": cap}


def list_credit_ledger(user_id: str, limit: int = 50, db_path: Path | str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM credit_ledger WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ accounts
def create_account(
    user_id: str,
    label: str,
    domain: str = "www.vinted.com",
    cookies: dict[str, str] | None = None,
    proxy_url: str = "",
    daily_spend_cap: float = 100.0,
    max_buys_per_hour: int = 3,
    dry_run: bool = True,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    aid = f"acct_{secrets.token_hex(6)}"
    now = time.time()
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO vinted_accounts
            (id, user_id, label, domain, cookies_json, proxy_url, status,
             daily_spend_cap, max_buys_per_hour, dry_run, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)""",
            (aid, user_id, label.strip() or "Vinted Account", normalize_domain(domain),
             _json_dumps(cookies or {}), proxy_url.strip(), float(daily_spend_cap),
             int(max_buys_per_hour), 1 if dry_run else 0, now),
        )
        row = conn.execute("SELECT * FROM vinted_accounts WHERE id=?", (aid,)).fetchone()
    return _hydrate_account(row)  # type: ignore[return-value]


def list_accounts(user_id: str, include_cookies: bool = False, db_path: Path | str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM vinted_accounts WHERE user_id=? ORDER BY created_at ASC", (user_id,)
        ).fetchall()
    return [_hydrate_account(r, include_cookies=include_cookies) for r in rows if r]  # type: ignore[misc]


def get_account(
    user_id: str, account_id: str, include_cookies: bool = False, db_path: Path | str | None = None
) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM vinted_accounts WHERE id=? AND user_id=?", (account_id, user_id)
        ).fetchone()
    return _hydrate_account(row, include_cookies=include_cookies)


def update_account(
    user_id: str, account_id: str, patch: dict[str, Any], db_path: Path | str | None = None
) -> dict[str, Any] | None:
    allowed = {"label", "domain", "cookies", "proxy_url", "status", "daily_spend_cap", "max_buys_per_hour", "dry_run", "last_checked_at", "last_error"}
    sets, vals = [], []
    for k, v in patch.items():
        if k not in allowed:
            continue
        if k == "cookies":
            sets.append("cookies_json=?")
            vals.append(_json_dumps(v or {}))
        elif k == "domain":
            sets.append("domain=?")
            vals.append(normalize_domain(v))
        elif k == "dry_run":
            sets.append("dry_run=?")
            vals.append(1 if v else 0)
        else:
            sets.append(f"{k}=?")
            vals.append(v)
    if not sets:
        return get_account(user_id, account_id, db_path=db_path)
    vals.extend([account_id, user_id])
    with connect(db_path) as conn:
        conn.execute(f"UPDATE vinted_accounts SET {', '.join(sets)} WHERE id=? AND user_id=?", vals)
        row = conn.execute("SELECT * FROM vinted_accounts WHERE id=? AND user_id=?", (account_id, user_id)).fetchone()
    return _hydrate_account(row)


def delete_account(user_id: str, account_id: str, db_path: Path | str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM vinted_accounts WHERE id=? AND user_id=?", (account_id, user_id))
    return cur.rowcount > 0


# ------------------------------------------------------------------ watchlists
def normalize_auto_photo_check(value: Any) -> str:
    """'on', 'off' or 'inherit' (follow the Settings switch). Anything else is 'inherit'."""
    if value is True:
        return "on"
    if value is False:
        return "off"
    v = str(value or "").strip().lower()
    return v if v in ("on", "off") else "inherit"


def create_watchlist(user_id: str, data: dict[str, Any], db_path: Path | str | None = None) -> dict[str, Any]:
    wid = f"wl_{secrets.token_hex(6)}"
    now = time.time()
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO watchlists
            (id, user_id, name, site, domain, query, brand, size, max_price, min_price,
             target_resale_price, min_grade, exclude_keywords_json, must_include_json,
             detection_mode, autobuy_enabled, account_id, dry_run, poll_interval_sec,
             active_hours_override_json, enabled, grading_rubric, min_profit, ebay_query,
             priority, sites_json, location, currency, auto_photo_check, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                wid,
                user_id,
                (data.get("name") or data.get("query") or "Watchlist").strip(),
                (data.get("sites") or [data.get("site") or "vinted"])[0],
                normalize_domain(data.get("domain")),
                (data.get("query") or "").strip(),
                (data.get("brand") or "").strip(),
                (data.get("size") or "").strip(),
                float(data.get("max_price", 50.0)),
                float(data.get("min_price", 1.0)),
                float(data["target_resale_price"]) if data.get("target_resale_price") not in (None, "") else None,
                (data.get("min_grade") or "B").upper(),
                _json_dumps(data.get("exclude_keywords") or []),
                _json_dumps(data.get("must_include") or []),
                data.get("detection_mode") or "inherit",
                1 if data.get("autobuy_enabled") else 0,
                data.get("account_id") or None,
                1 if data.get("dry_run", True) else 0,
                max(10, int(data.get("poll_interval_sec") or 60)),
                _json_dumps(data["active_hours_override"]) if data.get("active_hours_override") else None,
                1 if data.get("enabled", True) else 0,
                (data.get("grading_rubric") or "").strip(),
                float(data["min_profit"]) if data.get("min_profit") not in (None, "") else None,
                (data.get("ebay_query") or "").strip(),
                1 if data.get("priority") else 0,
                _json_dumps(data.get("sites") or [data.get("site") or "vinted"]),
                (data.get("location") or "").strip(),
                _fx.norm_code(data.get("currency")),
                normalize_auto_photo_check(data.get("auto_photo_check")),
                now,
            ),
        )
        row = conn.execute("SELECT * FROM watchlists WHERE id=?", (wid,)).fetchone()
    return _hydrate_watchlist(row)  # type: ignore[return-value]


def list_watchlists(user_id: str, enabled_only: bool = False, db_path: Path | str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM watchlists WHERE user_id=?"
    if enabled_only:
        sql += " AND enabled=1"
    sql += " ORDER BY created_at DESC"
    with connect(db_path) as conn:
        rows = conn.execute(sql, (user_id,)).fetchall()
    return [_hydrate_watchlist(r) for r in rows if r]  # type: ignore[misc]


def get_watchlist(user_id: str, watchlist_id: str, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM watchlists WHERE id=? AND user_id=?", (watchlist_id, user_id)
        ).fetchone()
    return _hydrate_watchlist(row)


def update_watchlist(
    user_id: str, watchlist_id: str, patch: dict[str, Any], db_path: Path | str | None = None
) -> dict[str, Any] | None:
    allowed = {
        "name", "domain", "query", "brand", "size", "max_price", "min_price",
        "target_resale_price", "min_grade", "exclude_keywords", "must_include",
        "detection_mode", "autobuy_enabled", "account_id", "dry_run",
        "poll_interval_sec", "active_hours_override", "enabled", "last_polled_at",
        "grading_rubric", "min_profit", "ebay_query", "priority", "sites", "location",
        "currency", "auto_photo_check",
    }
    sets, vals = [], []
    for k, v in patch.items():
        if k not in allowed:
            continue
        if k == "exclude_keywords":
            sets.append("exclude_keywords_json=?"); vals.append(_json_dumps(v or []))
        elif k == "must_include":
            sets.append("must_include_json=?"); vals.append(_json_dumps(v or []))
        elif k == "active_hours_override":
            sets.append("active_hours_override_json=?"); vals.append(_json_dumps(v) if v is not None else None)
        elif k == "sites":
            clean_sites = [str(s).strip().lower() for s in (v or ["vinted"]) if str(s).strip()] or ["vinted"]
            sets.append("sites_json=?"); vals.append(_json_dumps(clean_sites))
            sets.append("site=?"); vals.append(clean_sites[0])
        elif k == "domain":
            sets.append("domain=?"); vals.append(normalize_domain(v))
        elif k in ("autobuy_enabled", "dry_run", "enabled", "priority"):
            sets.append(f"{k}=?"); vals.append(1 if v else 0)
        elif k == "min_grade":
            sets.append("min_grade=?"); vals.append(str(v).upper())
        elif k == "currency":
            sets.append("currency=?"); vals.append(_fx.norm_code(v))
        elif k == "auto_photo_check":
            sets.append("auto_photo_check=?"); vals.append(normalize_auto_photo_check(v))
        else:
            sets.append(f"{k}=?"); vals.append(v)
    if not sets:
        return get_watchlist(user_id, watchlist_id, db_path)
    vals.extend([watchlist_id, user_id])
    with connect(db_path) as conn:
        conn.execute(f"UPDATE watchlists SET {', '.join(sets)} WHERE id=? AND user_id=?", vals)
        row = conn.execute("SELECT * FROM watchlists WHERE id=? AND user_id=?", (watchlist_id, user_id)).fetchone()
    return _hydrate_watchlist(row)


def delete_watchlist(user_id: str, watchlist_id: str, db_path: Path | str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM watchlists WHERE id=? AND user_id=?", (watchlist_id, user_id))
    return cur.rowcount > 0


# ------------------------------------------------------------------ deals
def _deal_domain(site: str, domain: Any) -> str:
    """Vinted deals keep the canonical Vinted host; other sites keep their own host
    (olx.ro vs olx.pl, a Craigslist city) so currency and eBay site can follow it."""
    if str(site or "vinted").lower() == "vinted":
        return normalize_domain(domain)
    raw = str(domain or "").strip().lower().replace("https://", "").replace("http://", "").split("/", 1)[0]
    return raw[:120] if raw and "vinted." not in raw else normalize_domain(domain)


def upsert_deal(user_id: str, deal: dict[str, Any], db_path: Path | str | None = None) -> tuple[dict[str, Any], bool]:
    """Insert or update a deal keyed by (user_id, site, item_id). Returns (deal_dict, created)."""
    now = time.time()
    site = deal.get("site") or "vinted"
    item_id = int(deal["item_id"])
    with connect(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM deals WHERE user_id=? AND site=? AND item_id=?", (user_id, site, item_id)
        ).fetchone()
        if existing:
            conn.execute(
                """UPDATE deals SET price=?, estimated_total=?, stage1_grade=?, stage1_score=?,
                   stage1_flags_json=?, stage2_status=COALESCE(?, stage2_status),
                   stage2_verdict_json=COALESCE(?, stage2_verdict_json), updated_at=?
                   WHERE id=?""",
                (
                    float(deal["price"]),
                    deal.get("estimated_total"),
                    deal.get("stage1_grade", existing["stage1_grade"]),
                    int(deal.get("stage1_score", existing["stage1_score"])),
                    _json_dumps(deal.get("stage1_flags") or []),
                    deal.get("stage2_status"),
                    _json_dumps(deal["stage2_verdict"]) if deal.get("stage2_verdict") is not None else None,
                    now,
                    existing["id"],
                ),
            )
            row = conn.execute("SELECT * FROM deals WHERE id=?", (existing["id"],)).fetchone()
            return _hydrate_deal(row), False  # type: ignore[return-value]

        did = f"deal_{secrets.token_hex(6)}"
        conn.execute(
            """INSERT INTO deals
            (id, user_id, watchlist_id, site, domain, item_id, url, title, description,
             price, currency, estimated_total, seller_id, seller_name, seller_rating,
             seller_reviews, photo_url, stage1_grade, stage1_score, stage1_flags_json,
             stage2_status, stage2_verdict_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                did, user_id, deal.get("watchlist_id"), site, _deal_domain(site, deal.get("domain")),
                item_id, deal.get("url") or f"https://{normalize_domain(deal.get('domain'))}/items/{item_id}",
                deal.get("title") or f"Item {item_id}", deal.get("description") or "",
                float(deal["price"]),
                _fx.norm_code(deal.get("currency")) or _fx.site_currency(site, deal.get("domain")),
                deal.get("estimated_total"),
                str(deal["seller_id"]) if deal.get("seller_id") is not None else None,
                deal.get("seller_name") or "", deal.get("seller_rating"),
                None if deal.get("seller_reviews") in (None, "") else int(deal.get("seller_reviews")), deal.get("photo_url") or "",
                deal.get("stage1_grade") or "C", int(deal.get("stage1_score") or 50),
                _json_dumps(deal.get("stage1_flags") or []),
                deal.get("stage2_status") or "not_needed",
                _json_dumps(deal["stage2_verdict"]) if deal.get("stage2_verdict") is not None else None,
                deal.get("status") or "new", now, now,
            ),
        )
        row = conn.execute("SELECT * FROM deals WHERE id=?", (did,)).fetchone()
    return _hydrate_deal(row), True  # type: ignore[return-value]


def list_deals(
    user_id: str,
    *,
    status: str | None = None,
    min_grade: str | None = None,
    watchlist_id: str | None = None,
    limit: int = 50,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    where = ["user_id=?"]
    params: list[Any] = [user_id]
    if status:
        where.append("status=?")
        params.append(status)
    if watchlist_id:
        where.append("watchlist_id=?")
        params.append(watchlist_id)
    if min_grade:
        order = ["A", "B", "C", "D", "F"]
        mg = min_grade.upper()
        if mg in order:
            allowed_grades = order[: order.index(mg) + 1]
            where.append(f"stage1_grade IN ({','.join('?' for _ in allowed_grades)})")
            params.extend(allowed_grades)
    params.append(int(limit))
    sql = f"SELECT * FROM deals WHERE {' AND '.join(where)} ORDER BY created_at DESC LIMIT ?"
    with connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_hydrate_deal(r) for r in rows if r]  # type: ignore[misc]


def get_deal(user_id: str, deal_id_or_item_id: str | int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM deals WHERE id=? AND user_id=?", (str(deal_id_or_item_id), user_id)).fetchone()
        if not row and str(deal_id_or_item_id).isdigit():
            row = conn.execute(
                "SELECT * FROM deals WHERE item_id=? AND user_id=? ORDER BY created_at DESC LIMIT 1",
                (int(deal_id_or_item_id), user_id),
            ).fetchone()
    return _hydrate_deal(row)


def update_deal(
    user_id: str, deal_id: str, patch: dict[str, Any], db_path: Path | str | None = None
) -> dict[str, Any] | None:
    allowed = {
        "status", "stage2_status", "stage2_verdict", "stage1_grade", "stage1_score", "stage1_flags",
        "ebay_median_sold", "ebay_sold_count", "ebay_p25", "ebay_p75", "ebay_currency",
        "estimated_resale_price", "estimated_net_profit", "comp_source",
    }
    sets, vals = ["updated_at=?"], [time.time()]
    for k, v in patch.items():
        if k not in allowed:
            continue
        if k == "stage2_verdict":
            sets.append("stage2_verdict_json=?"); vals.append(_json_dumps(v) if v is not None else None)
        elif k == "stage1_flags":
            sets.append("stage1_flags_json=?"); vals.append(_json_dumps(v or []))
        else:
            sets.append(f"{k}=?"); vals.append(v)
    vals.extend([deal_id, user_id])
    with connect(db_path) as conn:
        conn.execute(f"UPDATE deals SET {', '.join(sets)} WHERE id=? AND user_id=?", vals)
        row = conn.execute("SELECT * FROM deals WHERE id=? AND user_id=?", (deal_id, user_id)).fetchone()
    return _hydrate_deal(row)


# ------------------------------------------------------------------ locks, spend, holds, audit
def get_buy_lock(account_id: str, item_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM buy_locks WHERE account_id=? AND item_id=?", (account_id, int(item_id))
        ).fetchone()
    return _row_to_dict(row)


def set_buy_lock(
    user_id: str,
    account_id: str,
    item_id: int,
    status: str,
    price: float | None = None,
    currency: str = "USD",
    detail: str = "",
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    now = time.time()
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO buy_locks (user_id, account_id, item_id, status, price, currency, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, item_id) DO UPDATE SET
                status=excluded.status, price=excluded.price, detail=excluded.detail, created_at=excluded.created_at""",
            (user_id, account_id, int(item_id), status, price, currency, detail[:500], now),
        )
        row = conn.execute(
            "SELECT * FROM buy_locks WHERE account_id=? AND item_id=?", (account_id, int(item_id))
        ).fetchone()
    return dict(row)


def release_buy_lock(account_id: str, item_id: int, db_path: Path | str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM buy_locks WHERE account_id=? AND item_id=?", (account_id, int(item_id)))
    return cur.rowcount > 0


def list_buy_locks(user_id: str, limit: int = 100, db_path: Path | str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM buy_locks WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


def record_spend(
    user_id: str,
    account_id: str,
    item_id: int,
    amount: float,
    currency: str = "USD",
    dry_run: bool = False,
    db_path: Path | str | None = None,
) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO spend_ledger (user_id, account_id, item_id, amount, currency, dry_run, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, account_id, int(item_id), float(amount), currency, 1 if dry_run else 0, time.time()),
        )


def get_spend_stats(account_id: str, include_dry_run: bool = False, db_path: Path | str | None = None) -> dict[str, Any]:
    now = time.time()
    day_ago = now - 86400
    hour_ago = now - 3600
    dry_clause = "" if include_dry_run else " AND dry_run=0"
    with connect(db_path) as conn:
        day_row = conn.execute(
            f"SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt FROM spend_ledger WHERE account_id=? AND created_at>=?{dry_clause}",
            (account_id, day_ago),
        ).fetchone()
        hour_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM spend_ledger WHERE account_id=? AND created_at>=?{dry_clause}",
            (account_id, hour_ago),
        ).fetchone()
    return {
        "spent_24h": round(float(day_row["total"]), 2),
        "buys_24h": int(day_row["cnt"]),
        "buys_1h": int(hour_row["cnt"]),
    }


def save_hold(
    user_id: str,
    account_id: str,
    item_id: int,
    domain: str,
    checkout_sid: str,
    checksum: str,
    transaction_id: int,
    price: float | None = None,
    currency: str = "USD",
    ttl_sec: int = 720,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    hid = f"hold_{secrets.token_hex(6)}"
    now = time.time()
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO holds (id, user_id, account_id, item_id, domain, checkout_sid, checksum,
               transaction_id, price, currency, held_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (hid, user_id, account_id, int(item_id), normalize_domain(domain), checkout_sid,
             checksum, int(transaction_id), price, currency, now, now + ttl_sec),
        )
        row = conn.execute("SELECT * FROM holds WHERE id=?", (hid,)).fetchone()
    return dict(row)


def get_latest_hold(
    user_id: str, hold_id: str | None = None, account_id: str | None = None, db_path: Path | str | None = None
) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        if hold_id:
            row = conn.execute("SELECT * FROM holds WHERE id=? AND user_id=?", (hold_id, user_id)).fetchone()
        elif account_id:
            row = conn.execute(
                "SELECT * FROM holds WHERE user_id=? AND account_id=? ORDER BY held_at DESC LIMIT 1",
                (user_id, account_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM holds WHERE user_id=? ORDER BY held_at DESC LIMIT 1", (user_id,)
            ).fetchone()
    return _row_to_dict(row)


def delete_hold(hold_id: str, db_path: Path | str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM holds WHERE id=?", (hold_id,))
    return cur.rowcount > 0


def log_audit(
    user_id: str, event_type: str, ref_id: str = "", payload: dict[str, Any] | None = None, db_path: Path | str | None = None
) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO audit_log (user_id, event_type, ref_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, event_type, str(ref_id), _json_dumps(payload or {}), time.time()),
        )


def list_audit(user_id: str, limit: int = 50, db_path: Path | str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, int(limit)),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = _json_loads(d.pop("payload_json", "{}"), {})
        out.append(d)
    return out


# ------------------------------------------------------------------ global eBay sold comp cache
def get_ebay_comp_cache(cache_key: str, db_path: Path | str | None = None) -> dict[str, Any] | None:
    now = time.time()
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM ebay_comp_cache WHERE cache_key=?", (cache_key,)).fetchone()
    if not row:
        return None
    d = dict(row)
    if float(d.get("expires_at") or 0) < now:
        return None
    d["samples"] = _json_loads(d.pop("samples_json", "[]"), [])
    return d


def put_ebay_comp_cache(
    cache_key: str,
    ebay_host: str,
    query: str,
    data: dict[str, Any],
    *,
    ttl_sec: int = 48 * 3600,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    now = time.time()
    expires_at = now + max(60, int(ttl_sec))
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO ebay_comp_cache
            (cache_key, ebay_host, query, currency, sold_count, median_sold, p25, p75, low, high,
             samples_json, provider, fetched_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                currency=excluded.currency, sold_count=excluded.sold_count,
                median_sold=excluded.median_sold, p25=excluded.p25, p75=excluded.p75,
                low=excluded.low, high=excluded.high, samples_json=excluded.samples_json,
                provider=excluded.provider, fetched_at=excluded.fetched_at, expires_at=excluded.expires_at""",
            (
                cache_key,
                ebay_host,
                query,
                str(data.get("currency") or "USD"),
                int(data.get("sold_count") or 0),
                data.get("median_sold"),
                data.get("p25"),
                data.get("p75"),
                data.get("low"),
                data.get("high"),
                _json_dumps((data.get("samples") or [])[:30]),
                str(data.get("provider") or ""),
                now,
                expires_at,
            ),
        )
        row = conn.execute("SELECT * FROM ebay_comp_cache WHERE cache_key=?", (cache_key,)).fetchone()
    d = dict(row)
    d["samples"] = _json_loads(d.pop("samples_json", "[]"), [])
    return d


# ------------------------------------------------------------------ whop webhook idempotency
def has_whop_event(event_id: str, db_path: Path | str | None = None) -> bool:
    with connect(db_path) as conn:
        row = conn.execute("SELECT 1 FROM whop_events WHERE event_id=?", (event_id,)).fetchone()
    return row is not None


def record_whop_event(
    event_id: str, event_type: str, user_id: str | None = None, payload: dict[str, Any] | None = None,
    db_path: Path | str | None = None,
) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO whop_events (event_id, event_type, user_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (event_id, event_type, user_id, _json_dumps(payload or {}), time.time()),
        )
    return cur.rowcount > 0


def list_whop_events(user_id: str, limit: int = 20, db_path: Path | str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM whop_events WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, int(limit)),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = _json_loads(d.pop("payload_json", "{}"), {})
        out.append(d)
    return out


# ------------------------------------------------------------------ ops incidents
def create_incident(
    component: str,
    severity: str,
    summary: str,
    *,
    details: dict[str, Any] | None = None,
    auto_action: str = "",
    ai_diagnosis: str = "",
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    iid = f"inc_{secrets.token_hex(6)}"
    now = time.time()
    with connect(db_path) as conn:
        conn.execute(
            """INSERT INTO ops_incidents
            (id, component, severity, status, summary, details_json, auto_action, ai_diagnosis, created_at)
            VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?)""",
            (iid, component, severity, summary[:500], _json_dumps(details or {}), auto_action[:500], ai_diagnosis[:4000], now),
        )
        row = conn.execute("SELECT * FROM ops_incidents WHERE id=?", (iid,)).fetchone()
    d = dict(row)
    d["details"] = _json_loads(d.pop("details_json", "{}"), {})
    return d


def resolve_incident(incident_id: str, auto_action: str = "", db_path: Path | str | None = None) -> dict[str, Any] | None:
    now = time.time()
    with connect(db_path) as conn:
        if auto_action:
            conn.execute(
                "UPDATE ops_incidents SET status='resolved', auto_action=?, resolved_at=? WHERE id=?",
                (auto_action[:500], now, incident_id),
            )
        else:
            conn.execute("UPDATE ops_incidents SET status='resolved', resolved_at=? WHERE id=?", (now, incident_id))
        row = conn.execute("SELECT * FROM ops_incidents WHERE id=?", (incident_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["details"] = _json_loads(d.pop("details_json", "{}"), {})
    return d


def list_incidents(limit: int = 50, status: str | None = None, db_path: Path | str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM ops_incidents"
    params: list[Any] = []
    if status:
        sql += " WHERE status=?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(int(limit))
    with connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["details"] = _json_loads(d.pop("details_json", "{}"), {})
        out.append(d)
    return out

