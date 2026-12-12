# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Support log: what each scan, site, photo check and alert did, safe to paste in public.

The Logs page reads this so a user can copy it into Discord when something breaks.

* Every event is redacted (``chat_stream.redact_sensitive(..., deep_text=True)``) before
  it is stored, kept in memory or returned: keys, proxies, cookies, emails, phone numbers,
  webhooks, home folders and URL query strings never reach the table.
* Storage is the ``app_events`` table in the main SQLite database, so the web process
  reads what the poller wrote. It is capped: at most ``MAX_PER_USER`` rows per user,
  ``MAX_TOTAL`` rows in all, nothing older than ``MAX_AGE_DAYS``; trimmed every
  ``PRUNE_EVERY`` writes. Each process also keeps its last ``RING_SIZE`` events in memory
  (``recent_in_memory``), which is also where an event goes if the database is busy.
* :func:`record` never raises and does one small insert; nothing here sits on a hot path.

Events with ``user_id=''`` are host-level (the poller loop itself). The self-host build
shows them to its users; the hosted service never does.
"""
from __future__ import annotations

import collections
import json
import os
import platform
import sys
import threading
import time
import traceback
from typing import Any, Iterable

from vinted_platform import db

LEVELS = ("debug", "info", "warn", "error")
SOURCES = ("site", "scan", "poller", "photo_check", "auto_check", "atlas_ai", "alerts", "proxy", "web")
MAX_PER_USER = 2000
MAX_TOTAL = 50000
MAX_AGE_DAYS = 7
PRUNE_EVERY = 200
RING_SIZE = 500
MESSAGE_MAX = 300
DETAIL_STR_MAX = 600
TRACE_MAX = 1500
DISCORD_LIMIT = 2000

_RING: collections.deque[dict[str, Any]] = collections.deque(maxlen=RING_SIZE)
_LOCK = threading.Lock()
_WRITES = 0
_PROCESS = ""


def set_process(name: str) -> None:
    """Name this process in events it writes ('web', 'poller'): shown in the support bundle."""
    global _PROCESS
    _PROCESS = str(name or "")[:20]


def _process() -> str:
    if _PROCESS:
        return _PROCESS
    argv0 = os.path.basename(sys.argv[0] if sys.argv else "")
    return "poller" if "poller" in argv0 else "web"


def _redact(obj: Any) -> Any:
    from vinted_platform import chat_stream

    return chat_stream.redact_sensitive(obj, deep_text=True)


def _trim(obj: Any, depth: int = 0) -> Any:
    """Keep details small: short strings, few keys, shallow nesting."""
    if depth > 4:
        return "…"
    if isinstance(obj, dict):
        return {str(k)[:60]: _trim(v, depth + 1) for k, v in list(obj.items())[:30]}
    if isinstance(obj, (list, tuple)):
        return [_trim(v, depth + 1) for v in list(obj)[:20]]
    if isinstance(obj, str):
        limit = TRACE_MAX if depth == 1 else DETAIL_STR_MAX
        return obj if len(obj) <= limit else obj[: limit - 1] + "…"
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return str(obj)[:DETAIL_STR_MAX]


def short_traceback(exc: BaseException | None = None, limit: int = 6) -> str:
    """The last few frames of a traceback, redacted later with everything else."""
    try:
        if exc is None:
            text = traceback.format_exc(limit=limit)
        else:
            text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__, limit=limit))
    except Exception:  # noqa: BLE001
        return ""
    text = text.strip()
    if text in ("NoneType: None", ""):
        return ""
    return text[-TRACE_MAX:]


def build_event(
    user_id: str,
    level: str,
    source: str,
    message: str,
    *,
    site: str = "",
    snipe_id: str = "",
    snipe_name: str = "",
    details: dict[str, Any] | None = None,
    ts: float | None = None,
) -> dict[str, Any]:
    """A redacted, trimmed event, ready to store (pure: no I/O)."""
    lvl = str(level or "info").lower()
    if lvl == "warning":
        lvl = "warn"
    if lvl not in LEVELS:
        lvl = "info"
    return {
        "user_id": str(user_id or ""),
        "ts": float(ts if ts is not None else time.time()),
        "level": lvl,
        "source": str(source or "web")[:24].lower(),
        "site": str(site or "")[:24].lower(),
        "snipe_id": str(snipe_id or "")[:40],
        "snipe_name": str(_redact(str(snipe_name or "")))[:80],
        "message": str(_redact(str(message or "")))[:MESSAGE_MAX],
        "details": _trim(_redact(dict(details or {}))),
        "process": _process(),
    }


def record(
    user_id: str,
    level: str,
    source: str,
    message: str,
    *,
    site: str = "",
    snipe_id: str = "",
    snipe_name: str = "",
    details: dict[str, Any] | None = None,
    db_path: Any = None,
) -> dict[str, Any] | None:
    """Store one event (redacted first). Never raises; returns the stored event or None."""
    global _WRITES
    try:
        ev = build_event(
            user_id, level, source, message,
            site=site, snipe_id=snipe_id, snipe_name=snipe_name, details=details,
        )
    except Exception:  # noqa: BLE001
        return None
    try:
        with db.connect(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO app_events (user_id, ts, level, source, site, snipe_id, snipe_name, message, details_json, process) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ev["user_id"], ev["ts"], ev["level"], ev["source"], ev["site"], ev["snipe_id"],
                    ev["snipe_name"], ev["message"], json.dumps(ev["details"], ensure_ascii=False, default=str),
                    ev["process"],
                ),
            )
            ev["id"] = int(cur.lastrowid or 0)
    except Exception:  # noqa: BLE001 - the database being busy must not lose the event
        ev["id"] = 0
        ev["memory_only"] = True
    with _LOCK:
        _RING.append(dict(ev))
        _WRITES += 1
        due = _WRITES % PRUNE_EVERY == 0
    if due:
        prune(db_path=db_path)
    return ev


_THROTTLE: dict[Any, float] = {}


def due(key: Any, every_sec: float, *, now: float | None = None) -> bool:
    """True at most once per ``every_sec`` for ``key`` in this process (quiet repeats)."""
    t = float(now if now is not None else time.monotonic())
    with _LOCK:
        last = _THROTTLE.get(key)
        if last is not None and t - last < every_sec:
            return False
        if len(_THROTTLE) > 20000:
            _THROTTLE.clear()
        _THROTTLE[key] = t
        return True


def forget(key: Any) -> None:
    """Let the next ``due(key, ...)`` pass (state changed, so the next line matters)."""
    with _LOCK:
        _THROTTLE.pop(key, None)


def prune(db_path: Any = None, *, per_user: int = MAX_PER_USER, total: int = MAX_TOTAL, max_age_days: float = MAX_AGE_DAYS) -> int:
    """Trim the table to its caps. Never raises; returns rows removed."""
    removed = 0
    try:
        with db.connect(db_path) as conn:
            cur = conn.execute("DELETE FROM app_events WHERE ts < ?", (time.time() - max_age_days * 86400,))
            removed += max(0, cur.rowcount or 0)
            over = conn.execute(
                "SELECT user_id, COUNT(*) AS n FROM app_events GROUP BY user_id HAVING n > ?", (int(per_user),)
            ).fetchall()
            for row in over:
                cut = conn.execute(
                    "SELECT id FROM app_events WHERE user_id=? ORDER BY id DESC LIMIT 1 OFFSET ?",
                    (row["user_id"], int(per_user) - 1),
                ).fetchone()
                if cut:
                    cur = conn.execute("DELETE FROM app_events WHERE user_id=? AND id < ?", (row["user_id"], cut["id"]))
                    removed += max(0, cur.rowcount or 0)
            n = conn.execute("SELECT COUNT(*) FROM app_events").fetchone()[0]
            if n > total:
                cut = conn.execute("SELECT id FROM app_events ORDER BY id DESC LIMIT 1 OFFSET ?", (int(total) - 1,)).fetchone()
                if cut:
                    cur = conn.execute("DELETE FROM app_events WHERE id < ?", (cut["id"],))
                    removed += max(0, cur.rowcount or 0)
    except Exception:  # noqa: BLE001
        return removed
    return removed


def recent_in_memory(user_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """This process's last events (newest first), optionally for one user."""
    with _LOCK:
        items = list(_RING)
    if user_id is not None:
        items = [e for e in items if e.get("user_id") == user_id]
    return [dict(e) for e in reversed(items)][: max(1, int(limit))]


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    try:
        d["details"] = json.loads(d.pop("details_json", "{}") or "{}")
    except Exception:  # noqa: BLE001
        d["details"] = {}
    return d


