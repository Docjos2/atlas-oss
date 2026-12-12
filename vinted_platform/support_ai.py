# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Grounded, read-only AI support for Atlas Vinted (Discord + Email).

Safety rules baked into this module:

* The LLM only sees short excerpts of this project's own docs plus a whitelist
  of non-secret database facts.
* No cookies, passwords, API keys, tokens or raw email content are ever sent
  to the LLM or written to the audit trail.
* Escalations (billing/legal/account deletion/outages) page the owner through
  ``ops_watchdog`` lazily and are also recorded as an incident + audit entry.
* Every external call is best-effort: a missing key, SMTP server, watchdog or
  malformed LLM response degrades to a deterministic, grounded answer.
"""
from __future__ import annotations

import email.utils
import hmac
import imaplib
import importlib
import inspect
import json
import os
import re
import smtplib
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable
from urllib import request as _url_request

from vinted_platform import config, db, scheduler

PLATFORM_DIR = Path(__file__).resolve().parent
PLAYBOOK_PATH = PLATFORM_DIR / "docs" / "FLIPPING_PLAYBOOK.md"
README_PATH = PLATFORM_DIR / "README.md"

MAX_KNOWLEDGE_CHARS = 4500
CATEGORIES = {"setup", "billing", "cookies", "speed", "autobuy", "bug", "other"}

_KNOWLEDGE_CACHE: str | None = None

# ---------------------------------------------------------------------------
# redaction / small helpers
# ---------------------------------------------------------------------------

_SECRET_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(?:sk-or-v1|sk)-\w[\w\-]{10,}"), "[redacted_key]"),
    (re.compile(r"\bvp_(?:api|mcp)_[\w\-]{8,}"), "[redacted_token]"),
    (re.compile(r"(?i)\bbearer\s+[\w.\-]{8,}"), "Bearer [redacted]"),
    (re.compile(r"(?i)\b(cookie|password|passwd|api[_-]?key|secret|token)\s*[:=]\s*[^\s,;]+"), r"\1=[redacted]"),
    (re.compile(r"(?i)(cookie\s*:\s*)[^\r\n]{8,}"), r"\1[redacted]"),
)


def _redact_secrets(text: Any, limit: int = 800) -> str:
    """Strip credentials that a user may have pasted into a support message."""
    value = "" if text is None else str(text)
    for pattern, replacement in _SECRET_REDACTIONS:
        value = pattern.sub(replacement, value)
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[: max(0, limit - 1)].rstrip() + "…"
    return value


def _setting(env_name: str, default: Any = "") -> Any:
    """Read an env var, falling back to config (which was read at import)."""
    val = os.environ.get(env_name)
    if val is not None and val != "":
        return val
    return getattr(config, env_name, default)


def _header_get(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    if not isinstance(headers, dict):
        try:
            headers = dict(headers)
        except Exception:
            return ""
    wanted = name.strip().lower()
    for key, value in headers.items():
        if str(key).strip().lower() == wanted:
            if isinstance(value, (list, tuple)):
                return " ".join(str(v) for v in value)
            return "" if value is None else str(value)
    return ""


def _invoke(fn: Callable[..., Any], candidates: dict[str, Any], positional_keys: tuple[str, ...]) -> Any:
    """Call an injected collaborator without assuming its exact signature."""
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
    except (TypeError, ValueError):
        return fn(**candidates) if candidates else fn()

    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**candidates)

    kwargs = {
        name: value
        for name, value in candidates.items()
        if name in params
        and params[name].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    required = [
        name
        for name, p in params.items()
        if p.default is inspect.Parameter.empty
        and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    ]
    if kwargs and all(r in kwargs for r in required):
        return fn(**kwargs)

    max_pos = sum(
        1
        for p in params.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    )
    if max_pos:
        return fn(*[candidates[k] for k in positional_keys if k in candidates][:max_pos])
    return fn()


# ---------------------------------------------------------------------------
# 1. Grounded knowledge loader
# ---------------------------------------------------------------------------

def _cap_text(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - 24)].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{cut} … [excerpt truncated]"


def _doc_excerpt(path: Path, markers: tuple[str, ...], budget: int) -> str:
    """Keep only useful heading sections from a doc, not the whole file."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return ""
    selected: list[str] = []
    active = False
    section_chars = 0
    per_section = max(240, budget // max(1, len(markers)))
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            active = any(marker in stripped.lower() for marker in markers)
            section_chars = 0
            if active:
                selected.append(stripped[:per_section])
                section_chars += len(stripped[:per_section])
            continue
        if not (active and stripped):
            continue
        if stripped.startswith("```") and len(selected) > 6:
            continue  # skip long code fences; keep the prose around them
        if section_chars + len(stripped) > per_section:
            active = False  # this section is represented; move on to the next marker
            continue
        selected.append(stripped)
        section_chars += len(stripped) + 1
        if len("\n".join(selected)) >= budget:
            break
    return _cap_text("\n".join(selected), budget)


def load_knowledge_context() -> str:
    """Short, cached excerpt of the platform's own docs for LLM grounding."""
    global _KNOWLEDGE_CACHE
    if _KNOWLEDGE_CACHE is not None:
        return _KNOWLEDGE_CACHE

    playbook = _doc_excerpt(
        PLAYBOOK_PATH,
        (
            "1. how the 3-layer edge works",
            "2. speed budget explained",
            "3. how to write killer",
            "4. autobuy safety checklist",
            "6. sleep hours",
        ),
        2300,
    )
    readme = _doc_excerpt(
        README_PATH,
        (
            "atlas vinted",
            "3. connecting vinted cookies",
            "4. three ways",
            "5. flipping edge",
            "6. sleep / active hours",
            "9. troubleshooting",
        ),
        1900,
    )
    parts = []
    if playbook:
        parts.append("PLAYBOOK:\n" + playbook)
    if readme:
        parts.append("README:\n" + readme)
    context = _cap_text("\n\n".join(parts), MAX_KNOWLEDGE_CHARS)
    if not context:
        context = (
            "Atlas Vinted flow: watch -> eBay sold comps -> grade -> buy. "
            "Keep dry run on until safe; sessions expire and need fresh cookies."
        )
    _KNOWLEDGE_CACHE = context
    return context


# ---------------------------------------------------------------------------
# 2. Safe read-only user diagnostics
# ---------------------------------------------------------------------------

def _default_diagnostics() -> dict[str, Any]:
    speed = {"label": "Unknown", "rpm_budget": 0, "max_watchlists": 0, "min_poll_sec": 0,
             "throttled": False, "slowdown_message": "", "upgrade_hint": ""}
    try:
        speed = dict(scheduler.tier_speed_budget(None))
    except Exception:
        pass
    return {
        "user_found": False,
        "tier": "unknown",
        "active_now": None,
        "active_hint": "no user profile found",
        "ai_mode": "",
        "ai_credits_enabled": False,
        "ai_credits_balance": 0,
        "ai_daily_check_cap": 0,
        "dry_run_global": True,
        "watchlist_count": 0,
        "enabled_watchlists": 0,
        "speed_plan": {
            k: speed.get(k)
            for k in ("label", "rpm_budget", "max_watchlists", "min_poll_sec",
                      "throttled", "slowdown_message", "upgrade_hint")
        },
        "account_statuses": [],
    }


def _find_user(user_email: str = "", user_id: str = "", db_path: Any = None) -> dict[str, Any] | None:
    try:
        if user_email and str(user_email).strip():
            user = db.get_user_by_email(str(user_email).strip(), db_path=db_path)
            if user:
                return user
        if user_id and str(user_id).strip():
            return db.get_user(str(user_id).strip(), db_path=db_path)
    except Exception:
        return None
    return None


def collect_user_diagnostics(
    user_email: str = "", user_id: str = "", *, db_path: Any = None
) -> dict[str, Any]:
    """Whitelisted, non-secret snapshot of a user's settings for support triage."""
    diag = _default_diagnostics()
    user = _find_user(user_email, user_id, db_path=db_path)
    if not user:
        return diag

    uid = str(user.get("id") or "")
    diag["user_found"] = True
    diag["tier"] = str(user.get("tier") or "unknown")
    diag["ai_mode"] = str(user.get("ai_mode") or "")
    diag["ai_credits_enabled"] = bool(user.get("ai_credits_enabled"))
    try:
        diag["ai_credits_balance"] = int(user.get("ai_credits_balance") or 0)
    except (TypeError, ValueError):
        diag["ai_credits_balance"] = 0
    try:
        diag["ai_daily_check_cap"] = int(user.get("ai_daily_check_cap") or 0)
    except (TypeError, ValueError):
        diag["ai_daily_check_cap"] = 0
    diag["dry_run_global"] = bool(user.get("dry_run_global"))

    try:
        active, reason = scheduler.is_within_active_hours(user)
        diag["active_now"] = bool(active)
        diag["active_hint"] = str(reason or "")
    except Exception:
        diag["active_now"] = None
        diag["active_hint"] = "active-hours check unavailable"

    watchlists: list[dict[str, Any]] = []
    try:
        watchlists = db.list_watchlists(uid, enabled_only=False, db_path=db_path) or []
        diag["watchlist_count"] = len(watchlists)
        diag["enabled_watchlists"] = sum(1 for w in watchlists if w and w.get("enabled", True))
    except Exception:
        pass

    try:
        plan = scheduler.compute_effective_poll_plan(user, watchlists) or {}
        diag["speed_plan"] = {
            k: plan.get(k)
            for k in ("label", "rpm_budget", "max_watchlists", "min_poll_sec", "active_watchlists",
                      "effective_poll_sec", "priority_poll_sec", "throttled",
                      "slowdown_message", "upgrade_hint")
        }
    except Exception:
        pass

    try:
        accounts = db.list_accounts(uid, include_cookies=False, db_path=db_path) or []
        statuses = []
        for acc in accounts:
            try:
                cookie_count = int(acc.get("cookie_count") or 0)
            except (TypeError, ValueError):
                cookie_count = 0
            statuses.append({
                "label": _redact_secrets(acc.get("label"), 80),
                "domain": _redact_secrets(acc.get("domain"), 80),
                "status": _redact_secrets(acc.get("status"), 80),
                "cookie_count": cookie_count,
                "last_error": _redact_secrets(acc.get("last_error"), 200),
            })
        diag["account_statuses"] = statuses
    except Exception:
        pass

    # Last-resort guarantee: no secret-looking value may escape.
    return _scrub_diagnostics(diag)


def _scrub_diagnostics(diag: dict[str, Any]) -> dict[str, Any]:
    forbidden = {"password", "password_hash", "api_token", "mcp_token", "byok_api_key",
                 "cookies", "cookie", "secret", "proxy_url", "email"}
    out: dict[str, Any] = {}
    for key, value in diag.items():
        if str(key).lower() in forbidden:
            continue
        if isinstance(value, str):
            out[key] = _redact_secrets(value, 300)
        elif isinstance(value, list):
            out[key] = [
                {k: (_redact_secrets(v, 300) if isinstance(v, str) else v) for k, v in item.items()}
                if isinstance(item, dict) else item
                for item in value
            ]
        elif isinstance(value, dict):
            out[key] = {
                k: (_redact_secrets(v, 300) if isinstance(v, str) else v) for k, v in value.items()
            }
        else:
            out[key] = value
    return out


# ---------------------------------------------------------------------------
# 3. Escalation detection
# ---------------------------------------------------------------------------

_ESCALATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("refund request", re.compile(r"(?i)\b(refund|refunded|money back|chargeback|charge back|reversal)\b")),
    ("billing dispute", re.compile(r"(?i)\b(billing dispute|billing issue|dispute (?:the|my|this) charge|charged (?:me )?twice|double charged|overcharged|wrong charge|invoice (?:is )?wrong|cancel my subscription)\b")),
    ("legal threat", re.compile(r"(?i)\b(lawyer|attorney|legal action|legal threat|lawsuit|suing|sue you|small claims|regulator|report you to|gdpr request|dmca)\b")),
    ("account deletion", re.compile(r"(?i)\b(delete|close|remove|erase|deactivate)\s+(?:my|the|our)?\s*(?:account|data|profile)\b|\baccount deletion\b|\bright to erasure\b")),
    ("outage or bug report", re.compile(r"(?i)\b(outage|service down|site is down|platform is down|app is down|system down|all down|not working|total(?:ly)? broken|crash(?:ed|ing)?|bug report|found a bug|reproducible bug|500 error|error 500|cannot access|can't access|can't log in|cannot log in)\b")),
)


