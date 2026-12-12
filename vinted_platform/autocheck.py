# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Automatic photo checks: run the AI photo check on new deals by themselves (opt-in).

Off by default. Settings > AI model turns it on for every snipe; each snipe can say
on, off or follow Settings (``watchlists.auto_photo_check``). It costs what a manual
"Verify photo" costs: one Atlas AI credit per check, or a call on the user's own key.

Rules
* Only new deals that passed the snipe's filters (Stage 1 qualified) are queued.
* Skipped: no photo, already checked, over the snipe's max price (unless the user ticked
  "check everything"), and anything Stage 1 rejected.
* A daily cap the user sets (default 50) is reserved atomically in ``ai_autocheck`` before
  each call, so two processes can never overspend it; a call that did not happen gives
  its slot back.
* Hosted accounts paying with pooled credits go through ``db.consume_ai_credit`` (risk,
  host cap, velocity cap, balance) before any call.
* Out of credits, a bad key or no model pauses the user's checks with a reason the app
  shows; they resume when the AI settings change, when the user presses Resume, or on a
  quiet retry every 15 minutes. Network errors back off (30 s doubling to 15 min).
* The scanner only enqueues: a bounded queue and two worker threads do the calls.
  Everything is written to the support log (source ``auto_check``).
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Any

from vinted_platform import config, db

DEFAULT_CAP = 50
MAX_CAP = 1000
QUEUE_MAX = 200
WORKERS = 2
START_DELAY_SEC = 3.0
RETRY_PAUSED_SEC = 900.0
BACKOFF_MIN_SEC = 30.0
BACKOFF_MAX_SEC = 900.0
MAX_ATTEMPTS = 3

PAUSE_WORDS = {
    "out_of_credits": "Atlas AI is out of credits. Top up in Settings, AI model.",
    "key_invalid": "Your AI key was not accepted. Check it in Settings, AI model.",
    "no_model": "No AI model is set up. Add one in Settings, AI model.",
    "account_cap": "Your account's daily AI check limit is used up. Checks resume tomorrow.",
    "billing": "AI checks are paused on this account. Contact support.",
}

_Q: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=QUEUE_MAX)
_LOCK = threading.Lock()
_THREADS: list[threading.Thread] = []
_PENDING: set[tuple[str, str]] = set()
_BACKOFF: dict[str, tuple[float, float]] = {}  # user -> (until, last_delay)


# ------------------------------------------------------------------ settings
def settings_from_prefs(prefs: dict[str, Any] | None) -> dict[str, Any]:
    p = prefs or {}
    try:
        cap = int(p.get("auto_photo_check_cap", DEFAULT_CAP))
    except (TypeError, ValueError):
        cap = DEFAULT_CAP
    return {
        "enabled": bool(p.get("auto_photo_check", False)),
        "cap": max(1, min(MAX_CAP, cap)),
        "check_all": bool(p.get("auto_photo_check_all", False)),
    }


def enabled_for_snipe(settings: dict[str, Any], snipe: dict[str, Any] | None) -> bool:
    override = db.normalize_auto_photo_check((snipe or {}).get("auto_photo_check"))
    if override == "on":
        return True
    if override == "off":
        return False
    return bool(settings.get("enabled"))


def _photo_check_of(deal: dict[str, Any]) -> dict[str, Any] | None:
    v = deal.get("stage2_verdict")
    if isinstance(v, dict) and isinstance(v.get("photo_verify"), dict):
        return v["photo_verify"]
    return None


def _over_max(deal: dict[str, Any], snipe: dict[str, Any] | None) -> bool:
    flags = [str(f if isinstance(f, str) else (f or {}).get("code", "")).lower() for f in (deal.get("stage1_flags") or [])]
    if "over_budget" in flags or "over_budget_offer" in flags:
        return True
    if not snipe:
        return False
    try:
        from vinted_platform import fx as _fx

        local = _fx.localize_watchlist(snipe, _fx.resolve_currency(deal))
        cap = float(local.get("max_price") or 0)
        price = float(deal.get("price") or 0)
        return cap > 0 and price > cap
    except Exception:
        return False


