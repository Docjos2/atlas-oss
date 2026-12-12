# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Vinted account & cookie management.

Cloud-compatible (hosted) and self-host friendly helpers for:

  * normalizing every cookie input shape we see in the wild
    (Cookie-Editor JSON array, plain dict, raw ``Cookie:`` header)
  * optionally harvesting local Chrome cookies on a self-host box
  * turning item URLs / ids into a canonical integer item id
  * deriving the regional Vinted domain from an item URL
  * checking an account's saved session against ``/api/v2/users/current``
    with single-use rotating-refresh-token recovery.

The HTTP layer here deliberately never sends ``Authorization: Bearer`` and
``Cookie`` together: saved accounts are cookie sessions, and mixing the two
gets the session invalidated.  A caller may inject ``http_client`` (any object
exposing ``.request(method, url, headers=..., content=...)``) for tests.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import Any
from urllib.parse import urlparse

from vinted_platform import config, db
from vinted_platform.config import VINTED_CSRF_TOKEN

__all__ = [
    "parse_cookies_input",
    "harvest_local_chrome_cookies",
    "extract_item_id",
    "extract_domain",
    "check_account_health",
]

_ITEM_URL_RE = re.compile(r"/items/(\d+)(?:[-?/#]|$)")


# --------------------------------------------------------------------- cookies
def _clean_jar(raw: dict) -> dict[str, str]:
    jar: dict[str, str] = {}
    for key, value in raw.items():
        name = str(key).strip()
        if not name:
            continue
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            continue
        jar[name] = str(value)
    return jar


def _from_cookie_editor_list(items: list) -> dict[str, str]:
    jar: dict[str, str] = {}
    for entry in items:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            jar[str(entry[0]).strip()] = str(entry[1])
        elif isinstance(entry, dict):
            name = entry.get("name", entry.get("Name", entry.get("key")))
            value = entry.get("value", entry.get("Value"))
            if name is None or value is None:
                continue
            jar[str(name).strip()] = str(value)
    return jar


def _parse_cookie_header(text: str) -> dict[str, str]:
    jar: dict[str, str] = {}
    for chunk in re.split(r"[;\n\r]+", text):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        name = name.strip()
        if name.lower() in {"cookie", "set-cookie"}:
            continue
        if name:
            jar[name] = value.strip().strip('"')
    return _clean_jar(jar)


def parse_cookies_input(raw: str | dict | list) -> dict[str, str]:
    """Normalize any supported cookie export into a ``{name: value}`` dict.

    Accepted inputs:
      1. plain JSON dict ``{"_vinted_fr_session": "...", ...}``
      2. Cookie-Editor JSON array ``[{"name": "...", "value": "..."}, ...]``
      3. raw HTTP ``Cookie:`` header ``"a=1; b=2"``

    Raises ``ValueError`` with an actionable message when the input is empty,
    malformed, or contains no usable cookies.
    """
    if raw is None:
        raise ValueError("No cookies supplied: paste the Cookie header, a cookie dict, or a Cookie-Editor JSON export.")

    if isinstance(raw, dict):
        # Some browser exports wrap the array in {"cookies": [...]}.
        for key in ("cookies", "Cookies", "cookie"):
            nested = raw.get(key)
            if isinstance(nested, (list, dict)) and len(raw) <= 3:
                return parse_cookies_input(nested)
        jar = _clean_jar(raw)
        if not jar:
            raise ValueError("Cookie dict is empty or has no string values. Expected {\"name\": \"value\", ...}.")
        return jar

    if isinstance(raw, (list, tuple)):
        jar = _clean_jar(_from_cookie_editor_list(list(raw)))
        if not jar:
            raise ValueError(
                "Cookie list is empty. Expected a Cookie-Editor export like "
                '[{"name": "session", "value": "..."}].'
            )
        return jar

    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")

    if not isinstance(raw, str):
        raise ValueError(f"Unsupported cookie input type: {type(raw).__name__}. Use a dict, list, or string.")

    text = raw.strip()
    if not text:
        raise ValueError("Cookie input is empty. Paste the Cookie header, a cookie dict, or a Cookie-Editor JSON export.")

    if text[:1] in "[{":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Cookie JSON is not valid ({exc.msg} at char {exc.pos}). "
                "Paste a raw Cookie header instead, e.g. \"session=abc; anon_id=xyz\"."
            ) from exc
        return parse_cookies_input(parsed)

    # Tolerate a full request header line: "Cookie: a=1; b=2"
    text = re.sub(r"^\s*(?:set-)?cookie\s*:\s*", "", text, flags=re.I)
    jar = _parse_cookie_header(text)
    if not jar:
        raise ValueError(
            "Could not find any cookies. Expected 'name=value; name2=value2', "
            'a JSON object, or a Cookie-Editor JSON array.'
        )
    return jar


