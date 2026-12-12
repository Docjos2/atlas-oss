# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Unit tests for per-watchlist three-state filter policy and category/detail helpers."""
from __future__ import annotations

import json
import unittest

from vinted_platform import detector


_BASE_WL = {
    "query": "iphone 15",
    "max_price": 500.0,
    "min_price": 50.0,
    "target_resale_price": 750.0,
    "min_grade": "B",
}


def _listing(**overrides):
    base = {
        "title": "iPhone 15 128GB Unlocked",
        "description": "",
        "condition": "Good",
        "price": 350.0,
        "seller_rating": 4.9,
        "seller_reviews": 30,
    }
    base.update(overrides)
    return base


class TestDefaultBehaviorAndParsing(unittest.TestCase):
    def test_default_behavior_clean_and_junk_identical_across_empty_or_invalid_policies(self):
        listings = [
            _listing(title="Nintendo Switch OLED", price=250.0),
            _listing(title="Nintendo Switch OLED empty box", price=25.0),
            _listing(title="MacBook Pro for parts only", price=150.0),
            _listing(title="PS5 console not working", price=120.0),
            _listing(title="iPhone 15 cracked screen", price=200.0),
            _listing(title="Rolex Submariner replica", price=180.0),
            _listing(title="Charizard proxy card", price=60.0),
            _listing(title="iPhone 15 case only", price=60.0),
            _listing(title="iPhone 15 iCloud locked", price=150.0),
            _listing(title="iPhone 15 SIM locked", price=180.0),
            _listing(title="2018 Honda Civic salvage title", price=350.0),
        ]
        wl_none = dict(_BASE_WL)
        wl_variants = [
            {**_BASE_WL, "filter_policy": None},
            {**_BASE_WL, "filter_policy": {}},
            {**_BASE_WL, "filter_policy": ""},
            {**_BASE_WL, "filter_policy": "{}"},
            {**_BASE_WL, "filter_policy": "{not valid json"},
            {**_BASE_WL, "filter_policy": "[1, 2, 3]"},
            {**_BASE_WL, "filter_policy": 12345},
            {**_BASE_WL, "filter_policy": {"unknown_tag": "allow", "damaged": "bogus_mode"}},
        ]
        legacy_keys = (
            "grade", "score", "flags", "hard_reject", "estimated_total",
            "estimated_margin", "meets_min_grade", "needs_stage2",
            "price", "price_ratio", "min_grade",
        )
        for item in listings:
            baseline = detector.score_listing_stage1(item, wl_none)
            for wl in wl_variants:
                res = detector.score_listing_stage1(item, wl)
                for key in legacy_keys:
                    self.assertEqual(res[key], baseline[key], f"Mismatch on {item['title']} key={key}")
                self.assertEqual(res["filter_policy"], baseline["filter_policy"])
                self.assertEqual(res["matched_tags"], baseline["matched_tags"])

        # Sanity check clean vs junk outcomes
        clean = detector.score_listing_stage1(listings[0], wl_none)
        self.assertEqual(clean["grade"], "A")
        self.assertFalse(clean["hard_reject"])
        self.assertEqual(clean["matched_tags"], [])
        for junk_item in listings[1:]:
            res = detector.score_listing_stage1(junk_item, wl_none)
            self.assertEqual(res["grade"], "F", junk_item["title"])
            self.assertTrue(res["hard_reject"], junk_item["title"])
            self.assertTrue(any(f.startswith("junk:") for f in res["flags"]), res["flags"])

    def test_parse_filter_policy_json_string_and_invalid_entries(self):
        raw = json.dumps({
            "damaged": "ALLOW",
            "for_parts": "require",
            "made_up_tag": "allow",
            "replica": "maybe",
            "empty_box": 42,
        })
        parsed = detector.parse_filter_policy(raw)
        self.assertEqual(parsed, {"damaged": "allow", "for_parts": "require"})
        self.assertEqual(detector.parse_filter_policy("not json"), {})
        self.assertEqual(detector.parse_filter_policy(["damaged"]), {})
        self.assertEqual(detector.parse_filter_policy(None), {})

    def test_stage1_result_exposes_new_introspection_keys(self):
        wl = {**_BASE_WL, "filter_policy": {"damaged": "allow"}}
        res = detector.score_listing_stage1(_listing(title="iPhone 15 cracked back"), wl)
        self.assertFalse(res["hard_reject"])
        self.assertEqual(res["matched_tags"], ["damaged"])
        self.assertEqual(res["filter_policy"]["damaged"], "allow")
        self.assertEqual(res["filter_policy"]["icloud_locked"], "exclude")
        self.assertEqual(res["auto_filter_tags"], [])