def list_events(
    user_id: str,
    *,
    include_host: bool = False,
    source: str = "",
    site: str = "",
    snipe_id: str = "",
    level: str = "",
    since_id: int = 0,
    after_ts: float = 0.0,
    before_id: int = 0,
    q: str = "",
    limit: int = 200,
    db_path: Any = None,
) -> list[dict[str, Any]]:
    """Events for one user, newest first. ``level`` is a minimum (warn = warn and error).

    ``since_id`` returns only rows newer than that id (live tail). ``include_host`` adds
    host-level rows (``user_id=''``), for the self-host build only. The text is redacted
    again on the way out, so rows written by an older build are safe too.
    """
    where = ["(user_id=?" + (" OR user_id='')" if include_host else ")")]
    args: list[Any] = [str(user_id or "")]
    if source:
        where.append("source=?")
        args.append(str(source).lower())
    if site:
        where.append("site=?")
        args.append(str(site).lower())
    if snipe_id:
        where.append("snipe_id=?")
        args.append(str(snipe_id))
    lvl = str(level or "").lower()
    if lvl == "warning":
        lvl = "warn"
    if lvl in LEVELS and lvl != "debug":
        where.append("level IN (%s)" % ",".join("?" for _ in LEVELS[LEVELS.index(lvl):]))
        args.extend(LEVELS[LEVELS.index(lvl):])
    if since_id:
        where.append("id > ?")
        args.append(int(since_id))
    if before_id:
        where.append("id < ?")
        args.append(int(before_id))
    if after_ts:
        where.append("ts >= ?")
        args.append(float(after_ts))
    if q:
        like = "%" + str(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")[:80] + "%"
        where.append("(message LIKE ? ESCAPE '\\' OR details_json LIKE ? ESCAPE '\\' OR snipe_name LIKE ? ESCAPE '\\' OR site LIKE ? ESCAPE '\\')")
        args.extend([like, like, like, like])
    sql = f"SELECT * FROM app_events WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(1000, int(limit or 200))))
    try:
        with db.connect(db_path) as conn:
            rows = [_row(r) for r in conn.execute(sql, args).fetchall()]
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        r["message"] = str(_redact(r.get("message") or ""))
        r["snipe_name"] = str(_redact(r.get("snipe_name") or ""))
        r["details"] = _redact(r.get("details") or {})
        r.pop("user_id", None)
    return rows


def site_health(user_id: str, *, include_host: bool = False, db_path: Any = None, sites: Iterable[str] = ()) -> dict[str, dict[str, Any]]:
    """Per site, from this user's own site events: last success, last error, blocked or not."""
    out: dict[str, dict[str, Any]] = {}
    for s in sites:
        key = str(s or "").lower()
        if key:
            out[key] = {"site": key, "last_ok_at": 0.0, "last_error_at": 0.0, "last_error": "", "blocked": False, "status": "unknown", "items": None}
    try:
        with db.connect(db_path) as conn:
            uid_sql = "(user_id=? OR user_id='')" if include_host else "user_id=?"
            rows = conn.execute(
                f"SELECT site, level, ts, message, details_json FROM app_events WHERE {uid_sql} AND source='site' AND site<>'' "
                "AND id IN (SELECT MAX(id) FROM app_events WHERE " + uid_sql + " AND source='site' AND site<>'' GROUP BY site, level IN ('warn','error'))",
                (str(user_id or ""), str(user_id or "")),
            ).fetchall()
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        key = str(r["site"])
        h = out.setdefault(key, {"site": key, "last_ok_at": 0.0, "last_error_at": 0.0, "last_error": "", "blocked": False, "status": "unknown", "items": None})
        try:
            det = json.loads(r["details_json"] or "{}")
        except Exception:  # noqa: BLE001
            det = {}
        if r["level"] in ("warn", "error"):
            h["last_error_at"] = float(r["ts"])
            h["last_error"] = str(_redact(r["message"] or ""))[:160]
            h["_blocked"] = bool(det.get("blocked"))
        else:
            h["last_ok_at"] = float(r["ts"])
            h["items"] = det.get("items")
    for h in out.values():
        failing = h["last_error_at"] > h["last_ok_at"]
        h["blocked"] = bool(failing and h.pop("_blocked", False))
        h.pop("_blocked", None)
        if failing:
            h["status"] = "blocked" if h["blocked"] else "error"
        elif h["last_ok_at"]:
            h["status"] = "ok"
    return out


def _ago(ts: float, now: float) -> str:
    if not ts:
        return "never"
    sec = max(0, int(now - ts))
    if sec < 90:
        return f"{sec}s ago"
    if sec < 5400:
        return f"{sec // 60}m ago"
    if sec < 172800:
        return f"{sec // 3600}h ago"
    return f"{sec // 86400}d ago"


def format_line(ev: dict[str, Any], *, with_details: bool = True) -> str:
    """One event as a single plain line: time, level, where, message, key details."""
    t = time.strftime("%m-%d %H:%M:%S", time.gmtime(float(ev.get("ts") or 0)))
    where = "/".join(x for x in (ev.get("source"), ev.get("site"), ev.get("snipe_name") or ev.get("snipe_id")) if x)
    line = f"{t} {str(ev.get('level') or 'info').upper():5} [{where}] {ev.get('message') or ''}"
    det = ev.get("details") or {}
    if with_details and isinstance(det, dict):
        bits = []
        for k in ("status", "items", "ms", "blocked", "proxy", "error_type", "error", "grade", "reason", "used", "cap"):
            if k in det and det[k] not in (None, "", False):
                bits.append(f"{k}={det[k]}")
        if bits:
            line += " (" + ", ".join(str(b) for b in bits)[:240] + ")"
        tb = det.get("traceback")
        if tb:
            line += "\n    " + str(tb).strip().replace("\n", "\n    ")[-600:]
    return str(_redact(line))


def support_bundle(
    *,
    version: str,
    build: str,
    mode: str,
    enabled_sites: list[str],
    health: dict[str, dict[str, Any]],
    snipe_count: int,
    ai_provider: str,
    proxy_count: int,
    events: list[dict[str, Any]],
    autocheck: dict[str, Any] | None = None,
    now: float | None = None,
) -> str:
    """The whole support block as plain text (already redacted)."""
    now = float(now if now is not None else time.time())
    lines = [
        "Atlas support bundle",
        f"Version: {version} ({build}, {mode})",
        f"System: {platform.system()} {platform.release()}, Python {platform.python_version()}",
        f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now))} UTC",
        f"Sites on: {', '.join(enabled_sites) if enabled_sites else 'none'}",
        f"Snipes: {int(snipe_count)}",
        f"AI provider: {ai_provider or 'none'}",
        f"Proxies: {int(proxy_count)}",
    ]
    if autocheck:
        lines.append(
            f"Auto photo checks: {'on' if autocheck.get('enabled') else 'off'}, {autocheck.get('used', 0)}/{autocheck.get('cap', 0)} today"
            + (f", paused: {autocheck.get('paused_reason')}" if autocheck.get("paused_reason") else "")
        )
    if health:
        lines.append("Site health:")
        for key in sorted(health):
            h = health[key]
            state = {"ok": "ok", "blocked": "BLOCKED", "error": "ERROR"}.get(str(h.get("status")), "no scans yet")
            bit = f"  {key}: {state}, last ok {_ago(float(h.get('last_ok_at') or 0), now)}"
            if h.get("last_error_at"):
                bit += f", last error {_ago(float(h['last_error_at']), now)}: {h.get('last_error') or ''}"
            lines.append(bit)
    lines.append(f"Recent log ({len(events)} lines, newest last):")
    for ev in reversed(events):
        lines.append(format_line(ev))
    return str(_redact("\n".join(lines)))


