# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""One Marktplaats snipe run, with no Atlas server and no third-party packages.

Reads the previous state (JSON, optional), searches Marktplaats with the Atlas
adapter, and prints the new state as JSON: the current listings, with the time
each was first seen, and the ids that are new since the previous run.

    python scripts/marktplaats_watch.py --query voron --max-price 500 \
        --previous state.json > new_state.json

Used by a scheduled Claude task that stores the state in an artifact page, so
the snipe runs and shows up inside Claude.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vinted_platform import sites  # noqa: E402

MAX_LISTINGS = 50


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _category(url: str) -> str:
    m = re.match(r"https://www\.marktplaats\.nl/v/[^/]+/([^/]+)/", url or "")
    return m.group(1).replace("-", " ") if m else ""


def _matches(item: dict, words: list[str]) -> bool:
    text = f"{item.get('title', '')} {item.get('description', '')}".lower()
    return all(w in text for w in words)


def run(query: str, *, max_price: float | None, min_price: float | None, location: str,
        previous: dict | None) -> dict:
    previous = previous or {}
    first_seen = {str(x.get("id")): x.get("firstSeen") for x in previous.get("listings") or []}
    had_run = bool(previous.get("ranAt"))
    now = _now()
    out = {
        "query": query,
        "maxPrice": max_price,
        "minPrice": min_price,
        "location": location,
        "ranAt": now,
        "runs": int(previous.get("runs") or 0) + 1,
        "error": "",
        "listings": previous.get("listings") or [],
        "newIds": [],
    }
    try:
        items = sites.fetch_marktplaats_items(
            query, max_price=max_price, min_price=min_price, location=location, per_page=60
        )
    except Exception as exc:  # keep the last good listings, report the failure
        out["error"] = f"{type(exc).__name__}: {exc}"[:300]
        return out

    words = [w for w in re.split(r"\s+", query.lower()) if w]
    listings = []
    for it in items:
        if not _matches(it, words):
            continue
        iid = str(it.get("item_id"))
        url = str(it.get("url") or "")
        photo = str(it.get("photo_url") or "")
        if photo.startswith("//"):
            photo = "https:" + photo
        listings.append({
            "id": iid,
            "title": str(it.get("title") or "")[:140],
            "price": it.get("price"),
            "currency": it.get("currency") or "EUR",
            "url": url if url.startswith("https://") else "",
            "photo": photo if photo.startswith("https://") else "",
            "category": _category(url),
            "condition": str(it.get("condition") or ""),
            "seller": str(it.get("seller_name") or "")[:80],
            "description": str(it.get("description") or "")[:400],
            "firstSeen": first_seen.get(iid) or now,
        })
    listings.sort(key=lambda x: x["firstSeen"], reverse=True)
    out["listings"] = listings[:MAX_LISTINGS]
    # The first run has nothing to compare with, so nothing is "new" yet.
    out["newIds"] = [x["id"] for x in out["listings"] if had_run and x["id"] not in first_seen]
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--query", required=True)
    p.add_argument("--max-price", type=float, default=None)
    p.add_argument("--min-price", type=float, default=None)
    p.add_argument("--location", default="", help='Dutch postcode or city, optional radius: "Utrecht, 25"')
    p.add_argument("--previous", default="", help="JSON file with the previous state")
    a = p.parse_args(argv)
    previous = None
    if a.previous and Path(a.previous).is_file():
        raw = Path(a.previous).read_text(encoding="utf-8").strip()
        previous = json.loads(raw) if raw else None
    state = run(a.query, max_price=a.max_price, min_price=a.min_price, location=a.location, previous=previous)
    json.dump(state, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0 if not state["error"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
