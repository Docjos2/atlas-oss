# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Local Node/Puppeteer bootstrap + direct HTTP replay bridge for Facebook Marketplace and Mercari.

Modeled directly on:
- ``fbm-sniper-community/lib/fb-scraper.js`` + ``fb-session.js``
- ``fbm-sniper-community/lib/mercari-client.js``

This module keeps Facebook Marketplace and Mercari working cleanly in OSS/self-host
environments without requiring paid residential proxies:
1. Local headless Puppeteer session-bootstrap + direct HTTP replay runner via
   ``scripts/local_browser_fetch.mjs --headless new`` (or an injectable
   ``browser_runner`` callable in tests). Chromium is used only to capture
   live tokens/cookies, immediately closed, and cached on disk for reuse.
2. Pure-HTTP SSR HTML fallback (using ``impit`` / ``urllib`` / injectable
   ``http_client``) when Node/Puppeteer is unavailable, disabled, or returns empty.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

DEFAULT_BRIDGE_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "local_browser_fetch.mjs"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Common city centroids so location strings like "phoenix" or "london" can pass
# coordinates to the local Puppeteer runner / SSR search URL.
_CITY_COORDS: dict[str, tuple[float, float]] = {
    "phoenix": (33.4484, -112.0740),
    "los angeles": (34.0522, -118.2437),
    "la": (34.0522, -118.2437),
    "new york": (40.7128, -74.0060),
    "nyc": (40.7128, -74.0060),
    "chicago": (41.8781, -87.6298),
    "houston": (29.7604, -95.3698),
    "dallas": (32.7767, -96.7970),
    "miami": (25.7617, -80.1918),
    "seattle": (47.6062, -122.3321),
    "denver": (39.7392, -104.9903),
    "atlanta": (33.7490, -84.3880),
    "austin": (30.2672, -97.7431),
    "san francisco": (37.7749, -122.4194),
    "sf": (37.7749, -122.4194),
    "toronto": (43.6532, -79.3832),
    "vancouver": (49.2827, -123.1207),
    "montreal": (45.5017, -73.5673),
    "calgary": (51.0447, -114.0719),
    "ottawa": (45.4215, -75.6972),
    "london": (51.5072, -0.1276),
    "manchester": (53.4808, -2.2426),
    "berlin": (52.5200, 13.4050),
    "paris": (48.8566, 2.3522),
    "madrid": (40.4168, -3.7038),
    "barcelona": (41.3874, 2.1686),
    "amsterdam": (52.3676, 4.9041),
    "warsaw": (52.2297, 21.0122),
}


def _num(value: Any, default: float | None = None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return default if out != out else out


def _count(*values: Any) -> int | None:
    """The first value that is a real count, or None when the source sent none (not known is not 0)."""
    for value in values:
        n = _num(value)
        if n is not None and n >= 0:
            return int(n)
    return None


def _str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _stable_item_id(raw_id: Any, url: str = "") -> int | None:
    text = _str(raw_id)
    if text.isdigit():
        return int(text)
    match = re.search(r"(\d{4,})", text)
    if match:
        return int(match.group(1))
    for pattern in (
        r"/marketplace/item/(\d{5,})",
        r"/(?:us/)?item/([A-Za-z0-9_-]{4,})",
        r"[?&](?:item_id|listing_id)=(\d{5,})",
    ):
        m = re.search(pattern, str(url or ""))
        if m:
            found = m.group(1)
            if found.isdigit():
                return int(found)
            digest = hashlib.sha1(found.encode("utf-8", "replace")).hexdigest()[:12]
            return int(digest, 16) % (2 ** 53)
    seed = text or str(url or "")
    if seed:
        digest = hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:12]
        return int(digest, 16) % (2 ** 53)
    return None


def _parse_price_text(text: str) -> tuple[float | None, str]:
    raw = _html.unescape(str(text or "")).replace("\u00a0", " ").strip()
    if not raw:
        return None, ""
    currency = ""
    if "€" in raw or re.search(r"\bEUR\b", raw, re.I):
        currency = "EUR"
    elif "£" in raw or re.search(r"\bGBP\b", raw, re.I):
        currency = "GBP"
    elif "CA$" in raw or "C$" in raw or re.search(r"\bCAD\b", raw, re.I):
        currency = "CAD"
    elif "$" in raw or re.search(r"\bUSD\b", raw, re.I):
        currency = "USD"
    if re.search(r"\b(free|gratis)\b", raw, re.I):
        return 0.0, currency or "USD"
    cleaned = re.sub(r"[^\d,.\s]", " ", raw).strip()
    if re.match(r"^\d{1,3}(,\d{3})+$", cleaned):
        cleaned = cleaned.replace(",", "")
    elif "," in cleaned and "." in cleaned:
        cleaned = (
            cleaned.replace(".", "").replace(",", ".")
            if cleaned.rfind(",") > cleaned.rfind(".")
            else cleaned.replace(",", "")
        )
    elif "," in cleaned and re.match(r"^\d+,\d{1,2}$", cleaned):
        cleaned = cleaned.replace(",", ".")
    elif "." in cleaned and re.match(r"^\d{1,3}(\.\d{3})+$", cleaned):
        cleaned = cleaned.replace(".", "")
    m = re.search(r"\d+(?:\.\d{1,2})?", cleaned)
    val = _num(m.group(0)) if m else None
    if val is None or val < 0:
        return None, currency
    return round(val, 2), currency


def resolve_location_coords(
    location: str = "",
    lat: float | None = None,
    lng: float | None = None,
) -> tuple[float | None, float | None]:
    """Resolve optional lat/lng from explicit coords, 'lat,lng' string, or city name."""
    if lat is not None and lng is not None:
        lf, gf = _num(lat), _num(lng)
        if lf is not None and gf is not None:
            return lf, gf
    loc = _str(location)
    if not loc:
        return None, None
    coord_match = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$", loc)
    if coord_match:
        return float(coord_match.group(1)), float(coord_match.group(2))
    key = re.sub(r"\s+", " ", loc.split(",")[0].strip().lower())
    if key in _CITY_COORDS:
        return _CITY_COORDS[key]
    return None, None