def skip_reason(deal: dict[str, Any], snipe: dict[str, Any] | None, *, check_all: bool = False) -> str:
    """Why this deal is not checked automatically, or '' when it should be."""
    from vinted_platform import detector

    if not deal or not deal.get("id"):
        return "no_deal"
    if _photo_check_of(deal):
        return "already_checked"
    if not detector._photo_urls(deal):  # noqa: SLF001 - same photo list the check uses
        return "no_photo"
    if str(deal.get("status") or "new") in ("dismissed", "bought"):
        return "not_new"
    if not check_all and _over_max(deal, snipe):
        return "over_max"
    return ""


SKIP_WORDS = {
    "already_checked": "already checked",
    "no_photo": "no photo",
    "over_max": "over your max price",
    "not_new": "dismissed or bought",
    "no_deal": "deal gone",
}


# ------------------------------------------------------------------ state (shared)
def _today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now if now is not None else time.time()))


def get_state(user_id: str, *, db_path: Any = None, prefs: dict[str, Any] | None = None) -> dict[str, Any]:
    """Today's count, the cap and any pause, for Settings and the support bundle."""
    if prefs is None:
        from vinted_platform import detector

        prefs = detector.load_user_prefs(user_id, db_path=db_path)
    st = settings_from_prefs(prefs)
    row = None
    try:
        with db.connect(db_path) as conn:
            row = conn.execute("SELECT * FROM ai_autocheck WHERE user_id=?", (str(user_id),)).fetchone()
    except Exception:
        row = None
    used = int(row["used"]) if row and row["day"] == _today() else 0
    reason = str(row["paused_reason"]) if row else ""
    return {
        **st,
        "used": used,
        "remaining": max(0, st["cap"] - used),
        "paused_reason": reason,
        "paused_message": PAUSE_WORDS.get(reason, ""),
        "paused_at": float(row["paused_at"] or 0) if row and reason else 0.0,
        "retry_at": float(row["retry_at"] or 0) if row and reason else 0.0,
        "last_error": str(row["last_error"] or "") if row else "",
        "queued": sum(1 for u, _ in list(_PENDING) if u == str(user_id)),
    }


def reserve_slot(user_id: str, cap: int, *, db_path: Any = None, now: float | None = None) -> dict[str, Any]:
    """Atomically take one of today's checks. ``ok`` False when the cap is used up."""
    today = _today(now)
    t = float(now if now is not None else time.time())
    with db.connect(db_path, immediate=True) as conn:
        row = conn.execute("SELECT day, used FROM ai_autocheck WHERE user_id=?", (str(user_id),)).fetchone()
        used = int(row["used"]) if row and row["day"] == today else 0
        if used >= int(cap):
            return {"ok": False, "used": used, "cap": int(cap)}
        if row:
            conn.execute("UPDATE ai_autocheck SET day=?, used=?, updated_at=? WHERE user_id=?", (today, used + 1, t, str(user_id)))
        else:
            conn.execute("INSERT INTO ai_autocheck (user_id, day, used, updated_at) VALUES (?, ?, ?, ?)", (str(user_id), today, 1, t))
    return {"ok": True, "used": used + 1, "cap": int(cap)}


def release_slot(user_id: str, *, db_path: Any = None) -> None:
    """Give back a slot for a check that never ran (paused, error before the call)."""
    try:
        with db.connect(db_path, immediate=True) as conn:
            conn.execute(
                "UPDATE ai_autocheck SET used=MAX(0, used-1) WHERE user_id=? AND day=?",
                (str(user_id), _today()),
            )
    except Exception:
        pass


def pause(user_id: str, reason: str, *, error: str = "", retry_in: float = RETRY_PAUSED_SEC, db_path: Any = None) -> None:
    t = time.time()
    try:
        with db.connect(db_path, immediate=True) as conn:
            row = conn.execute("SELECT paused_reason FROM ai_autocheck WHERE user_id=?", (str(user_id),)).fetchone()
            was = str(row["paused_reason"]) if row else ""
            if row:
                conn.execute(
                    "UPDATE ai_autocheck SET paused_reason=?, paused_at=COALESCE(CASE WHEN paused_reason=? THEN paused_at END, ?), retry_at=?, last_error=?, updated_at=? WHERE user_id=?",
                    (reason, reason, t, t + retry_in, str(error)[:200], t, str(user_id)),
                )
            else:
                conn.execute(
                    "INSERT INTO ai_autocheck (user_id, day, used, paused_reason, paused_at, retry_at, last_error, updated_at) VALUES (?, ?, 0, ?, ?, ?, ?, ?)",
                    (str(user_id), _today(), reason, t, t + retry_in, str(error)[:200], t),
                )
    except Exception:
        return
    if was != reason:
        _log(user_id, "warn", f"Automatic photo checks paused: {PAUSE_WORDS.get(reason, reason)}", details={"reason": reason, "error": error}, db_path=db_path)


