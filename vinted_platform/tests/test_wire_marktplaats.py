# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Marktplaats: request recipe, price semantics, paid-ad handling, paging, locations and error states.

The fixtures are synthetic but mirror the shape of the live ``/lrp/api/search`` response.
"""
from __future__ import annotations

import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from vinted_platform import detector, fx, sites
from vinted_platform.tests.test_sites_oss import FakeResponse, MockHttpClient

PAGE = 30


def _row(i, title="iPhone 15", cents=52500, price_type="FIXED", priority="NONE", distance=-1000, **extra):
    row = {
        "itemId": f"m{i}",
        "title": title,
        "description": "Short excerpt",
        "categorySpecificDescription": "A longer excerpt of the description that goes on a bit...",
        "priceInfo": {"priceCents": cents, "priceType": price_type},
        "location": {"cityName": "Utrecht", "countryName": "Nederland", "distanceMeters": distance},
        "imageUrls": [f"//images.marktplaats.com/api/v1/img/{i}?rule=ecg_mp_eps$_82.jpg"],
        "pictures": [{"mediumUrl": f"https://images.marktplaats.com/api/v1/img/{i}?rule=ecg_mp_eps$_82.jpg"}],
        "sellerInformation": {"sellerId": 4242, "sellerName": "Seller", "isVerified": False},
        "priorityProduct": priority,
        "reserved": False,
        "vipUrl": f"/v/telecommunicatie/mobiele-telefoons-apple-iphone/m{i}-iphone-15",
        "attributes": [{"key": "condition", "value": "Zo goed als nieuw", "values": ["Zo goed als nieuw"]}],
        "extendedAttributes": [{"key": "brand", "value": "Iphone", "values": ["Iphone"]}],
    }
    row.update(extra)
    return row


def _payload(rows, total=None):
    return {"listings": rows, "topBlock": [], "totalResultCount": total if total is not None else len(rows)}


def _busy_page(newest_organic):
    """A busy local search: 26 old paid ads pinned in front of 4 organic rows (as seen live)."""
    return [_row(100 + i, priority="DAGTOPPER") for i in range(26)] + [_row(newest_organic - i) for i in range(4)]


def _client(*pages):
    """A client answering page 0, 1, ... in order (offset // 30 picks the page)."""
    def handler(req):
        offset = int(parse_qs(urlsplit(req["url"]).query).get("offset", ["0"])[0])
        index = min(offset // PAGE, len(pages) - 1)
        return FakeResponse(200, json_data=_payload(pages[index]))
    return MockHttpClient(handler)


def _query(call):
    return parse_qs(urlsplit(call["url"]).query)


class MarktplaatsWireTests(unittest.TestCase):
    def test_request_recipe(self):
        c = _client([_row(300), _row(200)])
        state = sites._new_state()
        sites.fetch_marktplaats_items("iPhone 15", min_price=300, max_price=600, http_client=c, _state=state)
        self.assertEqual(len(c.calls), 1)
        call = c.calls[0]
        self.assertEqual(call["method"], "GET")
        parts = urlsplit(call["url"])
        self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", "https://www.marktplaats.nl/lrp/api/search")
        q = parse_qs(parts.query)
        self.assertEqual(q["query"], ["iPhone 15"])
        self.assertEqual(q["sortBy"], ["SORT_INDEX"])
        self.assertEqual(q["sortOrder"], ["DECREASING"])  # newest first
        self.assertEqual(q["limit"], ["30"])  # always a full page, whatever per_page is
        self.assertEqual(q["offset"], ["0"])
        self.assertEqual(q["attributeRanges[]"], ["PriceCents:30000:60000"])  # euros -> cents
        self.assertNotIn("postcode", q)
        self.assertEqual(call["headers"]["accept"], "application/json")
        self.assertTrue(state["ok"])

    def test_one_sided_price_bounds_use_null(self):
        c = _client([])
        sites.fetch_marktplaats_items("dyson", max_price=300, http_client=c)
        sites.fetch_marktplaats_items("dyson", min_price=200.5, http_client=c)
        self.assertEqual(_query(c.calls[0])["attributeRanges[]"], ["PriceCents:null:30000"])
        self.assertEqual(_query(c.calls[1])["attributeRanges[]"], ["PriceCents:20050:null"])

    def test_empty_query_sends_nothing(self):
        c = _client([])
        self.assertEqual(sites.fetch_marktplaats_items("   ", http_client=c), [])
        self.assertEqual(c.calls, [])

    def test_parsing_and_normalization(self):
        c = _client([_row(300, cents=52500), _row(200, "Mid", 40000, "MIN_BID")])
        items = sites.fetch_marktplaats_items("iphone", http_client=c)
        self.assertEqual([i["item_id"] for i in items], [300, 200])  # "m300" -> 300, newest first
        first = items[0]
        self.assertEqual(first["site"], "marktplaats")
        self.assertEqual(first["domain"], "www.marktplaats.nl")
        self.assertEqual(first["price"], 525.0)  # cents -> euros
        self.assertEqual(first["currency"], "EUR")
        self.assertEqual(first["url"], "https://www.marktplaats.nl/v/telecommunicatie/mobiele-telefoons-apple-iphone/m300-iphone-15")
        self.assertEqual(first["photo_url"], "https://images.marktplaats.com/api/v1/img/300?rule=ecg_mp_eps$_82.jpg")
        self.assertEqual(first["condition"], "Zo goed als nieuw")
        self.assertEqual(first["seller_id"], "4242")
        self.assertEqual(first["seller_name"], "Seller")
        self.assertIsNone(first["seller_rating"])  # the search payload has no rating: unknown, not 0
        self.assertEqual(first["description"], "A longer excerpt of the description that goes on a bit...")
        self.assertEqual(items[1]["price"], 400.0)  # "bieden vanaf" still shows its amount

    def test_brand_is_left_to_title_matching(self):
        # Marktplaats brand values are per category ("Iphone", "Overige merken"); a mismatch with the
        # watchlist brand is a hard reject in the detector, so no brand is passed on.
        items = sites.fetch_marktplaats_items("iphone", http_client=_client([_row(300)]))
        self.assertEqual(items[0]["brand"], "")

    def test_price_semantics(self):
        rows = [
            _row(600, cents=0, price_type="FAST_BID"),          # "Bieden": no price, NOT free
            _row(500, cents=0, price_type="SEE_DESCRIPTION"),
            _row(400, cents=0, price_type="FREE"),              # genuinely free
            _row(300, cents=99900, price_type="EXCHANGE"),      # swap: no price even if a number is present
            _row(200, cents=12345, price_type="FIXED"),
            _row(100, cents=30000, price_type="MIN_BID"),
        ]
        by_id = {i["item_id"]: i["price"] for i in sites.fetch_marktplaats_items("x", http_client=_client(rows))}
        self.assertEqual(by_id, {600: None, 500: None, 400: 0.0, 300: None, 200: 123.45, 100: 300.0})

    def test_price_filter_keeps_unpriced_ads(self):
        rows = [_row(300, cents=0, price_type="FAST_BID"), _row(200, cents=45000), _row(100, cents=90000)]
        items = sites.fetch_marktplaats_items("x", min_price=300, max_price=600, http_client=_client(rows))
        self.assertEqual([i["item_id"] for i in items], [300, 200])  # 900 euros is out, "bieden" stays

    def test_reserved_ads_are_dropped(self):
        items = sites.fetch_marktplaats_items("x", http_client=_client([_row(300, reserved=True), _row(200)]))
        self.assertEqual([i["item_id"] for i in items], [200])

    def test_wanted_ads_are_dropped(self):
        rows = [_row(500, "Gezocht: iPhone 15"), _row(400, "  GEVRAAGD iphone"), _row(300, "Ik zoek een iPhone"),
                _row(200, "iPhone 15 gezocht door velen"), _row(100, "Koper gezocht? Dit is een iPhone")]
        items = sites.fetch_marktplaats_items("x", http_client=_client(rows))
        self.assertEqual([i["item_id"] for i in items], [200, 100])  # only a leading wanted marker counts
        with mock.patch.object(sites, "MARKTPLAATS_KEEP_WANTED_ADS", True):
            self.assertEqual(len(sites.fetch_marktplaats_items("x", http_client=_client(rows))), 5)

    def test_promoted_ads_are_kept_only_when_they_belong_among_the_new_ones(self):
        # Paid "dagtopper" ads are pinned to the top and listed once. An old one (id below the oldest
        # organic row) is a re-promoted old ad; a newer one is a real new listing that paid for a spot.
        rows = [
            _row(900, "old promoted", priority="DAGTOPPER"),
            _row(1050, "new promoted", priority="DAGTOPPER"),
            _row(1100, "organic newest"),
            _row(1000, "organic oldest"),
        ]
        items = sites.fetch_marktplaats_items("x", http_client=_client(rows))
        self.assertEqual([i["item_id"] for i in items], [1100, 1050, 1000])  # sorted newest first

    def test_only_promoted_rows_are_all_kept(self):
        items = sites.fetch_marktplaats_items("x", http_client=_client([_row(5, priority="DAGTOPPER")]))
        self.assertEqual([i["item_id"] for i in items], [5])

    def test_duplicate_rows_are_collapsed(self):
        items = sites.fetch_marktplaats_items("x", http_client=_client([_row(7), _row(7), _row(6)]))
        self.assertEqual([i["item_id"] for i in items], [7, 6])

    def test_page_is_not_starved_by_paid_ads(self):
        # A busy local search: page 1 is mostly paid ads. The organic rows continue on page 2.
        page0 = _busy_page(4003)
        page1 = [_row(3000 - i) for i in range(PAGE)]
        c = _client(page0, page1)
        items = sites.fetch_marktplaats_items("fiets", http_client=c)
        self.assertEqual(len(c.calls), 2)
        self.assertEqual(_query(c.calls[0])["offset"], ["0"])
        self.assertEqual(_query(c.calls[1])["offset"], ["30"])
        self.assertEqual(len(items), 24)  # per_page, from both pages
        ids = [i["item_id"] for i in items]
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertEqual(ids[:4], [4003, 4002, 4001, 4000])  # page 1's organic rows are not lost

    def test_one_request_when_the_first_page_is_enough(self):
        c = _client([_row(1000 - i) for i in range(PAGE)])
        self.assertEqual(len(sites.fetch_marktplaats_items("x", http_client=c)), 24)
        self.assertEqual(len(c.calls), 1)

    def test_paging_stops_on_a_short_page_and_at_the_cap(self):
        c = _client([_row(10), _row(9)])  # fewer than a full page: nothing more to read
        sites.fetch_marktplaats_items("x", http_client=c)
        self.assertEqual(len(c.calls), 1)
        c = _client(_busy_page(9003), _busy_page(8003), _busy_page(7003), _busy_page(6003))  # 4 usable per page
        sites.fetch_marktplaats_items("x", http_client=c)
        self.assertEqual(len(c.calls), sites._MARKTPLAATS_MAX_PAGES)  # never yields enough: bounded

    def test_a_failing_later_page_keeps_what_the_first_page_gave(self):
        page0 = _busy_page(9003)

        def handler(req):
            if parse_qs(urlsplit(req["url"]).query)["offset"] == ["0"]:
                return FakeResponse(200, json_data=_payload(page0))
            return FakeResponse(429, text="slow down")
        state = sites._new_state()
        items = sites.fetch_marktplaats_items("fiets", http_client=MockHttpClient(handler), _state=state)
        self.assertTrue(state["ok"])
        self.assertEqual(len(items), 4)

    def test_per_page_caps_the_result(self):
        items = sites.fetch_marktplaats_items("x", per_page=5, http_client=_client([_row(1000 - i) for i in range(PAGE)]))
        self.assertEqual([i["item_id"] for i in items], [1000, 999, 998, 997, 996])

    def test_listing_url_never_leaves_marktplaats(self):
        rows = [_row(3, vipUrl="javascript:alert(1)"), _row(2, vipUrl="https://evil.example/m2"), _row(1, vipUrl="")]
        urls = [i["url"] for i in sites.fetch_marktplaats_items("x", http_client=_client(rows))]
        self.assertEqual(urls, ["https://link.marktplaats.nl/m3", "https://link.marktplaats.nl/m2", "https://link.marktplaats.nl/m1"])

    def test_photo_falls_back_to_protocol_relative_image_urls(self):
        row = _row(3)
        row["pictures"] = []
        item = sites.fetch_marktplaats_items("x", http_client=_client([row]))[0]
        self.assertEqual(item["photo_url"], "https://images.marktplaats.com/api/v1/img/3?rule=ecg_mp_eps$_82.jpg")
        row["imageUrls"] = ["http://insecure.example/x.jpg"]
        self.assertEqual(sites.fetch_marktplaats_items("x", http_client=_client([row]))[0]["photo_url"], "")


class MarktplaatsLocationTests(unittest.TestCase):
    def test_place_parsing(self):
        place = sites._marktplaats_place
        self.assertEqual(place(""), ("", 0))
        self.assertEqual(place("Nederland"), ("", 0))
        self.assertEqual(place("1012AB"), ("1012AB", 25))
        self.assertEqual(place("1012 ab"), ("1012AB", 25))
        self.assertEqual(place("3511"), ("3511", 25))
        self.assertEqual(place("Utrecht"), ("3511", 25))
        self.assertEqual(place("Utrecht, 10"), ("3511", 10))
        self.assertEqual(place("3511AB, 15 km"), ("3511AB", 15))
        self.assertEqual(place("Amsterdam, NL"), ("1012", 25))  # a trailing country word is not a radius
        self.assertEqual(place("'s-Hertogenbosch"), ("5211", 25))
        self.assertEqual(place("Den Haag, 9999"), ("2511", sites._MARKTPLAATS_MAX_KM))
        for unknown in ("Phoenix, AZ", "85004", "0123AB", "Narnia", "12"):
            self.assertIsNone(place(unknown), unknown)

    def test_postcode_and_radius_are_sent(self):
        c = _client([_row(2, distance=3000)])
        sites.fetch_marktplaats_items("fiets", location="Utrecht, 10", http_client=c)
        q = _query(c.calls[0])
        self.assertEqual(q["postcode"], ["3511"])
        self.assertEqual(q["distanceMeters"], ["10000"])

    def test_unknown_place_fails_the_poll_without_a_request(self):
        c = _client([_row(1)])
        state = sites._new_state()
        self.assertEqual(sites.fetch_marktplaats_items("fiets", location="Phoenix, AZ", http_client=c, _state=state), [])
        self.assertEqual(c.calls, [])
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "marktplaats_location_unresolved")

    def test_postcode_the_api_ignored_fails_instead_of_widening(self):
        # An unknown postcode silently turns into the whole country: every row has no distance.
        state = sites._new_state()
        items = sites.fetch_marktplaats_items("fiets", location="9999ZZ", http_client=_client([_row(2), _row(1)]), _state=state)
        self.assertEqual(items, [])
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "marktplaats_location_unresolved")

    def test_a_zero_metre_distance_counts_as_measured(self):
        state = sites._new_state()
        items = sites.fetch_marktplaats_items("fiets", location="1012AB", http_client=_client([_row(2, distance=0), _row(1)]), _state=state)
        self.assertTrue(state["ok"])
        self.assertEqual(len(items), 2)

    def test_no_result_in_a_valid_postcode_is_a_healthy_empty_poll(self):
        state = sites._new_state()
        self.assertEqual(sites.fetch_marktplaats_items("zzz", location="1012AB", http_client=_client([]), _state=state), [])
        self.assertTrue(state["ok"])


