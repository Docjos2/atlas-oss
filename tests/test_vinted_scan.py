# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""A Vinted search runs end to end through monitor.py with a made-up answer from Vinted:
the request is built, the listings are read, and the price limits are applied.
This catches a search that breaks quietly and returns nothing."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

os.environ.setdefault("ATLAS_FX_FETCH", "0")
os.environ.setdefault("VINTED_DATA_DIR", tempfile.mkdtemp(prefix="atlas-scan-test-"))

ITEMS = [
    {"id": 101, "title": "Nike Air Max 90", "price": {"amount": "25.0", "currency_code": "EUR"}, "url": "/items/101"},
    {"id": 102, "title": "Too dear", "price": {"amount": "900.0", "currency_code": "EUR"}, "url": "/items/102"},
]


class _Response:
    status_code = 200
    headers: dict = {}
    cookies: dict = {}

    def __init__(self, payload: dict) -> None:
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


class _Vinted:
    """Stands in for the network: the catalogue answers ITEMS, every other page answers empty."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def _answer(self, url, *args, **kwargs):
        self.urls.append(str(url))
        return _Response({"items": ITEMS} if "svc-catalogue" in str(url) else {})

    get = request = _answer


class VintedScanTest(unittest.TestCase):
    def test_a_search_returns_the_listings_inside_the_price_limit(self) -> None:
        from vinted_platform import monitor

        vinted = _Vinted()
        rows = monitor.fetch_catalog_items("www.vinted.fr", "nike", max_price=100, http_client=vinted, use_cache=False)
        self.assertEqual([row.get("item_id") for row in rows], [101])
        self.assertEqual(rows[0]["site"], "vinted")
        self.assertTrue(rows[0]["url"].startswith("https://www.vinted.fr/items/101"))
        catalogue = [url for url in vinted.urls if "svc-catalogue" in url]
        self.assertEqual(len(catalogue), 1)
        self.assertIn("search_text=nike", catalogue[0])
        self.assertIn("price_to=100", catalogue[0])


if __name__ == "__main__":
    unittest.main()
