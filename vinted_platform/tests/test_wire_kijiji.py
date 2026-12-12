# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Kijiji small-request path: GraphQL recipe, parsing, organic-only/newest-first, fallbacks, error states."""
from __future__ import annotations

import json
import unittest
from urllib.parse import parse_qs, urlsplit

from vinted_platform import sites
from vinted_platform.tests.test_sites_oss import FakeResponse, MockHttpClient


def _row(i, title="iPhone 15", cents=52500, price_type="FIXED"):
    price = {"type": price_type}
    if cents is not None:
        price["amount"] = cents
    return {
        "id": str(i),
        "title": title,
        "url": f"https://www.kijiji.ca/v-cell-phone/calgary/iphone/{i}",
        "imageUrls": [f"https://media.kijiji.ca/api/v1/ca-prod-fsbo-ads/images/aa/{i}?rule=kijijica-200-jpg"],
        "price": price,
    }


def _gql(rows):
    return {"data": {"searchResultsPageByUrl": {"results": {"mainListings": rows}}}}


def _next_data_page(main_ids, top_ids=()):
    def listing(i, source):
        return {
            "__typename": "StandardListing", "id": str(i), "title": f"{source} {i}", "adSource": source,
            "url": f"https://www.kijiji.ca/v-x/y/{i}", "imageUrls": ["https://media.kijiji.ca/i.jpg"],
            "price": {"__typename": "AmountPrice", "type": "FIXED", "amount": 12300},
        }

    apollo = {}
    for i in top_ids:  # paid ads come first in the cache, as on the real page
        apollo[f"StandardListing:{i}"] = listing(i, "TOP_AD")
    for i in main_ids:
        apollo[f"StandardListing:{i}"] = listing(i, "ORGANIC")
    apollo["ROOT_QUERY"] = {"searchResultsPageByUrl:/b-canada/x/k0l0?sort=dateDesc": {"results": {
        "topListings": [{"__ref": f"StandardListing:{i}"} for i in top_ids],
        'mainListings({"pagination":{"limit":40,"offset":0}})': [{"__ref": f"StandardListing:{i}"} for i in main_ids],
    }}}
    data = {"props": {"pageProps": {"__APOLLO_STATE__": apollo}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


class KijijiWireTests(unittest.TestCase):
    def test_graphql_request_recipe_and_parsing(self):
        c = MockHttpClient(lambda req: FakeResponse(200, json_data=_gql([_row(30), _row(20, cents=None, price_type="CONTACT"), _row(10, "Mid", 40000)])))
        state = sites._new_state()
        items = sites.fetch_kijiji_items(
            "iPhone 15", location="toronto", min_price=300, max_price=600, per_page=24, http_client=c, _state=state,
        )
        self.assertEqual(len(c.calls), 1)
        call = c.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://www.kijiji.ca/anvil/api")
        self.assertEqual(call["headers"]["content-type"], "application/json")
        body = call["json"]
        variables = body["variables"]
        parts = urlsplit(variables["i"]["url"])
        self.assertEqual(parts.path, "/b-city-of-toronto/iphone-15/k0l1700273")
        q = parse_qs(parts.query)
        self.assertEqual(q["sort"], ["dateDesc"])
        self.assertEqual(q["price"], ["300__600"])
        self.assertEqual(variables["i"]["pagination"], {"limit": 24, "offset": 0})
        self.assertEqual(variables["p"], {"limit": 24, "offset": 0})
        self.assertIn("mainListings", body["query"])
        self.assertNotIn("topListings", body["query"])
        self.assertIn("description", body["query"])  # kept for detector junk/defect rules
        self.assertNotIn(" url ", body["query"])  # short adId URL derived when omitted
        self.assertTrue(state["ok"])
        self.assertEqual([i["item_id"] for i in items], [30, 20, 10])  # newest-first order preserved
        self.assertEqual(items[0]["price"], 525.0)  # cents -> dollars
        self.assertEqual(items[0]["currency"], "CAD")
        self.assertTrue(items[0]["photo_url"].startswith("https://media.kijiji.ca/"))
        self.assertEqual(items[0]["url"], "https://www.kijiji.ca/v-cell-phone/calgary/iphone/30")
        self.assertIsNone(items[1]["price"])  # "contact me" has no price

    def test_aliased_graphql_payload_derives_short_url_and_keeps_description(self):
        aliased = {"data": {"searchResultsPageByUrl": {"r": {"m": [{
            "i": "1747340372",
            "t": "iPhone 15 Pro",
            "d": "Clean IMEI, no cracks",
            "g": ["https://media.kijiji.ca/img1.jpg"],
            "p": {"k": "FIXED", "a": 65000},
        }]}}}}
        c = MockHttpClient(lambda req: FakeResponse(200, json_data=aliased))
        items = sites.fetch_kijiji_items("iphone 15", location="toronto", http_client=c)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["item_id"], 1747340372)
        self.assertEqual(items[0]["url"], "https://www.kijiji.ca/v-view-details.html?adId=1747340372")
        self.assertEqual(items[0]["description"], "Clean IMEI, no cracks")
        self.assertEqual(items[0]["price"], 650.0)
        self.assertEqual(items[0]["photo_url"], "https://media.kijiji.ca/img1.jpg")

    def test_one_sided_price_bounds_and_page_cap(self):
        c = MockHttpClient(lambda req: FakeResponse(200, json_data=_gql([])))
        sites.fetch_kijiji_items("dyson", max_price=300, per_page=96, http_client=c)
        sites.fetch_kijiji_items("dyson", min_price=200.5, http_client=c)
        first, second = (call["json"]["variables"] for call in c.calls)
        self.assertEqual(parse_qs(urlsplit(first["i"]["url"]).query)["price"], ["__300"])
        self.assertEqual(first["i"]["pagination"]["limit"], 40)
        self.assertEqual(parse_qs(urlsplit(second["i"]["url"]).query)["price"], ["200.5__"])

    def test_accents_fold_and_empty_query_sends_nothing(self):
        c = MockHttpClient(lambda req: FakeResponse(200, json_data=_gql([])))
        sites.fetch_kijiji_items("Café Crème", http_client=c)
        self.assertEqual(urlsplit(c.calls[0]["json"]["variables"]["i"]["url"]).path, "/b-canada/cafe-creme/k0l0")
        c2 = MockHttpClient(lambda req: FakeResponse(200, json_data=_gql([])))
        self.assertEqual(sites.fetch_kijiji_items("   ", http_client=c2), [])
        self.assertEqual(c2.calls, [])

    def test_uses_dedicated_browser_profile(self):
        seen = []
        orig = sites._client_for

        def spy(proxy_url="", browser=""):
            seen.append(browser)
            return MockHttpClient(lambda req: FakeResponse(200, json_data=_gql([_row(1)])))

        sites._client_for = spy
        try:
            sites.fetch_kijiji_items("iphone")
        finally:
            sites._client_for = orig
        self.assertEqual(seen, [sites._KIJIJI_BROWSER_PROFILE])
        self.assertEqual(sites._KIJIJI_BROWSER_PROFILE, "chrome157")

    def test_empty_result_page_is_healthy(self):
        c = MockHttpClient(lambda req: FakeResponse(200, json_data=_gql([])))
        state = sites._new_state()
        self.assertEqual(sites.fetch_kijiji_items("zzqxqx", http_client=c, _state=state), [])
        self.assertTrue(state["ok"])
        self.assertEqual(len(c.calls), 1)

    def test_graphql_errors_fall_back_to_html_newest_first_without_top_ads(self):
        page = _next_data_page(main_ids=[300, 200, 100], top_ids=[9, 8])

        def handler(req):
            if req["method"] == "POST":
                return FakeResponse(200, json_data={"errors": [{"message": "Invalid variable value."}]})
            return FakeResponse(200, text=page)

        c = MockHttpClient(handler)
        state = sites._new_state()
        items = sites.fetch_kijiji_items("iphone", http_client=c, _state=state)
        self.assertEqual([x["method"] for x in c.calls], ["POST", "GET"])
        self.assertIn("sort=dateDesc", c.calls[1]["url"])
        self.assertTrue(state["ok"])
        self.assertEqual([i["item_id"] for i in items], [300, 200, 100])
        self.assertEqual(items[0]["price"], 123.0)

    def test_html_fallback_skips_top_ads_without_search_page_key(self):
        apollo = {
            "StandardListing:5": {"__typename": "StandardListing", "id": "5", "title": "Top", "adSource": "TOP_AD",
                                   "url": "https://www.kijiji.ca/v-x/y/5", "price": {"type": "FIXED", "amount": 100}},
            "StandardListing:6": {"__typename": "StandardListing", "id": "6", "title": "Organic", "adSource": "ORGANIC",
                                   "url": "https://www.kijiji.ca/v-x/y/6", "price": {"type": "FIXED", "amount": 100}},
        }
        html = '<script id="__NEXT_DATA__" type="application/json">%s</script>' % json.dumps(
            {"props": {"pageProps": {"__APOLLO_STATE__": apollo}}})
        self.assertEqual([i["item_id"] for i in sites._kijiji_parse_next_data(html)], [6])

    def test_http_error_and_block_pages_are_not_healthy(self):
        # GraphQL 403 + HTML 403
        c = MockHttpClient(lambda req: FakeResponse(403, text="blocked"))
        state = sites._new_state()
        self.assertEqual(sites.fetch_kijiji_items("iphone", http_client=c, _state=state), [])
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "http_403")
        # GraphQL ok-looking but HTML fallback returns a 200 interstitial without results data
        def handler(req):
            if req["method"] == "POST":
                return FakeResponse(200, text="<html>captcha</html>")
            return FakeResponse(200, text="<html><body>Please verify you are human</body></html>")

        state = sites._new_state()
        self.assertEqual(sites.fetch_kijiji_items("iphone", http_client=MockHttpClient(handler), _state=state), [])
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "kijiji_no_results_page")

    def test_rate_limit_stops_without_fallback_request(self):
        c = MockHttpClient(lambda req: FakeResponse(429, text="slow down"))
        state = sites._new_state()
        self.assertEqual(sites.fetch_kijiji_items("iphone", http_client=c, _state=state), [])
        self.assertEqual(len(c.calls), 1)
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "http_429")
        self.assertEqual(state["status_code"], 429)

    def test_network_exception_in_both_paths_sets_error(self):
        class Boom:
            def request(self, *a, **k):
                raise ConnectionError("down")

            get = post = request

        state = sites._new_state()
        self.assertEqual(sites.fetch_kijiji_items("iphone", http_client=Boom(), _state=state), [])
        self.assertFalse(state["ok"])
        self.assertIn("ConnectionError", state["error"])

    def test_price_parsing(self):
        self.assertEqual(sites._kijiji_price({"type": "FIXED", "amount": 4000}), 40.0)
        self.assertEqual(sites._kijiji_price({"type": "FIXED", "amount": 50}), 0.5)
        self.assertIsNone(sites._kijiji_price({"type": "CONTACT"}))
        self.assertEqual(sites._kijiji_price({"type": "FREE"}), 0.0)


if __name__ == "__main__":
    unittest.main()