class MarktplaatsErrorStateTests(unittest.TestCase):
    def _fail(self, response=None, exc=None):
        def handler(req):
            if exc:
                raise exc
            return response
        state = sites._new_state()
        out = sites.fetch_marktplaats_items("iphone", http_client=MockHttpClient(handler), _state=state)
        return out, state

    def test_blocked_and_rate_limited_are_definitive(self):
        out, state = self._fail(FakeResponse(403, text="denied"))
        self.assertEqual((out, state["ok"], state["error"], state["status_code"]), ([], False, "marktplaats_blocked", 403))
        out, state = self._fail(FakeResponse(429, text="slow"))
        self.assertEqual((out, state["ok"], state["error"], state["status_code"]), ([], False, "marktplaats_rate_limited", 429))

    def test_server_error_and_redirect_fail_the_poll(self):
        out, state = self._fail(FakeResponse(503, text="down"))
        self.assertEqual((out, state["ok"], state["error"]), ([], False, "http_503"))
        out, state = self._fail(FakeResponse(302, text=""))
        self.assertEqual((out, state["ok"]), ([], False))

    def test_a_200_that_is_not_a_result_page_is_not_a_healthy_empty_poll(self):
        for body in (FakeResponse(200, text="<html>captcha</html>"), FakeResponse(200, json_data={"error": "x"}),
                     FakeResponse(200, json_data={"listings": None})):
            out, state = self._fail(body)
            self.assertEqual((out, state["ok"], state["error"]), ([], False, "marktplaats_unrecognized_response"))

    def test_network_exception_fails_the_poll(self):
        out, state = self._fail(exc=ConnectionError("boom"))
        self.assertEqual(out, [])
        self.assertFalse(state["ok"])

    def test_health_is_recorded_when_called_without_a_state(self):
        sites.reset_site_health("marktplaats")
        sites.fetch_marktplaats_items("x", http_client=_client([_row(1)]))
        self.assertEqual(sites.site_health_summary()["marktplaats"]["status"], "healthy")
        sites.fetch_marktplaats_items("x", http_client=MockHttpClient(lambda r: FakeResponse(403, text="no")))
        self.assertEqual(sites.site_health_summary()["marktplaats"]["status"], "degraded")
        sites.reset_site_health("marktplaats")