def detect_escalation(message: str) -> tuple[bool, str]:
    """Return (needs_human, short reason) for issues a bot must not own."""
    text = _redact_secrets(message, 2000).lower()
    for reason, pattern in _ESCALATION_PATTERNS:
        if pattern.search(text):
            return True, reason
    return False, ""


# ---------------------------------------------------------------------------
# 4. Deterministic fast-path troubleshooting
# ---------------------------------------------------------------------------

def _speed_plan(diag: dict[str, Any]) -> dict[str, Any]:
    plan = diag.get("speed_plan")
    return plan if isinstance(plan, dict) else {}


def _bad_sessions(diag: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for acc in (diag.get("account_statuses") or []):
        if not isinstance(acc, dict):
            continue
        status = str(acc.get("status") or "").lower()
        try:
            cookies = int(acc.get("cookie_count") or 0)
        except (TypeError, ValueError):
            cookies = 0
        if "needs_reauth" in status or "expired" in status or cookies <= 0:
            out.append(acc)
    return out


def quick_diagnostic_hint(message: str, diag: dict[str, Any]) -> str:
    """Match the top five flipping-bot issues against real DB state."""
    diag = diag or {}
    text = (message or "").lower()
    hints: list[str] = []

    if any(k in text for k in ("not scanning", "no alerts", "no alert", "no deals", "sleeping")):
        if diag.get("active_now") is False:
            reason = str(diag.get("active_hint") or "outside active hours")
            hints.append(
                f"You're outside your awake window ({reason}), so polling and the cloud agent are "
                "paused by design. Check Agent & Credits → Schedule sleep / active hours, or wait "
                "for your next awake window. (README §6; Playbook §2)"
            )

    if any(k in text for k in ("not buying", "didn't buy", "did not buy", "no autobuy", "buying disabled")):
        if diag.get("dry_run_global") is True:
            hints.append(
                "Global Dry Run is ON, so no real orders will be placed. Turn it off only after the "
                "24h dry run, a conservative spend cap and a min_profit floor are set. (Playbook §4)"
            )

    if any(k in text for k in ("ai not grading", "not grading", "credit blocked", "no credits", "credits")):
        try:
            balance = int(diag.get("ai_credits_balance") or 0)
        except (TypeError, ValueError):
            balance = 0
        if not diag.get("ai_credits_enabled") or balance <= 0:
            hints.append(
                "AI grading needs in-house credits enabled with a positive balance (each "
                "photo-backed check costs 1 credit). Enable them on Agent & Credits or top up; "
                "check your daily cap too. (README §4)"
            )

    if any(k in text for k in ("session expired", "401", "cookie", "reauth", "logged out", "session died")):
        bad = _bad_sessions(diag)
        if bad:
            labels = ", ".join(str(a.get("label") or "account") for a in bad[:3])
            hints.append(
                f"Session check failed for: {labels}. Re-paste fresh cookies from a currently "
                "logged-in browser session on the matching regional domain, then tap Test session. "
                "Never share your cookies with support. (README §3)"
            )

    if any(k in text for k in ("slow", "polling slow", "throttled", "latency", "lagging")):
        plan = _speed_plan(diag)
        if plan.get("throttled"):
            detail = str(plan.get("slowdown_message") or "your RPM budget is shared across active watchlists")
            hint = f"Speed is budget-throttled: {detail}."
            upgrade = str(plan.get("upgrade_hint") or "")
            if upgrade:
                hint += " " + upgrade
            hints.append(hint + " (README §5; Playbook §2)")

    if not hints:
        return ""
    return "\n- " + "\n- ".join(hints)


# ---------------------------------------------------------------------------
# 5. LLM answer (OpenAI-compatible) + graceful fallback
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """You are the support agent for Atlas Vinted. Be concise (max 120 words), friendly and concrete.
Use ONLY the documentation excerpts and the safe diagnostic facts supplied by the user message. Never invent features, prices, endpoints, tiers or promises. Never ask for passwords, cookies, API keys or tokens. If the user asks for a refund/chargeback, legal action, account deletion, or reports an outage/bug, set needs_human=true and say a human will follow up.
Return JSON only, exactly: {"reply": str, "category": "setup"|"billing"|"cookies"|"speed"|"autobuy"|"bug"|"other", "needs_human": bool, "confidence": float}"""


def _llm_messages(message: str, diag: dict[str, Any], hint: str, channel: str) -> list[dict[str, str]]:
    safe_message = _redact_secrets(message, 2000)
    user_text = (
        f"Channel: {_redact_secrets(channel, 40)}\n"
        f"User message: {safe_message}\n"
        f"Deterministic diagnostic hint: {hint or 'none'}\n"
        f"Safe user diagnostics (no secrets): {json.dumps(diag, default=str)[:2500]}\n"
        f"Documentation excerpts:\n{load_knowledge_context()}\n"
        "Remember: JSON only."
    )
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": user_text},
    ]