def harvest_local_chrome_cookies(domain: str = "www.vinted.com") -> dict[str, str]:
    """Read the signed-in Vinted session straight out of local Chrome.

    Optional self-host convenience only.  Raises ``RuntimeError`` with a clear
    message when ``browser_cookie3`` is unavailable, when running headless or
    hosted (no local browser profile / keychain), or when Chrome has no Vinted
    cookies (i.e. the user is not signed in).
    """
    if (config.MODE or "").lower() == "hosted":
        raise RuntimeError(
            "Chrome cookie harvesting is unavailable in hosted/cloud mode. "
            "Upload cookies instead (Cookie header, JSON dict, or Cookie-Editor export)."
        )
    try:
        import browser_cookie3  # type: ignore
    except Exception as exc:  # pragma: no cover - import environment dependent
        raise RuntimeError(
            "browser_cookie3 is not installed. Install it on a self-host machine "
            "(`pip install browser_cookie3`), or upload cookies manually."
        ) from exc

    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        raise RuntimeError(
            "No desktop session detected (headless Linux). Chrome cookie harvesting "
            "needs a local browser profile; upload cookies manually instead."
        )

    host = config.normalize_domain(domain)
    cookie_domain = host.split("vinted.", 1)[-1]
    cookie_domain = f"vinted.{cookie_domain}" if cookie_domain else "vinted.com"
    try:
        cookies = browser_cookie3.chrome(domain_name=cookie_domain)
    except Exception as exc:
        raise RuntimeError(
            f"Could not read Chrome cookies for {cookie_domain}: {exc}. "
            "Make sure Chrome is installed, the user is signed in to Vinted, "
            "and this process can access the browser profile/keychain."
        ) from exc

    jar = {c.name: c.value for c in cookies if getattr(c, "name", None)}
    if not jar:
        raise RuntimeError(
            f"Chrome has no cookies for {cookie_domain}. Sign in to Vinted in Chrome "
            "first, then retry - or upload cookies manually."
        )
    return jar


# ------------------------------------------------------------------- item/domain
def extract_item_id(item_url_or_id: str | int) -> int:
    """Return the numeric Vinted item id from an id or item URL."""
    if isinstance(item_url_or_id, bool):
        raise ValueError(f"Invalid item id: {item_url_or_id!r}")
    if isinstance(item_url_or_id, int):
        if item_url_or_id <= 0:
            raise ValueError(f"Invalid item id: {item_url_or_id}")
        return item_url_or_id
    if item_url_or_id is None:
        raise ValueError("Item id/url is required.")
    text = str(item_url_or_id).strip()
    if not text:
        raise ValueError("Item id/url is empty.")
    if text.isdigit():
        item_id = int(text)
        if item_id <= 0:
            raise ValueError(f"Invalid item id: {text}")
        return item_id
    match = _ITEM_URL_RE.search(text)
    if not match:
        # Last resort: a bare numeric token somewhere in the string.
        match = re.search(r"(\d{4,})", text)
    if not match:
        raise ValueError(
            f"Could not extract an item id from {text!r}. Expected an integer, "
            "a numeric string, or a URL like https://www.vinted.com/items/1234567-name."
        )
    return int(match.group(1))