def build_facebook_search_url(
    query: str,
    *,
    location: str = "",
    lat: float | None = None,
    lng: float | None = None,
    radius_km: int = 65,
    min_price: float | None = None,
    max_price: float | None = None,
    fb_location_id: str = "",
) -> str:
    """Build a public Facebook Marketplace search URL matching fb-session.js."""
    params: dict[str, Any] = {
        "query": str(query or "").strip(),
        "sortBy": "creation_time_descend",
    }
    rlat, rlng = resolve_location_coords(location, lat, lng)
    if rlat is not None and rlng is not None:
        params["latitude"] = str(rlat)
        params["longitude"] = str(rlng)
    if radius_km and radius_km > 0:
        params["radius"] = str(int(radius_km))
    if min_price is not None:
        params["minPrice"] = str(int(round(float(min_price))))
    if max_price is not None:
        params["maxPrice"] = str(int(round(float(max_price))))
    loc_id = _str(fb_location_id)
    if re.match(r"^\d{6,}$", loc_id):
        return f"https://www.facebook.com/marketplace/{loc_id}/search/?{urlencode(params)}"
    return f"https://www.facebook.com/marketplace/search/?{urlencode(params)}"


# ------------------------------------------------------------------ normalizers

def _parse_fb_price_obj(price_obj: Any) -> tuple[float | None, str]:
    if price_obj is None:
        return None, "USD"
    if isinstance(price_obj, (int, float)):
        val = _num(price_obj)
        return (round(val, 2) if val is not None else None), "USD"
    if isinstance(price_obj, str):
        val, cur = _parse_price_text(price_obj)
        return val, cur or "USD"
    if isinstance(price_obj, dict):
        offset_obj = price_obj.get("amount_with_offset_in_currency")
        currency = _str(
            price_obj.get("currency")
            or (offset_obj.get("currency") if isinstance(offset_obj, dict) else "")
            or "USD"
        ).upper()
        amount = price_obj.get("amount")
        if amount is None:
            amount = price_obj.get("formatted_amount")
        if amount is None and isinstance(price_obj.get("amount_with_offset_in_currency"), dict):
            offset_val = _num(price_obj["amount_with_offset_in_currency"].get("amount"))
            if offset_val is not None:
                return round(offset_val / 100.0, 2), currency or "USD"
        if isinstance(amount, (int, float)):
            return round(float(amount), 2), currency or "USD"
        val, detected_cur = _parse_price_text(str(amount or ""))
        return val, currency or detected_cur or "USD"
    return None, "USD"


def normalize_facebook_listing(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a raw FB GraphQL, DOM, or bridge listing into sites.py schema."""
    if not isinstance(raw, dict):
        return None
    if isinstance(raw.get("listing"), dict):
        raw = raw["listing"]
    typename = _str(raw.get("__typename"))
    story_type = _str(raw.get("story_type"))
    if "noresults" in typename.lower() or "no_results" in story_type.lower():
        return None

    raw_id = (
        raw.get("item_id")
        or raw.get("id")
        or raw.get("listing_id")
        or (raw.get("target") or {}).get("id")
    )
    url = _str(raw.get("url"))
    if not url and raw_id:
        url = f"https://www.facebook.com/marketplace/item/{raw_id}/"
    item_id = _stable_item_id(raw_id, url)
    if item_id is None:
        return None

    title = _str(
        raw.get("marketplace_listing_title")
        or raw.get("listing_title")
        or raw.get("title")
        or raw.get("name")
    )
    if not title:
        return None

    price_source = raw.get("listing_price") if raw.get("listing_price") is not None else raw.get("price")
    price, currency = _parse_fb_price_obj(price_source)
    if raw.get("currency"):
        currency = _str(raw.get("currency")).upper() or currency

    photo_url = _str(raw.get("photo_url") or raw.get("photoUrl"))
    if not photo_url:
        primary = raw.get("primary_listing_photo") or raw.get("cover_photo") or {}
        if isinstance(primary, dict):
            img = primary.get("image") if isinstance(primary.get("image"), dict) else primary
            photo_url = _str(img.get("uri") or img.get("url"))
    if not photo_url:
        photos = raw.get("listing_photos") or raw.get("photos") or []
        if isinstance(photos, list) and photos:
            first = photos[0]
            if isinstance(first, str):
                photo_url = first
            elif isinstance(first, dict):
                img = first.get("image") if isinstance(first.get("image"), dict) else first
                photo_url = _str(img.get("uri") or img.get("url"))

    seller_raw = (
        raw.get("marketplace_listing_seller")
        or raw.get("seller")
        or raw.get("author")
        or {}
    )
    if not isinstance(seller_raw, dict):
        seller_raw = {}
    seller_id = seller_raw.get("id") or seller_raw.get("marketplace_seller_id") or raw.get("seller_id")
    seller_name = _str(
        seller_raw.get("name")
        or seller_raw.get("display_name")
        or raw.get("seller_name")
    )
    seller_rating = _num(seller_raw.get("rating"))
    if seller_rating is not None:
        if 0.0 <= seller_rating <= 1.0:
            seller_rating *= 5.0
        seller_rating = round(max(0.0, min(5.0, seller_rating)), 2)
    # None when the listing says nothing about reviews: "no data" must not read as "no reviews".
    seller_reviews = _count(seller_raw.get("ratings_count"), seller_raw.get("review_count"))

    condition = _str(raw.get("condition"))
    if not condition and isinstance(raw.get("listing_condition"), dict):
        condition = _str(raw["listing_condition"].get("display_name"))
    if not condition:
        for sub in raw.get("custom_sub_titles_with_rendering_flags") or []:
            if not isinstance(sub, dict):
                continue
            txt = _str(sub.get("subtitle") or sub.get("text"))
            if re.search(r"\b(new|used|like new|good|fair|excellent|nuevo|usado|bueno)\b", txt, re.I):
                condition = txt
                break

    desc_obj = raw.get("redacted_description") or raw.get("description")
    if isinstance(desc_obj, dict):
        description = _str(desc_obj.get("text"))
    else:
        description = _str(desc_obj)

    return {
        "item_id": int(item_id),
        "site": "facebook",
        "domain": "www.facebook.com",
        "url": url or f"https://www.facebook.com/marketplace/item/{item_id}/",
        "title": title,
        "description": description,
        "price": price,
        "currency": currency or "USD",
        "seller_id": None if seller_id in (None, "") else str(seller_id),
        "seller_name": seller_name,
        "seller_rating": seller_rating,
        "seller_reviews": seller_reviews,
        "photo_url": photo_url,
        "brand": _str(raw.get("brand")),
        "size": _str(raw.get("size")),
        "condition": condition,
    }


def _deep_find_fb_edges(node: Any, depth: int = 0) -> list[dict[str, Any]]:
    """Mirror fb-scraper.js deepFindFeedUnits: find the richest edges list."""
    if depth > 8 or not isinstance(node, (dict, list)):
        return []
    best: list[dict[str, Any]] = []
    if isinstance(node, dict):
        edges = node.get("edges")
        if isinstance(edges, list) and edges:
            sample = edges[0].get("node") if isinstance(edges[0], dict) else None
            if isinstance(sample, dict) and (
                "listing" in sample
                or "marketplace_listing_title" in sample
                or "listing_price" in sample
            ):
                best = edges
        for val in node.values():
            if isinstance(val, (dict, list)):
                found = _deep_find_fb_edges(val, depth + 1)
                if len(found) > len(best):
                    best = found
    elif isinstance(node, list):
        for entry in node:
            if isinstance(entry, (dict, list)):
                found = _deep_find_fb_edges(entry, depth + 1)
                if len(found) > len(best):
                    best = found
    return best


def extract_facebook_listings_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Extract normalized listings from a GraphQL payload or bridge JSON output."""
    if isinstance(payload, list):
        raw_list = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("listings"), list):
            raw_list = payload["listings"]
        else:
            edges: list[dict[str, Any]] = []
            data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            for path in (
                ("marketplace_search", "feed_units", "edges"),
                ("viewer", "marketplace_search_feed_units", "edges"),
                ("node", "marketplace_search", "feed_units", "edges"),
                ("marketplace_search_results", "edges"),
            ):
                cur: Any = data
                for part in path:
                    cur = cur.get(part) if isinstance(cur, dict) else None
                if isinstance(cur, list) and cur:
                    edges = cur
                    break
            if not edges:
                edges = _deep_find_fb_edges(payload)
            raw_list = [
                (e.get("node") or {})
                for e in edges
                if isinstance(e, dict) and isinstance(e.get("node"), dict)
            ]
    else:
        return []

    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for entry in raw_list:
        item = normalize_facebook_listing(entry)
        if item and item["item_id"] not in seen:
            seen.add(item["item_id"])
            out.append(item)
    return out