def discord_block(text: str, limit: int = DISCORD_LIMIT) -> str:
    """Wrap ``text`` in a code block that fits one Discord message (drops the oldest log lines)."""
    fence_open, fence_close = "```\n", "\n```"
    room = limit - len(fence_open) - len(fence_close)
    body = str(text or "").replace("```", "'''")
    if len(body) <= room:
        return fence_open + body + fence_close
    head, sep, log = body.partition("Recent log")
    note = "… older lines cut, use Copy full log\n"
    if sep:
        log_lines = (sep + log).split("\n")
        title, rest = log_lines[0], log_lines[1:]
        budget = room - len(head) - len(title) - 1 - len(note)
        kept: list[str] = []
        for ln in reversed(rest):
            if budget - (len(ln) + 1) < 0:
                break
            kept.insert(0, ln)
            budget -= len(ln) + 1
        body = head + title + "\n" + note + "\n".join(kept)
    if len(body) > room:
        body = body[: room - 1] + "…"
    return fence_open + body + fence_close


__all__ = [
    "DISCORD_LIMIT",
    "LEVELS",
    "SOURCES",
    "build_event",
    "discord_block",
    "format_line",
    "list_events",
    "prune",
    "recent_in_memory",
    "record",
    "set_process",
    "short_traceback",
    "site_health",
    "support_bundle",
]
