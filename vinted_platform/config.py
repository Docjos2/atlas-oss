# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Runtime configuration, regional Vinted/eBay mappings, and tier speed budgets."""
from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
PLATFORM_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = Path(os.environ.get("VINTED_DATA_DIR", str(PLATFORM_DIR / "data")))

MODE = os.environ.get("VINTED_MODE", "selfhost").strip().lower()  # "selfhost" | "hosted"
HOST = os.environ.get("VINTED_HOST", "0.0.0.0")
PORT = int(os.environ.get("VINTED_PORT", "8780"))
PUBLIC_BASE_URL = os.environ.get("VINTED_PUBLIC_URL", f"http://127.0.0.1:{PORT}").rstrip("/")
DB_PATH = Path(os.environ.get("VINTED_DB_PATH", str(DEFAULT_DATA_DIR / "vinted_platform.db")))
ADMIN_SECRET = os.environ.get("VINTED_ADMIN_SECRET", "")
CORS_ORIGINS = [x.strip() for x in os.environ.get("VINTED_CORS_ORIGINS", "").split(",") if x.strip()]

# Server-side pooled LLM credentials (OpenRouter / OpenAI-compatible)
IN_HOUSE_LLM_BASE_URL = os.environ.get("IN_HOUSE_LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
IN_HOUSE_LLM_API_KEY = os.environ.get("IN_HOUSE_LLM_API_KEY", "")
IN_HOUSE_LLM_MODEL = os.environ.get("IN_HOUSE_LLM_MODEL", "deepseek/deepseek-v4.1-flash-1017")
# Multimodal vision-capable model used when listing photos are present
IN_HOUSE_VISION_MODEL = os.environ.get("IN_HOUSE_VISION_MODEL", "google/gemini-2.5-flash-lite")

# Atlas AI (prepaid hosted AI). CLIENT side, ships everywhere: where local installs reach the gateway.
ATLAS_AI_BASE_URL = os.environ.get("ATLAS_AI_BASE_URL", "https://api.resellatlas.com/v1").rstrip("/")
ATLAS_AI_CLIENT_TIMEOUT_SEC = float(os.environ.get("ATLAS_AI_CLIENT_TIMEOUT_SEC", "4"))

# Where people using this server can get its source code (AGPL-3.0 section 13).
# Empty here; the open-source export (scripts/export_oss.py) fills in its public repo URL.
ATLAS_SOURCE_URL = os.environ.get("ATLAS_SOURCE_URL", "https://github.com/ethanashi/atlas-oss").strip()

# Hosted tier defaults & Elastic RPM Speed Budgets
FREE_MAX_WATCHLISTS = int(os.environ.get("FREE_MAX_WATCHLISTS", "2"))
FREE_MIN_POLL_SEC = int(os.environ.get("FREE_MIN_POLL_SEC", "180"))
FREE_RPM_BUDGET = float(os.environ.get("FREE_RPM_BUDGET", "1.0"))

PRO_MAX_WATCHLISTS = int(os.environ.get("PRO_MAX_WATCHLISTS", "50"))
PRO_MIN_POLL_SEC = int(os.environ.get("PRO_MIN_POLL_SEC", "15"))
PRO_RPM_BUDGET = float(os.environ.get("PRO_RPM_BUDGET", "12.0"))
DEFAULT_PRO_MONTHLY_CREDITS = int(os.environ.get("DEFAULT_PRO_MONTHLY_CREDITS", "500"))

TURBO_MAX_WATCHLISTS = int(os.environ.get("TURBO_MAX_WATCHLISTS", "100"))
TURBO_MIN_POLL_SEC = int(os.environ.get("TURBO_MIN_POLL_SEC", "15"))
TURBO_RPM_BUDGET = float(os.environ.get("TURBO_RPM_BUDGET", "45.0"))
DEFAULT_TURBO_MONTHLY_CREDITS = int(os.environ.get("DEFAULT_TURBO_MONTHLY_CREDITS", "1500"))

SELFHOST_MIN_POLL_SEC = int(os.environ.get("SELFHOST_MIN_POLL_SEC", "10"))
SELFHOST_RPM_BUDGET = float(os.environ.get("SELFHOST_RPM_BUDGET", "60.0"))

# Hard server-wide daily cap across ALL users on the host's in-house LLM key (0 = unlimited)
HOST_MAX_AI_CHECKS_PER_DAY = int(os.environ.get("HOST_MAX_AI_CHECKS_PER_DAY", "1000"))
# Shared catalog poll cache TTL (seconds) so multiple hosted users watching the same query share 1 upstream hit
CATALOG_CACHE_TTL_SEC = float(os.environ.get("VINTED_CATALOG_CACHE_TTL_SEC", "15"))

# Paid-only eBay SOLD comps (completed/sold buys ONLY — never active asking prices)
EBAY_COMP_PROVIDER = os.environ.get("EBAY_COMP_PROVIDER", "scrape_do").strip().lower()  # scrape_do | hasdata | impit_isp
SCRAPE_DO_API_KEY = os.environ.get("SCRAPE_DO_API_KEY", "")
HASDATA_API_KEY = os.environ.get("HASDATA_API_KEY", "")
EBAY_COMP_TTL_SEC = int(os.environ.get("EBAY_COMP_TTL_SEC", str(7 * 24 * 3600)))
EBAY_FEE_PCT = float(os.environ.get("EBAY_FEE_PCT", "0.1325"))
EBAY_MIN_SOLD_SAMPLES = int(os.environ.get("EBAY_MIN_SOLD_SAMPLES", "3"))

# Webshare Static ISP Proxy Pool
WEBSHARE_API_KEY = os.environ.get("WEBSHARE_API_KEY", "")
WEBSHARE_MODE = os.environ.get("WEBSHARE_MODE", "direct").strip().lower()  # direct | backbone
VINTED_PROXY_LIST = os.environ.get("VINTED_PROXY_LIST", "")  # comma-separated fallback proxy URLs
PROXY_TARGET_RPM_PER_IP = float(os.environ.get("PROXY_TARGET_RPM_PER_IP", "7.0"))
PROXY_REFRESH_SEC = int(os.environ.get("PROXY_REFRESH_SEC", "1800"))

# eBay inbound notification webhooks
EBAY_WEBHOOK_VERIFICATION_TOKEN = os.environ.get("EBAY_WEBHOOK_VERIFICATION_TOKEN", "")
EBAY_WEBHOOK_SECRET = os.environ.get("EBAY_WEBHOOK_SECRET", "")
EBAY_WEBHOOK_ENDPOINT_URL = os.environ.get("EBAY_WEBHOOK_ENDPOINT_URL", "")


# Mobile app version floors & media upload limits
APP_MIN_IOS_VERSION = os.environ.get("APP_MIN_IOS_VERSION", "1.0.0").strip()
APP_MIN_ANDROID_VERSION = os.environ.get("APP_MIN_ANDROID_VERSION", "1.0.0").strip()
MEDIA_MAX_UPLOAD_MB = int(os.environ.get("MEDIA_MAX_UPLOAD_MB", "8"))

# Ops watchdog, self-healing & AI support (Discord + Email)
OPS_DISCORD_WEBHOOK = os.environ.get("OPS_DISCORD_WEBHOOK", "")
OPS_AI_TRIAGE_ENABLED = os.environ.get("OPS_AI_TRIAGE_ENABLED", "1").strip().lower() in ("1", "true", "yes")
PROXY_EJECT_THRESHOLD = int(os.environ.get("PROXY_EJECT_THRESHOLD", "3"))
SUPPORT_DISCORD_TOKEN = os.environ.get("SUPPORT_DISCORD_TOKEN", "")
SUPPORT_DISCORD_CHANNEL_IDS = [x.strip() for x in os.environ.get("SUPPORT_DISCORD_CHANNEL_IDS", "").split(",") if x.strip()]
SUPPORT_EMAIL_WEBHOOK_SECRET = os.environ.get("SUPPORT_EMAIL_WEBHOOK_SECRET", "")
SUPPORT_IMAP_HOST = os.environ.get("SUPPORT_IMAP_HOST", "")
SUPPORT_IMAP_USER = os.environ.get("SUPPORT_IMAP_USER", "")
SUPPORT_IMAP_PASS = os.environ.get("SUPPORT_IMAP_PASS", "")
SUPPORT_SMTP_HOST = os.environ.get("SUPPORT_SMTP_HOST", "")
SUPPORT_SMTP_PORT = int(os.environ.get("SUPPORT_SMTP_PORT", "587"))
SUPPORT_SMTP_USER = os.environ.get("SUPPORT_SMTP_USER", "")
SUPPORT_SMTP_PASS = os.environ.get("SUPPORT_SMTP_PASS", "")
SUPPORT_FROM_EMAIL = os.environ.get("SUPPORT_FROM_EMAIL", "")

# Static deployment-wide CSRF token observed on Vinted web
VINTED_CSRF_TOKEN = "75f6c9fa-dc8e-4e52-a000-e09dd4084b3e"

VINTED_DOMAINS: dict[str, dict[str, str]] = {
    "www.vinted.com": {"currency": "USD", "symbol": "$", "locale": "en-US", "country": "US", "ebay_host": "www.ebay.com"},
    "www.vinted.co.uk": {"currency": "GBP", "symbol": "£", "locale": "en-GB", "country": "GB", "ebay_host": "www.ebay.co.uk"},
    "www.vinted.fr": {"currency": "EUR", "symbol": "€", "locale": "fr-FR", "country": "FR", "ebay_host": "www.ebay.fr"},
    "www.vinted.de": {"currency": "EUR", "symbol": "€", "locale": "de-DE", "country": "DE", "ebay_host": "www.ebay.de"},
    "www.vinted.es": {"currency": "EUR", "symbol": "€", "locale": "es-ES", "country": "ES", "ebay_host": "www.ebay.es"},
    "www.vinted.it": {"currency": "EUR", "symbol": "€", "locale": "it-IT", "country": "IT", "ebay_host": "www.ebay.it"},
    "www.vinted.nl": {"currency": "EUR", "symbol": "€", "locale": "nl-NL", "country": "NL", "ebay_host": "www.ebay.nl"},
    "www.vinted.pl": {"currency": "PLN", "symbol": "zł", "locale": "pl-PL", "country": "PL", "ebay_host": "www.ebay.pl"},
}


def normalize_domain(domain: str | None) -> str:
    """Normalize a Vinted domain input to a canonical host like 'www.vinted.com'."""
    raw = (domain or "www.vinted.com").strip().lower()
    raw = raw.replace("https://", "").replace("http://", "").split("/", 1)[0]
    if not raw:
        return "www.vinted.com"
    if not raw.startswith("www.") and raw.startswith("vinted."):
        raw = f"www.{raw}"
    if raw in VINTED_DOMAINS:
        return raw
    short_map = {
        "us": "www.vinted.com",
        "com": "www.vinted.com",
        "uk": "www.vinted.co.uk",
        "gb": "www.vinted.co.uk",
        "fr": "www.vinted.fr",
        "de": "www.vinted.de",
        "es": "www.vinted.es",
        "it": "www.vinted.it",
        "nl": "www.vinted.nl",
        "pl": "www.vinted.pl",
    }
    return short_map.get(raw, "www.vinted.com")


def domain_meta(domain: str | None) -> dict[str, str]:
    host = normalize_domain(domain)
    return {"host": host, **VINTED_DOMAINS[host]}


def domain_urls(domain: str | None) -> dict[str, str]:
    host = normalize_domain(domain)
    return {
        "host": host,
        "base": f"https://{host}",
        "api": f"https://api.{host}",
        "core": f"https://core.{host}",
    }


def ebay_host_for_domain(domain: str | None) -> str:
    return domain_meta(domain)["ebay_host"]
