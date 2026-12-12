# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Seller flags must be true: "priced high" only near or over the max, seller flags only from real data."""
from __future__ import annotations

import unittest

from vinted_platform import detector, monitor, sites

WL = {"query": "iphone 15", "max_price": 500.0, "min_price": 50.0, "target_resale_price": 750.0, "min_grade": "B"}


def _flags(**listing):
    base = {"title": "iPhone 15 128GB Unlocked", "description": "", "condition": "Good", "price": 250.0}
    base.update(listing)
    return detector.score_listing_stage1(base, dict(WL))["flags"]


class SellerFlagsTest(unittest.TestCase):
    def test_half_the_max_is_never_priced_high(self):
        flags = _flags(price=250.0, seller_reviews=0)
        self.assertNotIn("new_seller_high_price", flags)
        self.assertIn("seller_unknown", flags)  # a known 0 really is "no reviews"

    def test_near_the_max_with_no_reviews_is_priced_high(self):
        self.assertIn("new_seller_high_price", _flags(price=480.0, seller_reviews=0))

    def test_no_seller_data_means_no_seller_flag(self):
        for missing in ({}, {"seller_reviews": None}, {"seller_reviews": ""}):
            flags = _flags(price=480.0, **missing)
            self.assertNotIn("new_seller_high_price", flags, missing)
            self.assertNotIn("seller_unknown", flags, missing)

    def test_seller_with_reviews_gets_neither(self):
        flags = _flags(price=480.0, seller_reviews=12, seller_rating=4.6)
        self.assertNotIn("new_seller_high_price", flags)
        self.assertNotIn("seller_unknown", flags)

    def test_without_a_max_priced_high_uses_the_resale_estimate(self):
        wl = {"query": "iphone 15", "target_resale_price": 400.0}
        cheap = detector.score_listing_stage1({"title": "iPhone 15", "price": 150.0, "seller_reviews": 0}, wl)["flags"]
        dear = detector.score_listing_stage1({"title": "iPhone 15", "price": 390.0, "seller_reviews": 0}, wl)["flags"]
        self.assertNotIn("new_seller_high_price", cheap)
        self.assertIn("new_seller_high_price", dear)

    def test_sources_keep_unknown_review_counts_unknown(self):
        self.assertIsNone(monitor._count(None, ""))
        self.assertEqual(monitor._count(None, "0"), 0)
        self.assertEqual(sites._count(None, 7), 7)


if __name__ == "__main__":
    unittest.main()