def extract_domain(item_url: str | None, fallback: str = "www.vinted.com") -> str:
    """Extract and normalize the Vinted domain from an item URL."""
    fallback_host = config.normalize_domain(fallback)
    if not item_url:
        return fallback_host
    text = str(item_url).strip()
    if not text:
        return fallback_host

    if "://" not in text:
        text = f"https://{text}"
    try:
        host = urlparse(text).netloc
    except Exception:
        return fallback_host
    host = (host or "").split("@")[-1].split(":", 1)[0].strip().lower()
    if "vinted." not in host:
        return fallback_host
    return config.normalize_domain(host)


# ---------------------------------------------------------------- http helpers
def _header_values(headers: Any, name: str) -> list[str]:
    """Return all header values for *name* across impit / dict / list shapes."""
    if headers is None:
        return []
    wanted = name.lower()
    values: list[str] = []

    get_list = getattr(headers, "get_list", None)
    if callable(get_list):
        try:
            got = get_list(name)
            if got:
                values.extend(got if isinstance(got, (list, tuple)) else [got])
        except Exception:
            pass

    if not values:
        try:
            got = headers.get(name)  # type: ignore[union-attr]
        except Exception:
            got = None
        if got is None:
            try:
                items = headers.items()  # type: ignore[union-attr]
            except Exception:
                items = None
            if items is not None:
                for key, val in items:
                    if str(key).lower() == wanted:
                        got = val
                        break
        if isinstance(got, (list, tuple)):
            values.extend(str(v) for v in got)
        elif got is not None:
            values.append(str(got))

    if not values and isinstance(headers, (list, tuple)):
        for item in headers:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[0]).lower() == wanted:
                values.append(str(item[1]))

    return [v for v in values if v]


def _parse_http_date(text: str) -> float | None:
    import email.utils

    try:
        return email.utils.parsedate_to_datetime(text.strip()).timestamp()
    except Exception:
        return None


def absorb_set_cookie(cookies: dict[str, str], response: Any) -> None:
    """Mutate *cookies* with every ``set-cookie`` header on *response*.

    Handles impit's ``headers.get_list``, plain dicts, and list-of-pairs mocks,
    including cookie deletion via ``Expires`` in the past or ``Max-Age=0``.
    """
    now = time.time()
    for raw in _header_values(getattr(response, "headers", None), "set-cookie"):
        first = raw.split(";", 1)[0]
        if "=" not in first:
            continue
        name, _, value = first.partition("=")
        name = name.strip()
        if not name:
            continue
        attrs = [a.strip().lower() for a in raw.split(";")[1:]]
        expired = False
        for attr in attrs:
            if attr.startswith("expires="):
                exp = _parse_http_date(attr[8:])
                if exp is not None and exp < now:
                    expired = True
            if attr.startswith("max-age="):
                try:
                    if int(attr[8:]) <= 0:
                        expired = True
                except ValueError:
                    pass
        if expired:
            cookies.pop(name, None)
        else:
            cookies[name] = value.strip()


def _resp_text(response: Any) -> str:
    text = getattr(response, "text", "")
    if isinstance(text, bytes):
        return text.decode("utf-8", "replace")
    return text or ""


def _resp_json(response: Any) -> Any:
    try:
        return response.json()
    except Exception:
        text = _resp_text(response)
        try:
            return json.loads(text) if text else None
        except Exception:
            return None


class _CookieClient:
    """Tiny cookie-jar HTTP client used for health checks."""

    def __init__(self, cookies: dict[str, str] | None, proxy_url: str = "", http_client: Any = None):
        self.cookies = dict(cookies or {})
        self.proxy_url = proxy_url or ""
        self._injected = http_client
        self._client = http_client
        self._is_impit = False
        if http_client is None:
            try:
                from impit import Client  # type: ignore
            except Exception as exc:  # pragma: no cover - env dependent
                raise RuntimeError(f"impit is required for Vinted HTTP: {exc}") from exc
            kwargs: dict[str, Any] = {"browser": "chrome131", "timeout": 30}
            if self.proxy_url:
                kwargs["proxy"] = self.proxy_url
            self._client = Client(**kwargs)
            self._is_impit = True

    def _cookie_header(self) -> str | None:
        if not self.cookies:
            return None
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    def request(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                json: Any = None, **kwargs: Any):
        h = {k: v for k, v in (headers or {}).items()}
        lowered = {k.lower() for k in h}
        # Safety rail: never mix a bearer token with the cookie jar.
        if "authorization" not in lowered:
            cookie_header = self._cookie_header()
            if cookie_header:
                h["cookie"] = cookie_header
        else:
            h = {k: v for k, v in h.items() if k.lower() != "cookie"}

        call_kwargs = dict(kwargs)
        if json is not None:
            call_kwargs["content"] = json_module_dumps(json)
            if "content-type" not in {k.lower() for k in h}:
                h["content-type"] = "application/json"
        if self._is_impit:
            call_kwargs.setdefault("follow_redirects", True)

        response = self._client.request(method, url, headers=h, **call_kwargs)
        absorb_set_cookie(self.cookies, response)
        return response