class TestThreeStateModesAndAlias(unittest.TestCase):
    def test_exclude_allow_require_modes(self):
        cracked = _listing(title="iPhone 15 cracked screen")
        clean = _listing(title="iPhone 15 mint unlocked")

        # exclude (default): rejects with tag name
        r_excl = detector.score_listing_stage1(cracked, _BASE_WL)
        self.assertTrue(r_excl["hard_reject"])
        self.assertIn("junk:damaged", r_excl["flags"])

        # allow: no rejection and no penalty compared to clean listing
        wl_allow = {**_BASE_WL, "filter_policy": {"damaged": "allow"}}
        r_allow = detector.score_listing_stage1(cracked, wl_allow)
        r_clean = detector.score_listing_stage1(clean, wl_allow)
        self.assertFalse(r_allow["hard_reject"])
        self.assertEqual(r_allow["grade"], r_clean["grade"])
        self.assertEqual(r_allow["score"], r_clean["score"])

        # require (single tag): cracked passes, clean rejected
        wl_req = {**_BASE_WL, "filter_policy": {"damaged": "require"}}
        r_req_hit = detector.score_listing_stage1(cracked, wl_req)
        self.assertFalse(r_req_hit["hard_reject"])
        self.assertEqual(r_req_hit["grade"], "A")
        r_req_miss = detector.score_listing_stage1(clean, wl_req)
        self.assertTrue(r_req_miss["hard_reject"])
        self.assertEqual(r_req_miss["grade"], "F")
        self.assertTrue(any(f.startswith("missing_required:") and "damaged" in f for f in r_req_miss["flags"]))

    def test_require_multiple_tags_uses_any_of_semantics(self):
        wl = {**_BASE_WL, "filter_policy": {"damaged": "require", "for_parts": "require"}}
        only_cracked = detector.score_listing_stage1(_listing(title="iPhone 15 cracked screen"), wl)
        only_parts = detector.score_listing_stage1(_listing(title="iPhone 15 for parts"), wl)
        both = detector.score_listing_stage1(_listing(title="iPhone 15 cracked for parts"), wl)
        neither = detector.score_listing_stage1(_listing(title="iPhone 15 mint condition"), wl)
        excluded_too = detector.score_listing_stage1(_listing(title="iPhone 15 cracked empty box"), wl)

        self.assertFalse(only_cracked["hard_reject"])
        self.assertFalse(only_parts["hard_reject"])
        self.assertFalse(both["hard_reject"])
        self.assertTrue(neither["hard_reject"])
        self.assertIn("missing_required:for_parts|damaged", neither["flags"])
        # Still rejects excluded tags even if a required tag matched
        self.assertTrue(excluded_too["hard_reject"])
        self.assertIn("junk:empty_box", excluded_too["flags"])

    def test_json_string_policy_works_in_stage1(self):
        wl = {**_BASE_WL, "filter_policy": json.dumps({"icloud_locked": "allow", "damaged": "require"})}
        hit = detector.score_listing_stage1(_listing(title="iPhone 15 cracked iCloud locked"), wl)
        self.assertFalse(hit["hard_reject"])
        self.assertEqual(set(hit["matched_tags"]), {"damaged", "icloud_locked"})
        miss = detector.score_listing_stage1(_listing(title="iPhone 15 iCloud locked"), wl)
        self.assertTrue(miss["hard_reject"])
        self.assertIn("missing_required:damaged", miss["flags"])

    def test_locked_alias_and_split_tags(self):
        icloud_item = _listing(title="iPhone 15 iCloud activation lock")
        mdm_item = _listing(title="MacBook Air MDM managed")
        find_my_on = _listing(title="iPhone 15 Find My on")
        find_my_off = _listing(title="iPhone 15 Find My iPhone off unlocked")
        carrier_item = _listing(title="iPhone 15 SIM locked to AT&T")

        # Default excludes both icloud_locked and carrier_locked
        self.assertIn("junk:icloud_locked", detector.score_listing_stage1(icloud_item, _BASE_WL)["flags"])
        self.assertIn("junk:icloud_locked", detector.score_listing_stage1(mdm_item, _BASE_WL)["flags"])
        self.assertIn("junk:icloud_locked", detector.score_listing_stage1(find_my_on, _BASE_WL)["flags"])
        self.assertFalse(detector.score_listing_stage1(find_my_off, _BASE_WL)["hard_reject"])
        self.assertIn("junk:carrier_locked", detector.score_listing_stage1(carrier_item, _BASE_WL)["flags"])

        # locked alias sets BOTH icloud_locked and carrier_locked
        wl_allow_locked = {**_BASE_WL, "filter_policy": {"locked": "allow"}}
        eff = detector.effective_filter_policy(wl_allow_locked)
        self.assertEqual(eff["policy"]["icloud_locked"], "allow")
        self.assertEqual(eff["policy"]["carrier_locked"], "allow")
        self.assertFalse(detector.score_listing_stage1(icloud_item, wl_allow_locked)["hard_reject"])
        self.assertFalse(detector.score_listing_stage1(carrier_item, wl_allow_locked)["hard_reject"])

        # Explicit canonical tag overrides the locked alias
        wl_mixed = {**_BASE_WL, "filter_policy": {"locked": "allow", "icloud_locked": "exclude"}}
        self.assertTrue(detector.score_listing_stage1(icloud_item, wl_mixed)["hard_reject"])
        self.assertFalse(detector.score_listing_stage1(carrier_item, wl_mixed)["hard_reject"])