def _resolve_llm_caller(llm_caller: Any) -> Callable[..., Any] | None:
    if callable(llm_caller):
        return llm_caller
    try:
        create = llm_caller.chat.completions.create
        return create if callable(create) else None
    except Exception:
        return None


def _http_llm(messages: list[dict[str, str]]) -> Any:
    api_key = str(_setting("IN_HOUSE_LLM_API_KEY", "") or "")
    base = str(_setting("IN_HOUSE_LLM_BASE_URL", "https://openrouter.ai/api/v1") or "").rstrip("/")
    model = str(_setting("IN_HOUSE_LLM_MODEL", "deepseek/deepseek-chat") or "")
    payload = json.dumps({"model": model, "messages": messages, "temperature": 0.2, "max_tokens": 350}).encode("utf-8")
    req = _url_request.Request(
        f"{base}/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with _url_request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _extract_llm_content(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, dict):
        if isinstance(raw.get("reply"), str):
            return raw["reply"]
        choices = raw.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0]
            if isinstance(first, dict):
                msg = first.get("message") or {}
                if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                    return msg["content"]
                if isinstance(first.get("text"), str):
                    return first["text"]
        for key in ("content", "text", "output"):
            if isinstance(raw.get(key), str):
                return raw[key]
        return json.dumps(raw, default=str)
    for attr in ("choices", "content", "text"):
        try:
            val = getattr(raw, attr)
        except Exception:
            continue
        if attr == "choices":
            try:
                first = val[0]
                msg = getattr(first, "message", None)
                content = getattr(msg, "content", None) if msg is not None else getattr(first, "text", None)
                if isinstance(content, str):
                    return content
            except Exception:
                pass
        elif isinstance(val, str):
            return val
    return str(raw)


