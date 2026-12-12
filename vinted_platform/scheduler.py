# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Timezone-aware active-hours gate, poll-interval scheduler and background tick runner.

The scheduler is intentionally dependency-free (stdlib only) so it can be imported
by the hosted worker, the self-hosted daemon and the MCP server alike.

Design notes
------------
* Every "is it time yet?" decision is a pure function of the user/watchlist dict
  and a timestamp, which makes it trivially testable and deterministic.
* Sleeping is *not* an error: callers get ``(False, "sleeping (...)")`` and skip
  the tick without burning a proxied request.
* ``BackgroundRunner`` is a tiny daemon-thread loop so the hosted service can run
  without an external cron/celery dependency.
"""
from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from vinted_platform import config

DEFAULT_TIMEZONE = "America/Phoenix"
FALLBACK_TIMEZONE = "UTC"

# Guard against runaway tick loops (configurable, but never faster than this).
MIN_TICK_SEC = 0.5


def _resolve_timezone(name: str | None) -> tuple[ZoneInfo, str]:
    """Return ``(ZoneInfo, label)`` for a user timezone, falling back to UTC."""
    raw = (name or "").strip() or DEFAULT_TIMEZONE
    try:
        tz = ZoneInfo(raw)
        return tz, getattr(tz, "key", raw)
    except Exception:
        tz = ZoneInfo(FALLBACK_TIMEZONE)
        return tz, getattr(tz, "key", FALLBACK_TIMEZONE)


def _coerce_hour(value: Any, default: int) -> int:
    try:
        hour = int(value)
    except (TypeError, ValueError):
        return default
    except Exception:
        return default
    return max(0, min(24, hour))


def _active_window(user: dict[str, Any] | None, watchlist: dict[str, Any] | None) -> tuple[bool, int, int]:
    """Resolve the effective (enabled, start_hour, end_hour) window.

    A watchlist-level ``active_hours_override`` (dict) wins over user defaults.
    """
    user = user or {}
    override = (watchlist or {}).get("active_hours_override")
    user_start = _coerce_hour(user.get("active_start_hour", 0), 0)
    user_end = _coerce_hour(user.get("active_end_hour", 24), 24)
    if isinstance(override, dict) and override:
        enabled = bool(override.get("enabled", True))
        start = _coerce_hour(override.get("start_hour", user_start), user_start)
        end = _coerce_hour(override.get("end_hour", user_end), user_end)
        return enabled, start, end
    enabled = bool(user.get("active_hours_enabled", False))
    return enabled, user_start, user_end


def is_within_active_hours(
    user: dict[str, Any],
    watchlist: dict[str, Any] | None = None,
    now_ts: float | None = None,
) -> tuple[bool, str]:
    """Return ``(allowed, reason)`` for the user's local time.

    Supports daytime windows (``7..23`` -> ``7 <= hour < 23``), overnight wrap
    windows (``22..6`` -> ``hour >= 22 or hour < 6``) and ``start == end`` (24h).
    """
    user = user or {}
    tz, tz_label = _resolve_timezone(user.get("timezone"))
    ts = time.time() if now_ts is None else float(now_ts)
    try:
        local = datetime.fromtimestamp(ts, tz)
    except (OverflowError, OSError, ValueError):
        local = datetime.fromtimestamp(time.time(), tz)
    hour = local.hour

    enabled, start, end = _active_window(user, watchlist)
    if not enabled:
        return True, "always_on"
    if start == end:
        # Same start/end means "round the clock" rather than "never".
        return True, "active"
    if start < end:
        inside = start <= hour < end
    else:
        inside = hour >= start or hour < end
    if inside:
        return True, "active"
    return False, f"sleeping ({hour:02d}:00 outside {start:02d}:00-{end:02d}:00 {tz_label})"


def _tier_value(name: str, default: Any) -> Any:
    return getattr(config, name, default)


def tier_speed_budget(user: dict[str, Any] | None) -> dict[str, Any]:
    """Return the elastic RPM speed budget and entitlements for one user tier."""
    user = user or {}
    tier = str(user.get("tier") or "free").strip().lower()
    mode = str(user.get("mode") or "").strip().lower()
    if tier == "selfhost" or mode == "selfhost":
        return {
            "max_watchlists": int(_tier_value("TURBO_MAX_WATCHLISTS", 100)),
            "min_poll_sec": int(_tier_value("SELFHOST_MIN_POLL_SEC", 10)),
            "rpm_budget": float(_tier_value("SELFHOST_RPM_BUDGET", 60.0)),
            "monthly_credits": int(_tier_value("DEFAULT_PRO_MONTHLY_CREDITS", 500)),
            # Self-host is the free build: no autobuy, no eBay comps or profit maths,
            # exactly what the open-source export ships. Those are Atlas Cloud.
            "autobuy_allowed": False,
            "ebay_comps_allowed": False,
            "label": "Free",
        }
    if tier == "turbo":
        return {
            "max_watchlists": int(_tier_value("TURBO_MAX_WATCHLISTS", 100)),
            "min_poll_sec": int(_tier_value("TURBO_MIN_POLL_SEC", 15)),
            "rpm_budget": float(_tier_value("TURBO_RPM_BUDGET", 45.0)),
            "monthly_credits": int(_tier_value("DEFAULT_TURBO_MONTHLY_CREDITS", 1500)),
            "autobuy_allowed": False,
            "ebay_comps_allowed": False,
            "label": "Turbo",
        }
    if tier == "pro":
        return {
            "max_watchlists": int(_tier_value("PRO_MAX_WATCHLISTS", 50)),
            "min_poll_sec": int(_tier_value("PRO_MIN_POLL_SEC", 15)),
            "rpm_budget": float(_tier_value("PRO_RPM_BUDGET", 12.0)),
            "monthly_credits": int(_tier_value("DEFAULT_PRO_MONTHLY_CREDITS", 500)),
            "autobuy_allowed": False,
            "ebay_comps_allowed": False,
            "label": "Pro",
        }
    return {
        "max_watchlists": int(_tier_value("FREE_MAX_WATCHLISTS", 2)),
        "min_poll_sec": int(_tier_value("FREE_MIN_POLL_SEC", 180)),
        "rpm_budget": float(_tier_value("FREE_RPM_BUDGET", 1.0)),
        "monthly_credits": 0,
        "autobuy_allowed": False,
        "ebay_comps_allowed": False,
        "label": "Free",
    }


def watchlist_site_slots(watchlist: dict[str, Any] | None) -> int:
    """Number of marketplace slots a watchlist consumes from the RPM budget."""
    watchlist = watchlist or {}
    targets = watchlist.get("sites") or [watchlist.get("site") or "vinted"]
    if isinstance(targets, str):
        targets = [targets]
    return max(1, sum(1 for site in targets if str(site or "").strip()))


def compute_effective_poll_plan(
    user: dict[str, Any], watchlists: list[dict[str, Any]]
) -> dict[str, Any]:
    """Allocate a tier's RPM budget across enabled watchlists via water-filling.

    Each watchlist declares its own ``poll_interval_sec`` floor (clamped to the
    tier's ``min_poll_sec``) and consumes one slot per target site (priority
    watchlists get 2x weight when over budget).

    * When ``sum(desired_rpm) <= rpm_budget``, every watchlist runs at its exact
      requested interval with ``throttled=False``.
    * When ``sum(desired_rpm) > rpm_budget``, iterative water-filling lets slower
      watchlists keep their exact requested interval and donate unused RPM to
      faster watchlists; only over-budget watchlists scale up to fit the
      remaining budget.
    """
    budget = tier_speed_budget(user)
    tier = str((user or {}).get("tier") or "free").strip().lower()
    min_poll_sec = int(budget["min_poll_sec"])
    rpm_budget = max(0.01, float(budget["rpm_budget"]))
    active = [w for w in (watchlists or []) if w and w.get("enabled", True)]
    n = len(active)

    slots = [watchlist_site_slots(w) for w in active]
    weights = [
        site_slots * (2.0 if w.get("priority") else 1.0)
        for w, site_slots in zip(active, slots)
    ]
    active_site_slots = int(sum(weights))

    base = {
        **budget,
        "active_watchlists": n,
        "active_site_slots": active_site_slots,
        "effective_poll_sec": min_poll_sec,
        "priority_poll_sec": min_poll_sec,
        "used_rpm": 0.0,
        "throttled": False,
        "slowdown_message": "",
        "upgrade_hint": "",
        "per_watchlist_sec": {},
    }
    if n == 0:
        return base

    requested_secs: list[int] = []
    desired_rpms: list[float] = []
    for watchlist, site_slots in zip(active, slots):
        try:
            raw_req = int(watchlist.get("poll_interval_sec") or 60)
        except (TypeError, ValueError):
            raw_req = 60
        req_sec = max(min_poll_sec, raw_req)
        requested_secs.append(req_sec)
        desired_rpms.append((site_slots * 60.0) / req_sec)

    eps = 1e-9
    total_desired_rpm = sum(desired_rpms)
    allocated_rpms: list[float] = list(desired_rpms)
    satisfied_mask: list[bool] = [True] * n

    if total_desired_rpm > rpm_budget + eps:
        remaining: set[int] = set(range(n))
        remaining_budget = rpm_budget
        satisfied_mask = [False] * n
        while remaining:
            rem_weight = sum(weights[i] for i in remaining)
            if rem_weight <= 0:
                break
            donors = [
                i
                for i in remaining
                if desired_rpms[i] <= remaining_budget * (weights[i] / rem_weight) + eps
            ]
            if donors:
                for i in donors:
                    allocated_rpms[i] = desired_rpms[i]
                    satisfied_mask[i] = True
                    remaining_budget = max(0.0, remaining_budget - desired_rpms[i])
                    remaining.remove(i)
            else:
                for i in remaining:
                    allocated_rpms[i] = remaining_budget * (weights[i] / rem_weight)
                break

    per_watchlist_sec: dict[Any, int] = {}
    throttled = False
    for idx, (watchlist, site_slots, req_sec, alloc_rpm, is_satisfied) in enumerate(
        zip(active, slots, requested_secs, allocated_rpms, satisfied_mask)
    ):
        if is_satisfied:
            effective_sec = req_sec
        else:
            budget_sec = math.ceil((60.0 * site_slots) / max(alloc_rpm, 0.01))
            effective_sec = max(min_poll_sec, req_sec, budget_sec)
            if effective_sec > req_sec:
                throttled = True
        key = watchlist.get("id")
        per_watchlist_sec[key if key is not None else idx] = effective_sec

    effective_values = list(per_watchlist_sec.values())
    regular_secs = [
        sec for w, sec in zip(active, effective_values) if not w.get("priority")
    ]
    priority_secs = [
        sec for w, sec in zip(active, effective_values) if w.get("priority")
    ]
    representative = min(effective_values)
    regular_sec = min(regular_secs) if regular_secs else representative
    priority_sec = min(priority_secs) if priority_secs else representative
    avg_sec = sum(effective_values) / n

    used_rpm = round(sum((site_slots * 60.0) / sec for site_slots, sec in zip(slots, effective_values)), 2)
    slowdown_message = ""
    upgrade_hint = ""
    if throttled:
        slot_note = f" / {active_site_slots} site slots" if active_site_slots != n else ""
        slowdown_message = (
            f"Speed slowed to ~{round(avg_sec)}s per watchlist "
            f"({n} active{slot_note} on {rpm_budget:g} RPM {budget['label']} plan)"
        )
        if tier == "pro":
            upgrade_hint = "Slow down lower-priority watchlists, pause extras, or upgrade to Turbo (45 RPM) for faster polling."
        elif tier == "free":
            upgrade_hint = "Upgrade to Pro (12 RPM) for faster polling."

    return {
        **budget,
        "active_watchlists": n,
        "active_site_slots": active_site_slots,
        "effective_poll_sec": regular_sec,
        "priority_poll_sec": priority_sec,
        "used_rpm": used_rpm,
        "throttled": throttled,
        "slowdown_message": slowdown_message,
        "upgrade_hint": upgrade_hint,
        "per_watchlist_sec": per_watchlist_sec,
    }


def is_watchlist_due(
    watchlist: dict[str, Any],
    now_ts: float | None = None,
    effective_interval_sec: float | None = None,
) -> bool:
    """True when an enabled watchlist has not been polled within its interval.

    ``effective_interval_sec`` (when supplied) overrides the raw watchlist
    interval so tier RPM budgets can throttle polling without rewriting rows.
    """
    watchlist = watchlist or {}
    if not watchlist.get("enabled", True):
        return False
    if effective_interval_sec is not None:
        try:
            interval = max(10, int(effective_interval_sec))
        except (TypeError, ValueError):
            interval = max(10, int(watchlist.get("poll_interval_sec") or 60))
    else:
        try:
            interval = max(10, int(watchlist.get("poll_interval_sec") or 60))
        except (TypeError, ValueError):
            interval = 60
    try:
        last = float(watchlist.get("last_polled_at") or 0.0)
    except (TypeError, ValueError):
        last = 0.0
    now = time.time() if now_ts is None else float(now_ts)
    return (now - last) >= interval


class BackgroundRunner:
    """Daemon thread that calls ``tick_cb`` every ``tick_sec`` seconds.

    The callback receives no arguments (bind partials for context). Exceptions
    are counted, recorded and swallowed so one bad tick never kills the loop.
    """

    def __init__(
        self,
        tick_cb: Callable[[], Any],
        tick_sec: float = 15.0,
        name: str = "vinted-platform-runner",
        on_error: Callable[[BaseException], Any] | None = None,
    ) -> None:
        if not callable(tick_cb):
            raise TypeError("tick_cb must be callable")
        self.tick_cb = tick_cb
        self.tick_sec = max(MIN_TICK_SEC, float(tick_sec))
        self.name = name
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ticks = 0
        self._errors = 0
        self._last_tick_at: float | None = None
        self._last_error = ""
        self._started_at: float | None = None

    # ------------------------------------------------------------- loop ----
    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick_cb()
                with self._lock:
                    self._ticks += 1
                    self._last_error = ""
            except BaseException as exc:  # never let a tick kill the thread
                with self._lock:
                    self._errors += 1
                    self._last_error = f"{type(exc).__name__}: {exc}"
                if self.on_error is not None:
                    try:
                        self.on_error(exc)
                    except BaseException:
                        pass
            with self._lock:
                self._last_tick_at = time.time()
            if self._stop_event.wait(self.tick_sec):
                break

    # ---------------------------------------------------------- control ----
    def start(self) -> bool:
        """Start the loop. Returns False when it is already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._started_at = time.time()
            thread = threading.Thread(target=self._loop, name=self.name, daemon=True)
            self._thread = thread
        thread.start()
        return True

    def stop(self, timeout: float = 5.0) -> bool:
        """Signal the loop to stop and wait briefly. True when the thread is gone."""
        with self._lock:
            thread = self._thread
            self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, float(timeout)))
        alive = bool(thread is not None and thread.is_alive())
        with self._lock:
            if not alive:
                self._thread = None
        return not alive

    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self._thread is not None and self._thread.is_alive())

    def status(self) -> dict[str, Any]:
        with self._lock:
            thread = self._thread
            return {
                "name": self.name,
                "running": bool(thread is not None and thread.is_alive()),
                "tick_sec": self.tick_sec,
                "ticks": self._ticks,
                "errors": self._errors,
                "started_at": self._started_at,
                "last_tick_at": self._last_tick_at,
                "last_error": self._last_error,
            }


__all__ = [
    "BackgroundRunner",
    "DEFAULT_TIMEZONE",
    "compute_effective_poll_plan",
    "is_watchlist_due",
    "is_within_active_hours",
    "tier_speed_budget",
    "watchlist_site_slots",
]