class TestQueryIntentOverride(unittest.TestCase):
    def test_query_intent_auto_requires_matched_tags(self):
        wl_cracked = {**_BASE_WL, "query": "iphone 15 cracked"}
        eff = detector.effective_filter_policy(wl_cracked)
        self.assertEqual(eff["policy"]["damaged"], "require")
        self.assertEqual(eff["auto_tags"], ["damaged"])
        self.assertEqual(eff["sources"]["damaged"], "auto")

        # Cracked listing passes, clean listing rejected as missing_required
        hit = detector.score_listing_stage1(_listing(title="iPhone 15 cracked screen"), wl_cracked)
        self.assertFalse(hit["hard_reject"])
        self.assertEqual(hit["auto_filter_tags"], ["damaged"])
        miss = detector.score_listing_stage1(_listing(title="iPhone 15 mint"), wl_cracked)
        self.assertTrue(miss["hard_reject"])
        self.assertIn("missing_required:damaged", miss["flags"])

        # Multi-tag query intent examples
        eff_parts = detector.effective_filter_policy({**_BASE_WL, "query": "macbook for parts"})
        self.assertEqual(eff_parts["policy"]["for_parts"], "require")
        self.assertIn("for_parts", eff_parts["auto_tags"])

        eff_icloud = detector.effective_filter_policy({**_BASE_WL, "query": "icloud locked iphone"})
        self.assertEqual(eff_icloud["policy"]["icloud_locked"], "require")
        self.assertIn("icloud_locked", eff_icloud["auto_tags"])

    def test_explicit_policy_wins_over_query_intent(self):
        wl_allow = {**_BASE_WL, "query": "iphone 15 cracked", "filter_policy": {"damaged": "allow"}}
        eff_allow = detector.effective_filter_policy(wl_allow)
        self.assertEqual(eff_allow["policy"]["damaged"], "allow")
        self.assertEqual(eff_allow["sources"]["damaged"], "explicit")
        self.assertEqual(eff_allow["auto_tags"], [])
        # Both cracked and clean pass when explicit policy sets allow
        self.assertFalse(detector.score_listing_stage1(_listing(title="iPhone 15 cracked"), wl_allow)["hard_reject"])
        self.assertFalse(detector.score_listing_stage1(_listing(title="iPhone 15 mint"), wl_allow)["hard_reject"])

        wl_excl = {**_BASE_WL, "query": "iphone 15 cracked", "filter_policy": {"damaged": "exclude"}}
        eff_excl = detector.effective_filter_policy(wl_excl)
        self.assertEqual(eff_excl["policy"]["damaged"], "exclude")
        self.assertTrue(detector.score_listing_stage1(_listing(title="iPhone 15 cracked"), wl_excl)["hard_reject"])