def _parse_llm_answer(raw: Any) -> dict[str, Any] | None:
    content = _extract_llm_content(raw).strip()
    if not content:
        return None
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    parsed: Any = None
    try:
        parsed = json.loads(content)
    except Exception:
        start = content.find("{")
        if start >= 0:
            try:
                parsed, _ = json.JSONDecoder().raw_decode(content[start:])
            except Exception:
                parsed = None
    if isinstance(parsed, dict):
        return parsed
    # Plain-text model output is still a usable reply.
    return {"reply": content, "category": "other", "needs_human": False, "confidence": 0.7}


def _normalize_llm_answer(parsed: dict[str, Any] | None) -> dict[str, Any] | None:
    if not parsed:
        return None
    reply = str(parsed.get("reply") or parsed.get("answer") or "").strip()
    if not reply:
        return None
    category = str(parsed.get("category") or "other").strip().lower()
    if category not in CATEGORIES:
        category = "other"
    try:
        confidence = float(parsed.get("confidence", 0.75))
        if confidence > 1:
            confidence /= 100.0
    except (TypeError, ValueError):
        confidence = 0.75
    confidence = max(0.0, min(1.0, confidence))
    return {
        "reply": _redact_secrets(reply, 2000),
        "category": category,
        "needs_human": bool(parsed.get("needs_human")),
        "confidence": confidence,
    }