def parse_facebook_ssr_html(html_text: str) -> list[dict[str, Any]]:
    """Parse Facebook Marketplace SSR HTML (embedded Relay JSON, JSON-LD, or anchors)."""
    if not html_text:
        return []
    out: list[dict[str, Any]] = []
    seen: set[int] = set()

    def _add(item: dict[str, Any] | None) -> None:
        if item and item["item_id"] not in seen:
            seen.add(item["item_id"])
            out.append(item)

    # 1. Embedded <script type="application/json"> Relay/ScheduledServerJS payloads
    for script_attrs, body in re.findall(r"<script\b([^>]*)>(.*?)</script>", html_text, re.I | re.S):
        if "marketplace_listing_title" not in body and "feed_units" not in body and "ld+json" not in script_attrs.lower():
            continue
        cleaned = body.strip()
        if not cleaned:
            continue
        try:
            parsed = json.loads(cleaned)
        except (ValueError, TypeError):
            continue
        if "ld+json" in script_attrs.lower():
            stack: list[Any] = [parsed]
            while stack:
                node = stack.pop()
                if isinstance(node, list):
                    stack.extend(node)
                elif isinstance(node, dict):
                    for k in ("@graph", "itemListElement", "item", "mainEntity"):
                        if isinstance(node.get(k), (list, dict)):
                            stack.append(node[k])
                    url = _str(node.get("url"))
                    name = _str(node.get("name") or node.get("title"))
                    if name and "/marketplace/item/" in url:
                        offers = node.get("offers") if isinstance(node.get("offers"), dict) else {}
                        _add(normalize_facebook_listing({
                            "url": url,
                            "title": name,
                            "price": offers.get("price") if offers else node.get("price"),
                            "currency": offers.get("priceCurrency") or "USD",
                            "photo_url": _str(node.get("image")),
                            "description": _str(node.get("description")),
                        }))
        else:
            for item in extract_facebook_listings_from_payload(parsed):
                _add(item)

    # 2. Anchor / card fallback for guest SSR pages
    if not out:
        for match in re.finditer(
            r'<a\b[^>]*href=["\']([^"\']*/marketplace/item/(\d{5,})[^"\']*)["\'][^>]*>(.*?)</a>',
            html_text,
            re.I | re.S,
        ):
            href = _html.unescape(match.group(1))
            listing_id = match.group(2)
            inner = match.group(3)
            img_match = re.search(r'<img\b[^>]*src=["\']([^"\']+)["\']', inner, re.I)
            photo_url = _html.unescape(img_match.group(1)) if img_match else ""
            plain = re.sub(r"<[^>]+>", "\n", inner)
            lines = [re.sub(r"\s+", " ", _html.unescape(line)).strip() for line in plain.splitlines()]
            lines = [line for line in lines if line]
            price_val: float | None = None
            currency = "USD"
            title = ""
            for line in lines:
                if price_val is None and re.search(r"([$€£]\s*\d|\bfree\b)", line, re.I):
                    price_val, detected = _parse_price_text(line)
                    if detected:
                        currency = detected
                elif not title:
                    title = line
            if not title and lines:
                title = lines[-1]
            full_url = href if href.startswith("http") else f"https://www.facebook.com{href}"
            _add(normalize_facebook_listing({
                "id": listing_id,
                "url": full_url,
                "title": title,
                "price": price_val,
                "currency": currency,
                "photo_url": photo_url,
            }))

    return out