class TestNonEnglishPatterns(unittest.TestCase):
    def test_multilingual_salvage_and_lock_tags(self):
        cases = [
            # icloud_locked across languages
            ("iPhone 15 verrouillé", "icloud_locked"),
            ("iPhone 15 gesperrt", "icloud_locked"),
            ("iPhone 15 bloqueado", "icloud_locked"),
            ("iPhone 15 bloccato", "icloud_locked"),
            ("iPhone 15 vergrendeld", "icloud_locked"),
            ("iPhone 15 zablokowany", "icloud_locked"),
            # carrier_locked across languages
            ("iPhone 15 sim verrouillé", "carrier_locked"),
            ("iPhone 15 netz gesperrt", "carrier_locked"),
            ("iPhone 15 bloqueado por operador", "carrier_locked"),
            ("iPhone 15 sim bloccato", "carrier_locked"),
            ("iPhone 15 sim vergrendeld", "carrier_locked"),
            ("iPhone 15 blokada simlock", "carrier_locked"),
            # salvage_title across EN/FR/DE/ES/IT/NL/PL
            ("2019 Honda Civic rebuilt title", "salvage_title"),
            ("2019 Toyota Camry branded title", "salvage_title"),
            ("Peugeot 208 épave procédure VEI", "salvage_title"),
            ("VW Golf Unfallwagen Totalschaden", "salvage_title"),
            ("Seat Leon siniestro total", "salvage_title"),
            ("Fiat 500 auto incidentata", "salvage_title"),
            ("BMW 320i schadeauto", "salvage_title"),
            ("Audi A4 powypadkowy szkoda całkowita", "salvage_title"),
            # existing multilingual patterns preserved
            ("Switch boîte vide", "empty_box"),
            ("MacBook pour pièces", "for_parts"),
            ("PS5 funktioniert nicht", "not_working"),
            ("iPhone pantalla rota", "damaged"),
            ("Sac réplique", "replica"),
            ("Coque iPhone 15", "accessory_only"),
        ]
        for title, expected_tag in cases:
            matched = detector.match_filter_tags(title)
            self.assertIn(expected_tag, matched, f"Expected {expected_tag} for {title!r}, got {matched}")

        # Carrier-locked phrases in non-English should not also trip icloud_locked
        self.assertEqual(detector.match_filter_tags("iPhone 15 sim verrouillé"), ["carrier_locked"])
        self.assertEqual(detector.match_filter_tags("iPhone 15 bloqueado por operador"), ["carrier_locked"])
        # Clean titles should not trip salvage_title
        self.assertEqual(detector.match_filter_tags("2019 Honda Civic clean title no salvage"), [])


class TestDetailPageSupport(unittest.TestCase):
    def test_needs_detail_check_gating(self):
        no_desc = _listing(title="iPhone 15 128GB", description="")
        with_desc = _listing(title="iPhone 15 128GB", description="Mint condition, clean IMEI")
        s1_pass = detector.score_listing_stage1(no_desc, _BASE_WL)
        self.assertFalse(s1_pass["hard_reject"])
        self.assertTrue(s1_pass["meets_min_grade"])

        # Passes Stage 1 + no description + default exclude tags -> True
        self.assertTrue(detector.needs_detail_check(no_desc, _BASE_WL, s1_pass))

        # Already has description -> False
        self.assertFalse(detector.needs_detail_check(with_desc, _BASE_WL, s1_pass))

        # Rejected in Stage 1 -> False
        s1_reject = detector.score_listing_stage1(_listing(title="iPhone 15 empty box"), _BASE_WL)
        self.assertFalse(detector.needs_detail_check(no_desc, _BASE_WL, s1_reject))

        # Below min_grade (grade D over budget) -> False
        s1_low = detector.score_listing_stage1(_listing(price=620.0), _BASE_WL)
        self.assertFalse(s1_low["meets_min_grade"])
        self.assertFalse(detector.needs_detail_check(no_desc, _BASE_WL, s1_low))

        # Every tag set to allow -> False
        all_allow = {tag: "allow" for tag in detector.FILTER_TAGS}
        wl_all_allow = {**_BASE_WL, "filter_policy": all_allow}
        self.assertFalse(detector.needs_detail_check(no_desc, wl_all_allow, s1_pass))

    def test_apply_detail_text_rejects_hidden_defect_or_satisfies_require(self):
        item = _listing(title="iPhone 15 128GB", description="")
        s1 = detector.score_listing_stage1(item, _BASE_WL)
        self.assertFalse(s1["hard_reject"])

        # Hidden iCloud lock in detail body rejects under default policy
        after_bad = detector.apply_detail_text(item, _BASE_WL, "Great shape, has iCloud lock from old owner.")
        self.assertTrue(after_bad["hard_reject"])
        self.assertEqual(after_bad["grade"], "F")
        self.assertIn("junk:icloud_locked", after_bad["flags"])
        self.assertIn("icloud_locked", after_bad["matched_tags"])
        self.assertTrue(after_bad["detail_checked"])
        # Does not mutate input listing
        self.assertEqual(item["description"], "")

        # Clean detail body stays passing
        after_clean = detector.apply_detail_text(item, _BASE_WL, "Battery 98%, Find My iPhone is off, factory unlocked.")
        self.assertFalse(after_clean["hard_reject"])
        self.assertEqual(after_clean["grade"], "A")
        self.assertTrue(after_clean["detail_checked"])

        # Hidden iCloud lock satisfies a require policy
        wl_req = {**_BASE_WL, "filter_policy": {"icloud_locked": "require"}}
        after_req = detector.apply_detail_text(item, wl_req, "Selling cheap because activation locked")
        self.assertFalse(after_req["hard_reject"])
        self.assertEqual(after_req["grade"], "A")
        self.assertIn("icloud_locked", after_req["matched_tags"])