def _category_from_message(message: str) -> str:
    text = (message or "").lower()
    if any(k in text for k in ("refund", "chargeback", "bill", "payment", "credit", "subscription", "invoice")):
        return "billing"
    if any(k in text for k in ("cookie", "session", "401", "login", "log in", "reauth")):
        return "cookies"
    if any(k in text for k in ("slow", "polling", "rpm", "throttle", "speed")):
        return "speed"
    if any(k in text for k in ("buy", "autobuy", "dry run", "dry-run", "hold", "spend cap")):
        return "autobuy"
    if any(k in text for k in ("outage", "bug", "crash", "error", "not working", "down")):
        return "bug"
    if any(k in text for k in ("watchlist", "rubric", "grade", "active hours", "sleep", "alert", "comp", "setup")):
        return "setup"
    return "other"


def _fallback_reply(message: str, hint: str, needs_human: bool, reason: str) -> str:
    parts: list[str] = []
    if needs_human:
        label = f" ({reason})" if reason else ""
        parts.append(f"I've flagged this for a human{label} — someone will follow up shortly.")
    if hint:
        parts.append(hint.strip())
    else:
        parts.append(
            "I couldn't spot a setting-level cause from the safe diagnostics available to me. "
            "Try Scan on the affected watchlist, confirm it is enabled and your awake window is active, "
            "then send us the watchlist name, approximate time and the exact error text (never cookies or keys)."
        )
    parts.append(
        "Helpful docs: Flipping & Speed Playbook (speed budget, A/B/C/D rubrics, autobuy safety checklist) "
        "and README §9 Troubleshooting."
    )
    return _redact_secrets("\n\n".join(parts), 2500)


def _ops_alert(reason: str, message: str, channel: str, diag: dict[str, Any], category: str) -> None:
    """Lazy, never-raising owner notification through the ops watchdog."""
    details = {
        "reason": reason,
        "channel": _redact_secrets(channel, 40),
        "category": category,
        "user_found": bool(diag.get("user_found")),
        "message": _redact_secrets(message, 400),
    }
    try:
        mod = None  # ops_watchdog omitted in OSS
        fn = getattr(mod, "post_ops_alert", None)
        if callable(fn):
            _invoke(fn, {
                "title": f"Support escalation: {reason}",
                "message": _redact_secrets(message, 400),
                "summary": f"Support escalation ({channel}): {reason}",
                "reason": reason,
                "details": details,
                "component": "support_ai",
                "severity": "warn",
                "level": "warn",
                "channel": _redact_secrets(channel, 40),
                "category": category,
            }, ("message", "title", "summary"))
    except Exception:
        pass