def json_module_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _api_headers(domain: str) -> dict[str, str]:
    urls = config.domain_urls(domain)
    meta = config.domain_meta(domain)
    return {
        "accept": "application/json",
        "locale": meta["locale"],
        "x-requested-with": "XMLHttpRequest",
        "x-csrf-token": VINTED_CSRF_TOKEN,
        "origin": urls["base"],
        "referer": f"{urls['base']}/",
    }


# --------------------------------------------------------------------- health
def check_account_health(
    user_id: str,
    account_id: str,
    *,
    db_path=None,
    http_client: Any = None,
) -> dict:
    """Validate a saved account session and persist the outcome.

    GETs ``/api/v2/users/current`` with the account cookies.  On 401 with a
    ``refresh_token_web`` cookie, performs exactly one single-use refresh,
    absorbs the rotated ``Set-Cookie`` values, persists them, and retries once.

    Updates ``status`` (``active`` / ``needs_reauth``), ``last_checked_at``
    and ``last_error``.  Returns ``{"ok", "status", "user", "refreshed",
    "error"}``.
    """
    account = db.get_account(user_id, account_id, include_cookies=True, db_path=db_path)
    if not account:
        return {
            "ok": False,
            "status": "missing",
            "user": None,
            "refreshed": False,
            "error": "account_not_found",
        }

    domain = config.normalize_domain(account.get("domain"))
    urls = config.domain_urls(domain)
    original_cookies = dict(account.get("cookies") or {})
    client = _CookieClient(
        original_cookies,
        proxy_url=account.get("proxy_url") or "",
        http_client=http_client,
    )
    headers = _api_headers(domain)

    refreshed = False
    try:
        response = client.request("GET", f"{urls['base']}/api/v2/users/current", headers=headers)
        if response.status_code == 401 and client.cookies.get("refresh_token_web"):
            refresh_headers = {
                "accept": "application/json",
                "origin": urls["base"],
                "referer": f"{urls['base']}/",
                "x-requested-with": "XMLHttpRequest",
            }
            refresh = client.request(
                "POST", f"{urls['base']}/web/api/auth/refresh", headers=refresh_headers
            )
            if refresh.status_code in (200, 201, 204):
                refreshed = True
                response = client.request(
                    "GET", f"{urls['base']}/api/v2/users/current", headers=headers
                )
    except Exception as exc:
        now = time.time()
        db.update_account(
            user_id,
            account_id,
            {
                "status": "needs_reauth",
                "last_checked_at": now,
                "last_error": f"request_failed: {exc}"[:500],
            },
            db_path=db_path,
        )
        return {
            "ok": False,
            "status": "needs_reauth",
            "user": None,
            "refreshed": refreshed,
            "error": f"request_failed: {exc}",
        }

    ok = response.status_code == 200
    user = None
    error = None
    if ok:
        body = _resp_json(response)
        user = body.get("user") if isinstance(body, dict) else None
    else:
        error = f"http_{response.status_code}: {_resp_text(response)[:300]}".strip()

    status = "active" if ok else "needs_reauth"
    patch: dict[str, Any] = {
        "status": status,
        "last_checked_at": time.time(),
        "last_error": "" if ok else (error or "unknown_error"),
    }
    if client.cookies != original_cookies:
        patch["cookies"] = client.cookies
    db.update_account(user_id, account_id, patch, db_path=db_path)

    return {
        "ok": ok,
        "status": status,
        "user": user,
        "refreshed": refreshed,
        "error": error,
    }