def resume(user_id: str, *, why: str = "", db_path: Any = None) -> bool:
    """Clear a pause (settings changed, user pressed Resume, or a check worked)."""
    try:
        with db.connect(db_path, immediate=True) as conn:
            row = conn.execute("SELECT paused_reason FROM ai_autocheck WHERE user_id=?", (str(user_id),)).fetchone()
            if not row or not row["paused_reason"]:
                return False
            conn.execute(
                "UPDATE ai_autocheck SET paused_reason='', paused_at=NULL, retry_at=NULL, last_error='', updated_at=? WHERE user_id=?",
                (time.time(), str(user_id)),
            )
    except Exception:
        return False
    _BACKOFF.pop(str(user_id), None)
    _log(user_id, "info", "Automatic photo checks resumed" + (f" ({why})" if why else ""), db_path=db_path)
    return True


def _log(user_id: str, level: str, message: str, *, details: dict[str, Any] | None = None, snipe: dict[str, Any] | None = None, site: str = "", db_path: Any = None) -> None:
    try:
        from vinted_platform import support_log

        support_log.record(
            user_id, level, "auto_check", message, site=site,
            snipe_id=str((snipe or {}).get("id") or ""), snipe_name=str((snipe or {}).get("name") or (snipe or {}).get("query") or ""),
            details=details, db_path=db_path,
        )
    except Exception:
        pass


def _log_cap_reached(user_id: str, used: int, cap: int, db_path: Any) -> None:
    """Once per day per process: the cap is used up, new deals wait for a manual check."""
    try:
        from vinted_platform import support_log

        if support_log.due(("autocheck_cap", user_id, _today(), int(cap)), 86400):
            _log(user_id, "warn", f"Daily cap reached: {used} of {cap} automatic checks used today. New deals wait for a manual check.", details={"used": used, "cap": cap}, db_path=db_path)
    except Exception:
        pass


def _is_paused(state: dict[str, Any], now: float) -> bool:
    return bool(state.get("paused_reason")) and float(state.get("retry_at") or 0) > now


# ------------------------------------------------------------------ queue
def maybe_enqueue(
    user_id: str,
    deal: dict[str, Any],
    snipe: dict[str, Any] | None,
    *,
    db_path: Any = None,
    delay: float = START_DELAY_SEC,
    start_workers: bool = True,
) -> str:
    """Queue a check for a new deal if the user wants one. Returns 'queued' or why not."""
    from vinted_platform import detector

    prefs = detector.load_user_prefs(user_id, db_path=db_path)
    st = settings_from_prefs(prefs)
    if not enabled_for_snipe(st, snipe):
        return "off"
    why = skip_reason(deal, snipe, check_all=st["check_all"])
    if why:
        _log(user_id, "debug", f"Auto check skipped: {SKIP_WORDS.get(why, why)}", details={"reason": why, "deal": deal.get("id")}, snipe=snipe, site=str(deal.get("site") or ""), db_path=db_path)
        return why
    state = get_state(user_id, db_path=db_path, prefs=prefs)
    if _is_paused(state, time.time()):
        return "paused"
    if state["used"] >= st["cap"]:
        _log_cap_reached(user_id, state["used"], st["cap"], db_path)
        return "cap_reached"
    key = (str(user_id), str(deal["id"]))
    with _LOCK:
        if key in _PENDING:
            return "already_queued"
        job = {"user_id": str(user_id), "deal_id": str(deal["id"]), "snipe_id": str((snipe or {}).get("id") or deal.get("watchlist_id") or ""), "db_path": db_path, "not_before": time.monotonic() + max(0.0, delay), "attempt": 0}
        try:
            _Q.put_nowait(job)
        except queue.Full:
            _log(user_id, "warn", "Auto check queue is full, this deal was not checked", details={"deal": deal.get("id")}, db_path=db_path)
            return "queue_full"
        _PENDING.add(key)
    if start_workers:
        _ensure_workers()
    return "queued"