def _log_escalation(
    *, reason: str, message: str, channel: str, diag: dict[str, Any], category: str, db_path: Any = None
) -> None:
    details = {
        "reason": reason,
        "channel": _redact_secrets(channel, 40),
        "category": category,
        "user_found": bool(diag.get("user_found")),
        "message": _redact_secrets(message, 300),
    }
    try:
        db.create_incident(
            "support_ai", "warn", f"Support escalation ({channel}): {reason}",
            details=details, auto_action="human_review_requested", db_path=db_path,
        )
    except Exception:
        pass


def _audit_escalation(
    user_email: str, user_id: str, *, reason: str, message: str, channel: str,
    category: str, db_path: Any = None,
) -> None:
    details = {
        "reason": reason,
        "channel": _redact_secrets(channel, 40),
        "category": category,
        "message": _redact_secrets(message, 300),
    }
    try:
        user = _find_user(user_email, user_id, db_path=db_path)
        uid = str((user or {}).get("id") or "support_unknown")
        ref = f"support_{int(time.time())}"
        db.log_audit(uid, "support_escalation", ref, details, db_path=db_path)
    except Exception:
        pass


def answer_support_query(
    message: str,
    *,
    user_email: str = "",
    user_id: str = "",
    channel: str = "discord",
    db_path: Any = None,
    llm_caller: Any = None,
) -> dict[str, Any]:
    """Answer a support question with grounded docs + safe user diagnostics."""
    safe_message = _redact_secrets(message or "", 2000)
    try:
        diag = collect_user_diagnostics(user_email, user_id, db_path=db_path)
    except Exception:
        diag = _default_diagnostics()

    needs_human, reason = detect_escalation(safe_message)
    try:
        hint = quick_diagnostic_hint(safe_message, diag)
    except Exception:
        hint = ""

    parsed: dict[str, Any] | None = None
    try:
        caller = _resolve_llm_caller(llm_caller)
        api_key = str(_setting("IN_HOUSE_LLM_API_KEY", "") or "")
        if caller is not None or api_key:
            messages = _llm_messages(safe_message, diag, hint, channel)
            model = str(_setting("IN_HOUSE_LLM_MODEL", "deepseek/deepseek-chat") or "")
            if caller is not None:
                raw = _invoke(caller, {
                    "messages": messages,
                    "prompt": "\n".join(f"{m['role']}: {m['content']}" for m in messages),
                    "model": model,
                    "max_tokens": 350,
                    "temperature": 0.2,
                }, ("messages", "prompt"))
            else:
                raw = _http_llm(messages)
            parsed = _normalize_llm_answer(_parse_llm_answer(raw))
    except Exception:
        parsed = None

    if needs_human or (parsed and parsed.get("needs_human")):
        if not needs_human:
            reason = "flagged by AI triage"
        needs_human = True

    if parsed:
        reply = parsed["reply"]
        category = str(parsed["category"])
        confidence = float(parsed["confidence"])
        if needs_human and "human" not in reply.lower():
            reply = f"I've flagged this for a human ({reason}). " + reply
    else:
        reply = _fallback_reply(safe_message, hint, needs_human, reason)
        category = _category_from_message(safe_message)
        confidence = 0.82 if hint else (0.9 if needs_human else 0.55)

    if needs_human:
        _ops_alert(reason, safe_message, channel, diag, category)
        try:
            _log_escalation(
                reason=reason, message=safe_message, channel=channel, diag=diag,
                category=category, db_path=db_path,
            )
        except Exception:
            pass
        _audit_escalation(
            user_email, user_id, reason=reason, message=safe_message,
            channel=channel, category=category, db_path=db_path,
        )

    return {
        "ok": True,
        "reply": _redact_secrets(reply, 2500),
        "category": category,
        "needs_human": bool(needs_human),
        "confidence": float(confidence),
        "diagnostics_used": bool(diag.get("user_found")),
    }


# ---------------------------------------------------------------------------
# 6. Email support handlers
# ---------------------------------------------------------------------------