class MarktplaatsIntegrationTests(unittest.TestCase):
    def test_registered_as_a_free_dutch_marketplace(self):
        meta = sites.SITE_REGISTRY["marktplaats"]
        self.assertEqual((meta["name"], meta["regions"], meta["oss"], meta["available"]), ("Marktplaats", ["NL"], True, True))
        self.assertIn("marktplaats", {s["id"] for s in sites.list_sites("NL", oss_only=True) if s["in_region"]})
        self.assertIs(sites._ADAPTERS["marktplaats"], sites.fetch_marktplaats_items)

    def test_dispatcher_passes_the_location_and_prices(self):
        sites.reset_site_health("marktplaats")
        c = _client([_row(2, cents=10000, distance=2000), _row(1, cents=15000, distance=4000)])
        items = sites.fetch_site_items("marktplaats", "fiets", location="Utrecht, 10", min_price=50, max_price=200, http_client=c)
        self.assertEqual(len(items), 2)
        q = _query(c.calls[0])
        self.assertEqual((q["postcode"], q["distanceMeters"], q["attributeRanges[]"]), (["3511"], ["10000"], ["PriceCents:5000:20000"]))
        self.assertEqual(sites.site_health_summary()["marktplaats"]["status"], "healthy")
        sites.reset_site_health("marktplaats")

    def test_dispatcher_searches_the_whole_country_without_a_location(self):
        c = _client([_row(1)])
        sites.fetch_site_items("marktplaats", "fiets", http_client=c)
        self.assertNotIn("postcode", _query(c.calls[0]))
        sites.reset_site_health("marktplaats")

    def test_currency_and_country(self):
        self.assertEqual(fx.site_currency("marktplaats"), "EUR")
        self.assertEqual(fx.resolve_currency({"site": "marktplaats", "currency": "USD"}), "EUR")  # old 'USD' column default
        self.assertEqual(fx.listing_country({"site": "marktplaats", "domain": "www.marktplaats.nl"}), "NL")

    def test_native_price_filter_is_described(self):
        for attr in ("min_price", "max_price"):
            entry = detector.site_native_filters_for("marktplaats")[attr]
            self.assertEqual((entry["param"], entry["unit"]), ("attributeRanges[]", "cents"))