def _ensure_workers() -> None:
    with _LOCK:
        alive = [t for t in _THREADS if t.is_alive()]
        _THREADS[:] = alive
        for i in range(WORKERS - len(alive)):
            t = threading.Thread(target=_worker, name=f"atlas-autocheck-{len(alive) + i}", daemon=True)
            t.start()
            _THREADS.append(t)


def _worker() -> None:
    while True:
        try:
            job = _Q.get(timeout=60)
        except queue.Empty:
            continue
        try:
            wait = job["not_before"] - time.monotonic()
            until, _ = _BACKOFF.get(job["user_id"], (0.0, 0.0))
            wait = max(wait, until - time.monotonic())
            if wait > 0:
                time.sleep(min(wait, BACKOFF_MAX_SEC))
            result = process(job)
            if result.get("retry") and job.get("attempt", 0) + 1 < MAX_ATTEMPTS:
                job = {**job, "attempt": job.get("attempt", 0) + 1, "not_before": time.monotonic()}
                try:
                    _Q.put_nowait(job)
                    continue
                except queue.Full:
                    pass
        except Exception:
            pass
        finally:
            _Q.task_done()
        with _LOCK:
            _PENDING.discard((job["user_id"], job["deal_id"]))


def drain(timeout: float = 10.0) -> list[dict[str, Any]]:
    """Run every queued job now in this thread (tests, one-shot tools). Ignores delays."""
    out: list[dict[str, Any]] = []
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            job = _Q.get_nowait()
        except queue.Empty:
            break
        try:
            out.append(process(job))
        finally:
            _Q.task_done()
            with _LOCK:
                _PENDING.discard((job["user_id"], job["deal_id"]))
    return out


def _backoff(user_id: str) -> float:
    _, last = _BACKOFF.get(user_id, (0.0, 0.0))
    delay = BACKOFF_MIN_SEC if last <= 0 else min(BACKOFF_MAX_SEC, last * 2)
    _BACKOFF[user_id] = (time.monotonic() + delay, delay)
    return delay


def _hosted() -> bool:
    import os

    raw = os.environ.get("VINTED_MODE") or getattr(config, "MODE", "selfhost") or "selfhost"
    return str(raw).strip().lower() == "hosted"