def verify_email_webhook_secret(headers: dict, secret: str) -> bool:
    """Constant-time secret check via X-Support-Secret or Bearer authorization."""
    if not secret:
        return False
    expected = str(secret).encode("utf-8")
    candidates = [
        _header_get(headers, "x-support-secret"),
        _header_get(headers, "support-secret"),
    ]
    auth = _header_get(headers, "authorization")
    if auth.lower().startswith("bearer "):
        candidates.append(auth[7:].strip())
    for candidate in candidates:
        if candidate and hmac.compare_digest(str(candidate).encode("utf-8"), expected):
            return True
    return False


def send_support_email(to_email: str, subject: str, body: str) -> bool:
    """Send a reply with stdlib SMTP. Cleanly returns False when unconfigured."""
    host = str(_setting("SUPPORT_SMTP_HOST", "") or "")
    from_email = str(_setting("SUPPORT_FROM_EMAIL", "") or _setting("SUPPORT_SMTP_USER", "") or "")
    if not host or not from_email or not to_email:
        return False
    try:
        port = int(_setting("SUPPORT_SMTP_PORT", 587) or 587)
    except (TypeError, ValueError):
        port = 587
    user = str(_setting("SUPPORT_SMTP_USER", "") or "")
    password = str(_setting("SUPPORT_SMTP_PASS", "") or "")

    msg = EmailMessage()
    msg["From"] = from_email
    msg["To"] = to_email
    msg["Subject"] = subject or "Atlas Vinted support"
    msg.set_content(body or "")

    server: Any = None
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            if hasattr(server, "starttls"):
                server.starttls()
        if user and password and hasattr(server, "login"):
            server.login(user, password)
        if hasattr(server, "send_message"):
            server.send_message(msg)
        else:
            server.sendmail(from_email, [to_email], msg.as_string())
        return True
    except Exception:
        return False
    finally:
        try:
            if server is not None and hasattr(server, "quit"):
                server.quit()
        except Exception:
            pass