class MarktplaatsDutchJunkTests(unittest.TestCase):
    @staticmethod
    def _tags(text):
        folded = detector.fold(text)
        return [label for label, pattern in detector.JUNK_PATTERNS if pattern.search(folded)]

    def test_dutch_defect_wording_is_caught(self):
        self.assertIn("damaged", self._tags("iPhone 15 Pro - Beschadigde achterkant"))
        self.assertIn("damaged", self._tags("Gebarsten scherm"))
        self.assertIn("for_parts", self._tags("Laptop defect"))
        self.assertIn("for_parts", self._tags("Defecte dynamo"))
        self.assertIn("for_parts", self._tags("scherm kapot"))
        self.assertIn("for_parts", self._tags("Te koop voor reparatie"))
        self.assertIn("not_working", self._tags("Conditie: Niet werkend"))  # Marktplaats' own condition label

    def test_dutch_wording_that_says_nothing_is_wrong_is_not_flagged(self):
        for text in ("Zo goed als nieuw, geen defect", "zonder defecten, onbeschadigd", "niet beschadigd", "werkt perfect"):
            self.assertEqual(self._tags(text), [], text)

    def test_the_condition_label_reaches_the_scorer(self):
        watchlist = {"query": "dyson v11", "max_price": 300}
        broken = {"title": "Dyson V11", "description": "", "price": 150.0, "condition": "Niet werkend", "currency": "EUR"}
        result = detector.score_listing_stage1(broken, watchlist)
        self.assertTrue(result["hard_reject"])
        self.assertIn("junk:not_working", result["flags"])
        used = detector.score_listing_stage1({**broken, "condition": "Gebruikt"}, watchlist)
        self.assertFalse(used["hard_reject"])


if __name__ == "__main__":
    unittest.main()