# ------------------------------------------------------------------ Mercari normalizer

def normalize_mercari_listing(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize a raw Mercari searchFacetQuery (full or aliased) or bridge listing."""
    if not isinstance(raw, dict):
        return None
    raw_id = _str(raw.get("id") or raw.get("i") or raw.get("item_id"))
    title = _str(raw.get("name") or raw.get("n") or raw.get("title"))
    if not raw_id or not title:
        return None

    url = _str(raw.get("url")) or f"https://www.mercari.com/us/item/{raw_id}/"
    item_id = _stable_item_id(raw_id, url)
    if item_id is None:
        return None

    # Mercari searchFacetQuery returns integer cents (e.g. 12500 -> $125.00),
    # whereas local_browser_fetch.mjs already converts cents -> dollars.
    raw_price = raw.get("price") if raw.get("price") is not None else raw.get("p")
    price: float | None = None
    if isinstance(raw_price, (int, float)):
        if raw.get("_price_is_dollars") or (raw.get("currency") == "USD" and isinstance(raw_price, float)):
            price = round(float(raw_price), 2)
        elif raw.get("photoUrl") is not None or raw.get("photoUrls") is not None:
            # Already normalized by local_browser_fetch.mjs (dollars)
            price = round(float(raw_price), 2)
        else:
            # Raw Mercari API sends price in cents (e.g. 6500 -> 65.00)
            price = round(float(raw_price) / 100.0, 2)
    elif isinstance(raw_price, str):
        parsed_num = _num(raw_price)
        if parsed_num is not None:
            if "." in raw_price or raw.get("photoUrl") is not None:
                price = round(parsed_num, 2)
            else:
                price = round(parsed_num / 100.0, 2)
        else:
            price, _ = _parse_price_text(raw_price)

    photo_url = _str(raw.get("photo_url") or raw.get("photoUrl"))
    if not photo_url:
        photos = raw.get("photos") or raw.get("m") or raw.get("photoUrls") or []
        if isinstance(photos, list) and photos:
            first = photos[0]
            if isinstance(first, str):
                photo_url = first
            elif isinstance(first, dict):
                photo_url = _str(
                    first.get("imageUrl")
                    or first.get("fullSizeUrl")
                    or first.get("thumbnail")
                    or first.get("t")
                    or first.get("url")
                )
    if not photo_url and re.fullmatch(r"m\d+", raw_id):
        # Verified 20/20 on live Mercari CDN: thumbnail URL is deterministically derived from item id.
        photo_url = f"https://u-mercari-images.mercdn.net/photos/{raw_id}_1.jpg?width=200&height=200"

    seller = raw.get("seller") if isinstance(raw.get("seller"), dict) else {}
    seller_id = seller.get("sellerId") or seller.get("id")
    seller_name = _str(seller.get("name") or seller.get("sellerName"))
    score = _num(
        seller.get("rating")
        if seller.get("rating") is not None
        else (seller.get("score") or seller.get("starRatingScore") or seller.get("sellerScore"))
    )
    if score is not None:
        if 0.0 < score <= 1.0:
            score = round(score * 5.0, 2)
        else:
            score = round(max(0.0, min(5.0, score)), 2)
    reviews = _count(seller.get("ratings_count"), seller.get("numRatings"), seller.get("numReviews"), seller.get("ratingsCount"))

    brand_raw = raw.get("brand") if raw.get("brand") is not None else raw.get("b")
    brand = _str((brand_raw.get("name") or brand_raw.get("n")) if isinstance(brand_raw, dict) else brand_raw)
    cond_raw = raw.get("itemCondition") or raw.get("condition") or raw.get("c")
    condition = _str((cond_raw.get("name") or cond_raw.get("n")) if isinstance(cond_raw, dict) else cond_raw)
    size_raw = raw.get("itemSize") or raw.get("size") or raw.get("s")
    size_val = _str((size_raw.get("name") or size_raw.get("n")) if isinstance(size_raw, dict) else size_raw)

    return {
        "item_id": int(item_id),
        "site": "mercari",
        "domain": "www.mercari.com",
        "url": url,
        "title": title,
        "description": _str(raw.get("description") or raw.get("d")),
        "price": price,
        "currency": _str(raw.get("currency")).upper() or "USD",
        "seller_id": None if seller_id in (None, "") else str(seller_id),
        "seller_name": seller_name,
        "seller_rating": score,
        "seller_reviews": reviews,
        "photo_url": photo_url,
        "brand": brand,
        "size": size_val,
        "condition": condition,
    }


def extract_mercari_listings_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Extract normalized Mercari listings from searchFacetQuery JSON or bridge output."""
    if isinstance(payload, list):
        source = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("listings"), list):
            source = payload["listings"]
        else:
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            search = data.get("search") if isinstance(data.get("search"), dict) else {}
            source = search.get("itemsList") or payload.get("itemsList") or []
    else:
        return []

    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in source if isinstance(source, list) else []:
        item = normalize_mercari_listing(row)
        if item and item["item_id"] not in seen:
            seen.add(item["item_id"])
            out.append(item)
    return out


# ------------------------------------------------------------------ runner

def _invoke_custom_runner(
    browser_runner: Callable[..., Any],
    request_payload: dict[str, Any],
    cmd: list[str],
) -> Any:
    try:
        return browser_runner(**request_payload)
    except TypeError:
        pass
    try:
        return browser_runner(request_payload)
    except TypeError:
        pass
    return browser_runner(cmd)