def _deep_get(payload: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(payload, dict):
        return None
    lowered = {str(k).lower(): v for k, v in payload.items()}
    for key in keys:
        if key.lower() in lowered and lowered[key.lower()] not in (None, ""):
            return lowered[key.lower()]
    return None


def _extract_email_address(value: Any) -> str:
    raw = str(value or "")
    addr = email.utils.parseaddr(raw)[1]
    if not addr or "@" not in addr:
        match = re.search(r"[\w.+\-]+@[\w.\-]+\.\w+", raw)
        addr = match.group(0) if match else ""
    return addr.strip().lower()


def _extract_body(payload: dict[str, Any]) -> str:
    value = _deep_get(payload, ("text", "plain", "body", "content", "message", "Text", "Body"))
    if isinstance(value, dict):
        nested = _deep_get(value, ("text", "plain", "body", "content"))
        value = nested if nested is not None else ""
    text = str(value or "")
    if "<" in text and ">" in text and not _deep_get(payload, ("text", "plain")):
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
    return text.strip()


def _unpack_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    # SNS-style envelope: {"Message": "{\"from\": ..., \"subject\": ...}"}
    inner = payload.get("Message") or payload.get("message") or payload.get("body")
    if isinstance(inner, str):
        stripped = inner.strip()
        if stripped.startswith("{") and "from" in stripped.lower():
            try:
                decoded = json.loads(stripped)
                if isinstance(decoded, dict):
                    return decoded
            except Exception:
                pass
    return payload


def handle_inbound_email_webhook(
    payload: dict[str, Any],
    headers: dict,
    *,
    db_path: Any = None,
    llm_caller: Any = None,
    mail_sender: Any = None,
) -> dict[str, Any]:
    """Handle one inbound support email: triage, then reply or acknowledge."""
    data = _unpack_payload(payload)
    from_value = _deep_get(data, ("from", "sender", "From", "Sender", "source", "reply_to"))
    from_email = _extract_email_address(from_value)
    subject = str(_deep_get(data, ("subject", "Subject")) or "(no subject)")
    body = _extract_body(data)
    secret = str(_setting("SUPPORT_EMAIL_WEBHOOK_SECRET", "") or "")
    verified = verify_email_webhook_secret(headers, secret) if secret else None
    if secret and not verified:
        return {"ok": False, "status": 401, "error": "invalid_support_email_secret", "secret_verified": False}

    answer = answer_support_query(
        body, user_email=from_email, channel="email", db_path=db_path, llm_caller=llm_caller
    )

    reply_sent = False
    acknowledged = False
    sender = mail_sender if callable(mail_sender) else None
    if sender is None and callable(getattr(mail_sender, "send", None)):
        sender = mail_sender.send
    smtp_ready = bool(_setting("SUPPORT_SMTP_HOST", "") and _setting("SUPPORT_FROM_EMAIL", ""))

    if from_email and body and (sender is not None or smtp_ready):
        reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        if answer.get("needs_human"):
            outbound = (
                "Thanks for reaching out. I've passed your message to a human on our team "
                "for review — we'll follow up shortly. Please don't send passwords, cookies "
                "or API keys by email."
            )
            acknowledged = True
        else:
            outbound = str(answer.get("reply") or "")
        if outbound:
            try:
                if sender is not None:
                    _invoke(sender, {
                        "to_email": from_email, "subject": reply_subject, "body": outbound,
                        "to": from_email, "text": outbound,
                    }, ("to_email", "subject", "body"))
                else:
                    send_support_email(from_email, reply_subject, outbound)
                reply_sent = True
            except Exception:
                reply_sent = False
                acknowledged = False

    return {
        "ok": True,
        "from_email": from_email,
        "subject": subject,
        "body_chars": len(body),
        "secret_verified": verified,
        "needs_human": bool(answer.get("needs_human")),
        "category": answer.get("category", "other"),
        "confidence": answer.get("confidence", 0.0),
        "reply": answer.get("reply", ""),
        "answer": answer,
        "reply_sent": reply_sent,
        "replied": reply_sent,
        "acknowledged": acknowledged,
    }


def _email_body(message: Any) -> str:
    try:
        if message.is_multipart():
            for part in message.walk():
                if part.get_content_type() == "text/plain" and part.get_content_disposition() != "attachment":
                    raw = part.get_payload(decode=True)
                    charset = part.get_content_charset() or "utf-8"
                    return (raw or b"").decode(charset, errors="replace").strip()
            for part in message.walk():
                if part.get_content_type() == "text/html":
                    raw = part.get_payload(decode=True)
                    charset = part.get_content_charset() or "utf-8"
                    html = (raw or b"").decode(charset, errors="replace")
                    return re.sub(r"(?s)<[^>]+>", " ", html).strip()
        raw = message.get_payload(decode=True)
        charset = message.get_content_charset() or "utf-8"
        return (raw or b"").decode(charset, errors="replace").strip()
    except Exception:
        return ""


def poll_imap_inbox_once(
    *, db_path: Any = None, llm_caller: Any = None, mail_sender: Any = None
) -> dict[str, Any]:
    """Poll UNSEEN support mail once and hand each message to the webhook handler."""
    host = str(_setting("SUPPORT_IMAP_HOST", "") or "")
    user = str(_setting("SUPPORT_IMAP_USER", "") or "")
    password = str(_setting("SUPPORT_IMAP_PASS", "") or "")
    if not (host and user and password):
        return {"ok": False, "processed": 0, "replies": [], "reply_count": 0,
                "reason": "imap_not_configured"}

    try:
        port = int(os.environ.get("SUPPORT_IMAP_PORT") or "993")
    except (TypeError, ValueError):
        port = 993

    processed = 0
    replies: list[dict[str, Any]] = []
    client: Any = None
    try:
        client = imaplib.IMAP4_SSL(host, port)
        client.login(user, password)
        client.select("INBOX")
        typ, data = client.search(None, "UNSEEN")
        if str(typ).upper() != "OK":
            return {"ok": False, "processed": 0, "replies": [], "reply_count": 0,
                    "reason": "imap_search_failed"}
        ids = b"".join(data or []).split() if data else []
        for msg_id in ids:
            try:
                typ, msg_data = client.fetch(msg_id, "(RFC822)")
                if str(typ).upper() != "OK" or not msg_data:
                    continue
                chunk = msg_data[0]
                raw = chunk[1] if isinstance(chunk, (tuple, list)) and len(chunk) > 1 else chunk
                if isinstance(raw, str):
                    raw = raw.encode("utf-8", errors="replace")
                message = email.message_from_bytes(raw)
                payload = {
                    "from": message.get("From", ""),
                    "subject": message.get("Subject", ""),
                    "text": _email_body(message),
                }
                result = handle_inbound_email_webhook(
                    payload, {}, db_path=db_path, llm_caller=llm_caller, mail_sender=mail_sender
                )
                processed += 1
                if result.get("reply_sent"):
                    replies.append(result)
            except Exception:
                continue
            finally:
                try:
                    client.store(msg_id, "+FLAGS", "\\Seen")
                except Exception:
                    pass
        return {"ok": True, "processed": processed, "replies": replies, "reply_count": len(replies)}
    except Exception as exc:
        return {
            "ok": False, "processed": processed, "replies": replies,
            "reply_count": len(replies), "error": _redact_secrets(exc, 200),
        }
    finally:
        try:
            if client is not None and hasattr(client, "logout"):
                client.logout()
        except Exception:
            pass