# ------------------------------------------------------------------ one check
def process(job: dict[str, Any], *, llm_caller: Any = None) -> dict[str, Any]:
    """Run one automatic photo check. Never raises; returns what happened."""
    from vinted_platform import detector

    user_id = str(job.get("user_id") or "")
    deal_id = str(job.get("deal_id") or "")
    db_path = job.get("db_path")
    try:
        user = db.get_user(user_id, db_path=db_path)
        deal = db.get_deal(user_id, deal_id, db_path=db_path) if user else None
        if not user or not deal:
            return {"ok": False, "skipped": "no_deal"}
        snipe = db.get_watchlist(user_id, str(deal.get("watchlist_id") or job.get("snipe_id") or ""), db_path=db_path) if deal.get("watchlist_id") or job.get("snipe_id") else None
        prefs = detector.load_user_prefs(user_id, db_path=db_path)
        st = settings_from_prefs(prefs)
        if not enabled_for_snipe(st, snipe):
            return {"ok": False, "skipped": "off"}
        why = skip_reason(deal, snipe, check_all=st["check_all"])
        if why:
            return {"ok": False, "skipped": why}
        state = get_state(user_id, db_path=db_path, prefs=prefs)
        if _is_paused(state, time.time()):
            return {"ok": False, "skipped": "paused", "reason": state["paused_reason"]}
        slot = reserve_slot(user_id, st["cap"], db_path=db_path)
        if not slot["ok"]:
            _log_cap_reached(user_id, slot["used"], slot["cap"], db_path)
            return {"ok": False, "skipped": "cap_reached", **slot}
        site = str(deal.get("site") or "")
        ai = detector.resolve_ai_model(user, prefs, db_path=db_path)
        if not ai.get("configured") and llm_caller is None:
            release_slot(user_id, db_path=db_path)
            pause(user_id, "no_model", error="no_ai_model_configured", db_path=db_path)
            return {"ok": False, "paused": "no_model"}
        pooled = _hosted() and str(ai.get("source") or "") in ("in_house", "legacy_vision")
        if pooled:
            credit = db.consume_ai_credit(user_id, ref_id=deal_id, db_path=db_path)
            if not credit.get("ok"):
                release_slot(user_id, db_path=db_path)
                reason = str(credit.get("reason") or "credit_unavailable")
                if reason in ("insufficient_credits", "credits_disabled"):
                    pause(user_id, "out_of_credits", error=reason, db_path=db_path)
                    return {"ok": False, "paused": "out_of_credits", "credit": credit}
                if reason == "daily_check_cap_reached":
                    tomorrow = (int(time.time()) // 86400 + 1) * 86400
                    pause(user_id, "account_cap", error=reason, retry_in=max(60.0, tomorrow - time.time()), db_path=db_path)
                    return {"ok": False, "paused": "account_cap", "credit": credit}
                if reason == "billing_risk_disputed":
                    pause(user_id, "billing", error=reason, retry_in=86400.0, db_path=db_path)
                    return {"ok": False, "paused": "billing", "credit": credit}
                delay = _backoff(user_id)
                _log(user_id, "warn", f"Auto check waiting {int(delay)}s: {reason.replace('_', ' ')}", details={"reason": reason}, snipe=snipe, site=site, db_path=db_path)
                return {"ok": False, "backoff": delay, "retry": True, "credit": credit}
        started = time.monotonic()
        result = detector.verify_deal_photo(user_id, deal, snipe, ai=ai, prefs=prefs, llm_caller=llm_caller, db_path=db_path)
        ms = int((time.monotonic() - started) * 1000)
        if result.get("ok"):
            _BACKOFF.pop(user_id, None)
            if state.get("paused_reason"):
                resume(user_id, why="a check worked", db_path=db_path)
            _log(
                user_id, "info",
                f"Photo checked: grade {result.get('grade')}, {result.get('score')}/100, {result.get('verdict')}",
                details={"deal": deal_id, "grade": result.get("grade"), "score": result.get("score"), "ms": ms, "used": slot["used"], "cap": slot["cap"], "provider": ai.get("provider")},
                snipe=snipe, site=site, db_path=db_path,
            )
            return {"ok": True, "deal_id": deal_id, "grade": result.get("grade"), "used": slot["used"]}
        code = str(result.get("error_code") or result.get("error") or "verify_failed")
        if pooled:
            try:
                db.adjust_credits(user_id, 1, "ai_check_refund", ref_id=deal_id, db_path=db_path)
            except Exception:
                pass
        release_slot(user_id, db_path=db_path)
        if code == "atlas_ai_no_credits":
            pause(user_id, "out_of_credits", error=code, db_path=db_path)
            return {"ok": False, "paused": "out_of_credits"}
        if code in ("atlas_ai_key_invalid", "atlas_ai_request_rejected"):
            pause(user_id, "key_invalid", error=code, db_path=db_path)
            return {"ok": False, "paused": "key_invalid"}
        if code == "no_ai_model_configured":
            pause(user_id, "no_model", error=code, db_path=db_path)
            return {"ok": False, "paused": "no_model"}
        delay = _backoff(user_id)
        _log(
            user_id, "error", f"Auto photo check failed ({code}), next try in {int(delay)}s",
            details={"deal": deal_id, "error": code, "ms": ms, "provider": ai.get("provider"), "notes": result.get("authenticity_notes")},
            snipe=snipe, site=site, db_path=db_path,
        )
        return {"ok": False, "error": code, "backoff": delay, "retry": True}
    except Exception as exc:  # noqa: BLE001
        try:
            from vinted_platform import support_log

            _log(user_id, "error", f"Auto photo check crashed: {type(exc).__name__}", details={"deal": deal_id, "error_type": type(exc).__name__, "error": str(exc)[:300], "traceback": support_log.short_traceback(exc)}, db_path=db_path)
        except Exception:
            pass
        return {"ok": False, "error": f"crash:{type(exc).__name__}"}


def reset_for_tests() -> None:
    with _LOCK:
        while True:
            try:
                _Q.get_nowait()
                _Q.task_done()
            except queue.Empty:
                break
        _PENDING.clear()
        _BACKOFF.clear()


__all__ = [
    "DEFAULT_CAP",
    "PAUSE_WORDS",
    "drain",
    "enabled_for_snipe",
    "get_state",
    "maybe_enqueue",
    "pause",
    "process",
    "release_slot",
    "reserve_slot",
    "resume",
    "settings_from_prefs",
    "skip_reason",
]