class TestCategoriesFilterOptionsAndSiteNative(unittest.TestCase):
    def test_detect_category(self):
        self.assertEqual(detector.detect_category({"query": "iphone 15 pro 128gb"}), "phones")
        self.assertEqual(detector.detect_category({"query": "Samsung Galaxy S24"}), "phones")
        self.assertEqual(detector.detect_category({"query": "honda civic 2018"}), "vehicles")
        self.assertEqual(detector.detect_category({"query": "toyota camry", "category": "Cars"}), "vehicles")
        self.assertEqual(detector.detect_category({"query": "vintage carhartt jacket"}), "apparel")
        self.assertEqual(detector.detect_category({"query": "nike dunk low size 10"}), "apparel")
        self.assertEqual(detector.detect_category({"query": "macbook pro m3"}), "electronics")
        self.assertEqual(detector.detect_category({"query": "ps5 slim disc"}), "electronics")
        self.assertEqual(detector.detect_category({"query": "oak dining table"}), "general")
        # Explicit category field overrides ambiguous query
        self.assertEqual(detector.detect_category({"query": "vintage lot", "category": "phones"}), "phones")
        # Car accessories should not be classified as vehicles
        self.assertNotEqual(detector.detect_category({"query": "car charger usb c"}), "vehicles")

    def test_filter_options_for_each_category(self):
        for cat in detector.FILTER_CATEGORIES:
            opts = detector.filter_options_for(cat)
            self.assertTrue(len(opts) > 0, cat)
            for opt in opts:
                self.assertEqual(set(opt.keys()), {"tag", "label", "default_mode", "description"})
                self.assertIn(opt["tag"], detector.FILTER_TAGS)
                self.assertIn(opt["default_mode"], detector.FILTER_MODES)
                self.assertTrue(opt["label"])
                self.assertTrue(opt["description"])

        phone_tags = [o["tag"] for o in detector.filter_options_for("phones")]
        self.assertIn("icloud_locked", phone_tags)
        self.assertIn("carrier_locked", phone_tags)
        self.assertIn("damaged", phone_tags)

        vehicle_tags = [o["tag"] for o in detector.filter_options_for("vehicles")]
        self.assertIn("salvage_title", vehicle_tags)

        # Unknown category falls back to general
        self.assertEqual(detector.filter_options_for("spaceships"), detector.filter_options_for("general"))

    def test_site_native_filters_only_contains_verified_adapter_params(self):
        # condition and title_status are not implemented in sites.py adapters, so omitted
        self.assertNotIn("condition", detector.SITE_NATIVE_FILTERS)
        self.assertNotIn("title_status", detector.SITE_NATIVE_FILTERS)
        cl = detector.site_native_filters_for("craigslist")
        self.assertEqual(cl["owner_only"]["param"], "purveyor")
        self.assertEqual(cl["posted_today"]["param"], "postedToday")
        self.assertEqual(detector.site_native_filters_for("mercari")["listing_status"]["param"], "itemStatuses")
        self.assertEqual(detector.site_native_filters_for("olx")["exclude_promoted"]["param"], "promoted")
        self.assertEqual(detector.site_native_filters_for("unknown_site"), {})


if __name__ == "__main__":
    unittest.main()