def run_local_browser_fetch(
    site: str,
    query: str,
    *,
    location: str = "",
    lat: float | None = None,
    lng: float | None = None,
    radius_km: int = 65,
    min_price: float | None = None,
    max_price: float | None = None,
    limit: int = 24,
    proxy_url: str = "",
    fb_location_id: str = "",
    timeout_sec: float = 55.0,
    node_bin: str = "node",
    script_path: Path | str | None = None,
    browser_runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Execute the local Puppeteer bridge (or injected runner) for facebook/mercari.

    Returns ``{"ok": bool, "site": str, "mode": str, "listings": list[dict], "error": str}``.
    """
    site_key = _str(site).lower()
    if site_key not in ("facebook", "mercari"):
        return {"ok": False, "site": site_key, "mode": "puppeteer", "listings": [], "error": "unsupported_site"}

    script = Path(script_path) if script_path else DEFAULT_BRIDGE_SCRIPT
    rlat, rlng = resolve_location_coords(location, lat, lng)
    cmd = [
        node_bin,
        str(script),
        "--site",
        site_key,
        "--query",
        str(query or ""),
        "--headless",
        "new",
        "--limit",
        str(max(1, min(96, int(limit or 24)))),
    ]
    if location:
        cmd.extend(["--location", str(location)])
    if rlat is not None and rlng is not None:
        cmd.extend(["--lat", str(rlat), "--lng", str(rlng)])
    if radius_km and radius_km > 0:
        cmd.extend(["--radius-km", str(int(radius_km))])
    if min_price is not None:
        cmd.extend(["--min-price", str(min_price)])
    if max_price is not None:
        cmd.extend(["--max-price", str(max_price)])
    if proxy_url:
        cmd.extend(["--proxy", str(proxy_url)])
    if fb_location_id:
        cmd.extend(["--fb-location-id", str(fb_location_id)])

    request_payload = {
        "site": site_key,
        "query": str(query or ""),
        "location": str(location or ""),
        "lat": rlat,
        "lng": rlng,
        "radius_km": int(radius_km or 65),
        "min_price": min_price,
        "max_price": max_price,
        "limit": max(1, min(96, int(limit or 24))),
        "proxy_url": str(proxy_url or ""),
        "fb_location_id": str(fb_location_id or ""),
    }

    raw_output: Any
    if browser_runner is not None:
        try:
            raw_output = _invoke_custom_runner(browser_runner, request_payload, cmd)
        except Exception as exc:
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer_runner",
                "listings": [],
                "error": f"{type(exc).__name__}: {exc}",
            }
    else:
        if os.environ.get("ATLAS_DISABLE_BROWSER_BRIDGE", "").strip().lower() in ("1", "true", "yes"):
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer_disabled",
                "listings": [],
                "error": "browser_bridge_disabled",
            }
        if not shutil.which(node_bin):
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer_unavailable",
                "listings": [],
                "error": "node_not_found",
            }
        if not script.exists():
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer_unavailable",
                "listings": [],
                "error": f"bridge_script_missing:{script}",
            }
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=max(5.0, float(timeout_sec)),
                check=False,
            )
        except Exception as exc:
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer_subprocess",
                "listings": [],
                "error": f"{type(exc).__name__}: {exc}",
            }
        stdout = (proc.stdout or "").strip()
        if not stdout:
            err_msg = (proc.stderr or "").strip()[:300] or f"exit_code_{proc.returncode}"
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer_subprocess",
                "listings": [],
                "error": err_msg,
            }
        try:
            raw_output = json.loads(stdout.splitlines()[-1])
        except (ValueError, TypeError) as exc:
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer_subprocess",
                "listings": [],
                "error": f"invalid_json:{exc}",
            }

    if isinstance(raw_output, str):
        try:
            raw_output = json.loads(raw_output)
        except (ValueError, TypeError) as exc:
            return {
                "ok": False,
                "site": site_key,
                "mode": "puppeteer",
                "listings": [],
                "error": f"invalid_json:{exc}",
            }

    extractor = (
        extract_facebook_listings_from_payload
        if site_key == "facebook"
        else extract_mercari_listings_from_payload
    )

    if isinstance(raw_output, list):
        return {
            "ok": True,
            "site": site_key,
            "mode": "puppeteer_bootstrap_http",
            "listings": extractor(raw_output)[: request_payload["limit"]],
            "error": "",
        }
    if isinstance(raw_output, dict):
        ok_flag = raw_output.get("ok")
        error_msg = _str(raw_output.get("error"))
        mode_name = _str(raw_output.get("mode")) or "puppeteer_bootstrap_http"
        items = extractor(raw_output)
        if ok_flag is False and not items:
            return {
                "ok": False,
                "site": site_key,
                "mode": mode_name,
                "listings": [],
                "error": error_msg or "bridge_failed",
            }
        return {
            "ok": True,
            "site": site_key,
            "mode": mode_name,
            "listings": items[: request_payload["limit"]],
            "error": error_msg,
        }

    return {
        "ok": False,
        "site": site_key,
        "mode": "puppeteer",
        "listings": [],
        "error": "unexpected_bridge_output",
    }


def _filter_by_price(
    items: list[dict[str, Any]],
    min_price: float | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    if min_price is None and max_price is None:
        return items
    out: list[dict[str, Any]] = []
    for item in items:
        price = item.get("price")
        if price is not None:
            pf = _num(price)
            if pf is not None:
                if min_price is not None and pf < float(min_price):
                    continue
                if max_price is not None and pf > float(max_price):
                    continue
        out.append(item)
    return out


def fetch_facebook_marketplace(
    query: str,
    *,
    location: str = "",
    lat: float | None = None,
    lng: float | None = None,
    radius_km: int = 65,
    max_price: float | None = None,
    min_price: float | None = None,
    per_page: int = 24,
    proxy_url: str = "",
    fb_location_id: str = "",
    http_client: Any = None,
    browser_runner: Callable[..., Any] | None = None,
    use_browser: bool | None = None,
    http_request_fn: Callable[..., Any] | None = None,
    state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Fetch Facebook Marketplace listings via local Puppeteer bridge or SSR HTML fallback.

    Resolution order:
    1. If ``browser_runner`` is provided, or if ``use_browser`` is True (or None when
       no ``http_client`` is explicitly injected), attempt local Puppeteer via
       ``scripts/local_browser_fetch.mjs --site facebook``.
    2. If the browser bridge is skipped, unavailable, or returns an error/empty list,
       fall back to pure-HTTP SSR HTML fetch via ``http_request_fn`` (impit/urllib or
       injected ``http_client``).
    """
    limit = max(1, min(96, int(per_page or 24)))
    should_try_browser = (
        browser_runner is not None
        or use_browser is True
        or (use_browser is None and http_client is None)
    )

    bridge_error = ""
    # Primary path: one stateless GraphQL POST (~10 KB). Skipped when a browser runner is
    # injected/forced; any failure falls through to the browser bridge and SSR HTML below.
    if browser_runner is None and use_browser is not True:
        try:
            gql_items = fetch_facebook_gql(
                query,
                location=location,
                lat=lat,
                lng=lng,
                radius_km=radius_km,
                min_price=min_price,
                max_price=max_price,
                proxy_url=proxy_url,
                http_client=http_client,
            )
        except _FacebookGqlError as exc:
            bridge_error = str(exc)
            refused = bool(_FB_REFUSAL_RE.search(bridge_error))
            if proxy_url and http_client is None and (refused or _FB_TRANSPORT_RE.search(bridge_error)):
                # Facebook refused this IP, or the proxy dropped the request. The browser bridge and
                # the full search page would go out through the same IP and fail too, at 40-80x the
                # bytes; report it so the caller swaps the proxy instead.
                if state is not None:
                    state["ok"] = False
                    state["status_code"] = 429 if refused else 0
                    state["error"] = bridge_error if refused else f"proxy_transport {bridge_error}"
                    state["mode"] = "graphql_stateless"
                return []
        except Exception as exc:
            bridge_error = f"facebook_gql_{type(exc).__name__}"
        else:
            if state is not None:
                state["status_code"] = 200
                state["ok"] = True
                state["error"] = ""
                state["mode"] = "graphql_stateless"
            return _filter_by_price(gql_items, min_price=min_price, max_price=max_price)[:limit]

    if should_try_browser:
        res = run_local_browser_fetch(
            "facebook",
            query,
            location=location,
            lat=lat,
            lng=lng,
            radius_km=radius_km,
            min_price=min_price,
            max_price=max_price,
            limit=limit,
            proxy_url=proxy_url,
            fb_location_id=fb_location_id,
            browser_runner=browser_runner,
        )
        if res.get("ok") and res.get("listings"):
            if state is not None:
                state["status_code"] = 200
                state["ok"] = True
                state["error"] = ""
                state["mode"] = _str(res.get("mode")) or "puppeteer_bootstrap_http"
            return _filter_by_price(res["listings"], min_price=min_price, max_price=max_price)[:limit]
        if res.get("ok") and browser_runner is not None and http_client is None:
            if state is not None:
                state["status_code"] = 200
                state["ok"] = True
                state["error"] = ""
                state["mode"] = _str(res.get("mode")) or "puppeteer_bootstrap_http"
            return []
        bridge_error = _str(res.get("error"))
        if browser_runner is not None and http_client is None:
            if state is not None:
                state["ok"] = False
                state["error"] = bridge_error or "facebook_bridge_failed"
                state["status_code"] = 502
            return []

    # Pure-HTTP SSR HTML fallback
    url = build_facebook_search_url(
        query,
        location=location,
        lat=lat,
        lng=lng,
        radius_km=radius_km,
        min_price=min_price,
        max_price=max_price,
        fb_location_id=fb_location_id,
    )
    headers = {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
        "user-agent": DEFAULT_USER_AGENT,
        "cache-control": "no-cache",
    }

    from vinted_platform import sites as _sites

    req_fn = http_request_fn or _sites._http_request
    try:
        response = req_fn(
            "GET",
            url,
            headers=headers,
            proxy_url=proxy_url,
            http_client=http_client,
            state=state,
        )
    except Exception as exc:
        if state is not None and not state.get("error"):
            state["ok"] = False
            state["error"] = bridge_error or f"{type(exc).__name__}: {exc}"
        return []

    code = _sites._status_code(response)
    if code >= 400:
        return []
    html_text = _sites._response_text(response)
    items = parse_facebook_ssr_html(html_text)
    if not items and state is not None and state.get("ok", True) and "NoResults" not in html_text:
        # A 200 page without any parseable listing (login wall, redirect, layout change) is not a healthy poll.
        state["ok"] = False
        state["error"] = (bridge_error + "; " if bridge_error else "") + "facebook_no_parseable_listings"
    return _filter_by_price(items, min_price=min_price, max_price=max_price)[:limit]


__all__ = [
    "DEFAULT_BRIDGE_SCRIPT",
    "build_facebook_search_url",
    "extract_facebook_listings_from_payload",
    "extract_mercari_listings_from_payload",
    "fetch_facebook_marketplace",
    "normalize_facebook_listing",
    "normalize_mercari_listing",
    "parse_facebook_ssr_html",
    "resolve_location_coords",
    "run_local_browser_fetch",
]


# ------------------------------------------------- Facebook stateless GraphQL path
# One POST to /api/graphql/ with the Marketplace search doc_id replaces the ~170 KB
# gzip search page. The doc_id and the full variables template are learned from the plain
# search page (``expectedPreloaders``) once per process and shared by every user.
import threading as _fb_threading
import time as _fb_time
from urllib.parse import urlencode as _fb_urlencode

FACEBOOK_BROWSER_PROFILE = os.environ.get("FACEBOOK_BROWSER_PROFILE", "chrome157").strip() or "chrome157"
FACEBOOK_GQL_URL = "https://www.facebook.com/api/graphql/"
FACEBOOK_GQL_NAME = "CometMarketplaceSearchContentContainerQuery"
FACEBOOK_BOOTSTRAP_URL = "https://www.facebook.com/marketplace/phoenix/search/?query=iphone"
FACEBOOK_GQL_TTL_SEC = int(os.environ.get("FACEBOOK_GQL_TTL_SEC", "") or 12 * 3600)
FACEBOOK_GQL_FAIL_TTL_SEC = 300      # after a failed bootstrap, do not refetch the page for 5 min
FACEBOOK_GQL_MIN_REFRESH_SEC = 60    # forced refreshes (stale id) are rate limited
_FB_GQL_LOCK = _fb_threading.Lock()
_FB_GQL_CACHE: dict[str, Any] = {"id": "", "vars": None, "expires": 0.0, "attempt": 0.0, "fail_until": 0.0,
                                 "fail_error": ""}
# Facebook serves the search page (and answers searches) only to IPs it trusts, so a failed
# bootstrap says "this proxy is refused", not "Facebook is down". It is remembered per proxy:
# the next residential session may bootstrap straight away. proxy_url -> (retry-after epoch, error)
_FB_BOOT_FAILS: dict[str, tuple[float, str]] = {}
_FB_REFUSAL_RE = re.compile(r"rate limit|bootstrap_no_template|(?:bootstrap|gql)_http_(?:403|429)", re.I)
# "facebook_bootstrap_ConnectError", "facebook_gql_TimeoutException: ...": the request never completed.
_FB_TRANSPORT_RE = re.compile(r"facebook_(?:bootstrap|gql)_[A-Z]\w+")
_FB_NO_RESULTS_RE = re.compile(r"NoResults", re.I)


class _FacebookGqlError(Exception):
    def __init__(self, message: str, code: int = 0, stale: bool = False) -> None:
        super().__init__(message)
        self.code = int(code or 0)
        self.stale = bool(stale)


def reset_facebook_gql_cache() -> None:
    with _FB_GQL_LOCK:
        _FB_GQL_CACHE.update({"id": "", "vars": None, "expires": 0.0, "attempt": 0.0, "fail_until": 0.0,
                              "fail_error": ""})
        _FB_BOOT_FAILS.clear()


def extract_facebook_gql_template(page_html: str) -> tuple[str, dict[str, Any]] | None:
    """Return (queryID, variables) of the search-content preloader in a Marketplace page."""
    dec = json.JSONDecoder()
    for m in re.finditer(r'"queryID":"(\d+)","variables":(?=\{)', page_html):
        try:
            variables, end = dec.raw_decode(page_html, m.end())
        except ValueError:
            continue
        if page_html.startswith(f',"queryName":"{FACEBOOK_GQL_NAME}"', end) and isinstance(variables, dict):
            return m.group(1), variables
    return None


def _facebook_env_template() -> tuple[str, dict[str, Any]] | None:
    qid = os.environ.get("FACEBOOK_GQL_QUERY_ID", "").strip()
    raw = os.environ.get("FACEBOOK_GQL_VARIABLES", "").strip()
    if qid.isdigit() and raw:
        try:
            variables = json.loads(raw)
        except ValueError:
            return None
        if isinstance(variables, dict):
            return qid, variables
    return None


def _facebook_template(proxy_url: str, http_client: Any, *, bad_id: str = "") -> tuple[str, dict[str, Any]]:
    """Cached (queryID, variables). Fetches the search page only when the cache is empty/expired/stale."""
    env = _facebook_env_template()
    if env is not None and not bad_id:
        return env
    from vinted_platform import sites as _sites

    with _FB_GQL_LOCK:
        now = _fb_time.time()
        cached_id = _FB_GQL_CACHE["id"]
        if cached_id and _FB_GQL_CACHE["expires"] > now and (not bad_id or cached_id != bad_id):
            return cached_id, _FB_GQL_CACHE["vars"]
        fail_key = str(proxy_url or "")
        failed = _FB_BOOT_FAILS.get(fail_key)
        if failed is not None and failed[0] > now:
            raise _FacebookGqlError(failed[1] or "facebook_bootstrap_failed")
        if bad_id and now - float(_FB_GQL_CACHE["attempt"] or 0) < FACEBOOK_GQL_MIN_REFRESH_SEC:
            if cached_id:
                return cached_id, _FB_GQL_CACHE["vars"]
            raise _FacebookGqlError("facebook_bootstrap_rate_limited")
        _FB_GQL_CACHE["attempt"] = now
        err = ""
        try:
            response = _sites._http_request(
                "GET",
                FACEBOOK_BOOTSTRAP_URL,
                headers={
                    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "accept-language": "en-US,en;q=0.9",
                    "sec-fetch-dest": "document",
                    "sec-fetch-mode": "navigate",
                    "sec-fetch-site": "none",
                    "sec-fetch-user": "?1",
                    "upgrade-insecure-requests": "1",
                },
                proxy_url=proxy_url,
                http_client=http_client,
                browser=FACEBOOK_BROWSER_PROFILE,
            )
            code = _sites._status_code(response)
            found = extract_facebook_gql_template(_sites._response_text(response)) if code == 200 else None
            if found is None:
                err = f"facebook_bootstrap_http_{code}" if code != 200 else "facebook_bootstrap_no_template"
        except Exception as exc:
            found = None
            err = f"facebook_bootstrap_{type(exc).__name__}"
        if found is None:
            if len(_FB_BOOT_FAILS) >= 256:
                for stale in [k for k, v in _FB_BOOT_FAILS.items() if v[0] <= now] or list(_FB_BOOT_FAILS):
                    _FB_BOOT_FAILS.pop(stale, None)
            _FB_BOOT_FAILS[fail_key] = (now + FACEBOOK_GQL_FAIL_TTL_SEC, err)
            raise _FacebookGqlError(err)
        _FB_GQL_CACHE.update({"id": found[0], "vars": found[1], "expires": now + FACEBOOK_GQL_TTL_SEC,
                              "fail_until": 0.0, "fail_error": ""})
        _FB_BOOT_FAILS.pop(fail_key, None)
        return found


def build_facebook_gql_variables(
    template: dict[str, Any],
    query: str,
    lat: float,
    lng: float,
    *,
    radius_km: int = 65,
    min_price: float | None = None,
    max_price: float | None = None,
) -> dict[str, Any]:
    """Pruned GraphQL variables with 24/24 exact-order parity (~930 B vs ~1,845 B full template)."""
    import copy

    q = _str(query)
    tpl_params = template.get("params") if isinstance(template.get("params"), dict) else {}
    tpl_bqf = tpl_params.get("bqf") if isinstance(tpl_params.get("bqf"), dict) else {}
    brp = copy.deepcopy(tpl_params.get("browse_request_params") or {})
    brp.pop("commerce_search_and_rp_category_id", None)
    brp["filter_location_latitude"] = float(lat)
    brp["filter_location_longitude"] = float(lng)
    if radius_km and int(radius_km) > 0:
        brp["filter_radius_km"] = int(radius_km)
    brp["commerce_search_and_rp_ctime_days"] = None
    brp["commerce_search_sort_by"] = "CREATION_TIME_DESCEND"
    if min_price is not None:
        brp["filter_price_lower_bound"] = max(0, int(round(float(min_price) * 100)))  # bounds are in cents
    if max_price is not None:
        brp["filter_price_upper_bound"] = max(0, int(round(float(max_price) * 100)))
    return {
        "buyLocation": {"latitude": float(lat), "longitude": float(lng)},
        "count": int(template.get("count") or 24),
        "scale": int(template.get("scale") or 1),
        "params": {
            "bqf": {"callsite": tpl_bqf.get("callsite") or "COMMERCE_MKTPLACE_WWW", "query": q},
            "browse_request_params": brp,
            "custom_request_params": {"search_vertical": "C2C", "surface": "SEARCH"},
        },
    }


def _facebook_gql_post(query_id: str, variables: dict[str, Any], proxy_url: str, http_client: Any) -> Any:
    from vinted_platform import sites as _sites

    body = _fb_urlencode({
        "__a": "1",
        "__comet_req": "15",
        "variables": json.dumps(variables, separators=(",", ":"), ensure_ascii=False),
        "doc_id": query_id,
    }).encode("utf-8")
    headers = {
        "content-type": "application/x-www-form-urlencoded",
        "accept": "*/*",
        "accept-language": "en-US,en;q=0.9",
        "origin": "https://www.facebook.com",
        "referer": "https://www.facebook.com/marketplace/",
        "sec-fetch-site": "same-origin",
        "sec-fetch-mode": "cors",
        "sec-fetch-dest": "empty",
    }
    client = http_client if http_client is not None else _sites._client_for(proxy_url, FACEBOOK_BROWSER_PROFILE)
    poster = getattr(client, "post", None)
    if not callable(poster):
        raise _FacebookGqlError("facebook_client_cannot_post")
    return poster(FACEBOOK_GQL_URL, headers=headers, content=body)


def _facebook_gql_listings(response: Any) -> list[dict[str, Any]]:
    """Parse a GraphQL response. Raises _FacebookGqlError (stale=True when the doc id looks dead)."""
    from vinted_platform import sites as _sites

    code = _sites._status_code(response)
    text = _sites._response_text(response)
    if code >= 400 or code == 0:
        raise _FacebookGqlError(f"facebook_gql_http_{code}", code, stale=code in (400, 404))
    first = text.lstrip()
    if not first.startswith("{"):
        raise _FacebookGqlError("facebook_gql_not_json", code or 502, stale=True)
    try:
        payload, _ = json.JSONDecoder().raw_decode(first)
    except ValueError:
        raise _FacebookGqlError("facebook_gql_bad_json", code or 502, stale=True)
    data = payload.get("data") if isinstance(payload, dict) else None
    search = data.get("marketplace_search") if isinstance(data, dict) else None
    feed = search.get("feed_units") if isinstance(search, dict) else None
    edges = feed.get("edges") if isinstance(feed, dict) else None
    if not isinstance(edges, list):
        errs = payload.get("errors") if isinstance(payload, dict) else None
        msg = ""
        if isinstance(errs, list) and errs and isinstance(errs[0], dict):
            msg = _str(errs[0].get("message") or errs[0].get("summary"))[:120]
        elif isinstance(payload, dict) and payload.get("errorSummary"):
            msg = _str(payload.get("errorSummary"))[:120]
        # "Rate limit exceeded" is Facebook refusing the IP, not a dead query id: refetching the
        # search page through the same IP would only spend another ~400 KB.
        refused = bool(re.search(r"rate limit", msg, re.I))
        raise _FacebookGqlError(f"facebook_gql_no_feed {msg}".strip(), 429 if refused else (code or 502),
                                stale=not refused)
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for edge in edges:
        node = edge.get("node") if isinstance(edge, dict) else None
        listing = node.get("listing") if isinstance(node, dict) else None
        if not isinstance(listing, dict):
            continue  # MarketplaceSearchFeedNoResults and other non-listing units
        item = normalize_facebook_listing(listing)
        if not item or item["item_id"] in seen:
            continue
        price_obj = listing.get("listing_price")
        if isinstance(price_obj, dict):
            _, cur = _parse_price_text(_str(price_obj.get("formatted_amount")))
            if cur:
                item["currency"] = cur
        seen.add(item["item_id"])
        out.append(item)
    return out


def fetch_facebook_gql(
    query: str,
    *,
    location: str = "",
    lat: float | None = None,
    lng: float | None = None,
    radius_km: int = 65,
    min_price: float | None = None,
    max_price: float | None = None,
    proxy_url: str = "",
    http_client: Any = None,
) -> list[dict[str, Any]]:
    """Stateless Marketplace search. Returns listings (possibly []) or raises _FacebookGqlError."""
    rlat, rlng = resolve_location_coords(location, lat, lng)
    if rlat is None or rlng is None:
        raise _FacebookGqlError("facebook_location_unresolved")
    qid, template = _facebook_template(proxy_url, http_client)
    for attempt in range(2):
        variables = build_facebook_gql_variables(
            template, query, rlat, rlng, radius_km=radius_km, min_price=min_price, max_price=max_price,
        )
        try:
            response = _facebook_gql_post(qid, variables, proxy_url, http_client)
            return _facebook_gql_listings(response)
        except _FacebookGqlError as exc:
            if not exc.stale or attempt == 1:
                raise
            qid, template = _facebook_template(proxy_url, http_client, bad_id=qid)
        except Exception as exc:
            if isinstance(exc, _FacebookGqlError):
                raise
            raise _FacebookGqlError(f"facebook_gql_{type(exc).__name__}: {exc}"[:200], 502)
    return []
