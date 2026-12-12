# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Facebook Marketplace stateless GraphQL path: template bootstrap, request recipe, parsing, fallbacks."""
from __future__ import annotations

import json
import unittest
from urllib.parse import parse_qs

from vinted_platform import fbm_bridge, sites
from vinted_platform.tests.test_sites_oss import FakeResponse, MockHttpClient

QID = "29067770479589887"
TEMPLATE = {
    "buyLocation": {"latitude": 33.4482, "longitude": -112.0777},
    "contextual_data": None,
    "count": 24,
    "cursor": None,
    "params": {
        "bqf": {"callsite": "COMMERCE_MKTPLACE_SEO_USERS", "query": "iphone"},
        "browse_request_params": {
            "commerce_search_and_rp_ctime_days": "20797;20796",
            "filter_location_latitude": 33.4482,
            "filter_location_longitude": -112.0777,
            "filter_price_lower_bound": 0,
            "filter_price_upper_bound": 214748364700,
            "filter_radius_km": 65,
            "commerce_search_sort_by": "CREATION_TIME_DESCEND",
        },
    },
    "savedSearchQuery": "iphone",
    "topicPageParams": {"location_id": "phoenix", "url": None},
}
PAGE = (
    '<html>..."expectedPreloaders":[{"preloaderID":"adp_Other","queryID":"111","variables":{"source":"X"},'
    '"queryName":"useCometLogInFormQuery"},{"preloaderID":"adp_Content","queryID":"%s","variables":%s,'
    '"queryName":"CometMarketplaceSearchContentContainerQuery"}]...</html>'
) % (QID, json.dumps(TEMPLATE))


def _listing(i, title="Sony A7 IV", amount="1450.00", formatted="$1,450", city="Phoenix"):
    return {"node": {"__typename": "MarketplaceFeedListingStoryObject", "listing": {
        "id": str(i),
        "marketplace_listing_title": title,
        "listing_price": {"formatted_amount": formatted, "amount_with_offset_in_currency": "145000", "amount": amount},
        "primary_listing_photo": {"image": {"uri": f"https://scontent.xx.fbcdn.net/{i}.jpg"}},
        "creation_time": 1796939214,
        "location": {"reverse_geocode": {"city": city, "state": "AZ"}},
    }}}


def _gql(edges):
    return json.dumps({"data": {"marketplace_search": {"feed_units": {"edges": edges}}}})


class FacebookStatelessTests(unittest.TestCase):
    def setUp(self):
        fbm_bridge.reset_facebook_gql_cache()

    def _client(self, post_handler):
        def handler(req):
            if req["method"] == "GET":
                return FakeResponse(200, text=PAGE)
            return post_handler(req)
        return MockHttpClient(handler)

    def test_template_extraction_picks_the_search_content_preloader(self):
        qid, variables = fbm_bridge.extract_facebook_gql_template(PAGE)
        self.assertEqual(qid, QID)
        self.assertEqual(variables["params"]["bqf"]["query"], "iphone")
        self.assertIsNone(fbm_bridge.extract_facebook_gql_template("<html>no preloaders</html>"))

    def test_request_recipe_overrides_only_search_keys_and_bootstrap_is_cached(self):
        client = self._client(lambda req: FakeResponse(200, text=_gql([_listing(1), _listing(2, title="Sony A7 III")])))
        kw = dict(location="dallas", min_price=100, max_price=1500, http_client=client)
        items = sites.fetch_facebook_items("sony a7 iv", **kw)
        items2 = sites.fetch_facebook_items("sony a7 iv", **kw)
        methods = [c["method"] for c in client.calls]
        self.assertEqual(methods, ["GET", "POST", "POST"])  # template learned once, shared by polls
        post = client.calls[1]
        self.assertEqual(post["url"], "https://www.facebook.com/api/graphql/")
        self.assertEqual(post["headers"]["content-type"], "application/x-www-form-urlencoded")
        form = {k: v[0] for k, v in parse_qs(post["content"].decode()).items()}
        self.assertEqual(form["doc_id"], QID)
        self.assertEqual(form["__a"], "1")
        self.assertEqual(form["__comet_req"], "15")
        self.assertLess(len(post["content"]), 1100)
        v = json.loads(form["variables"])
        brp = v["params"]["browse_request_params"]
        self.assertEqual(v["params"]["bqf"]["query"], "sony a7 iv")
        self.assertAlmostEqual(v["buyLocation"]["latitude"], 32.7767, places=3)
        self.assertEqual(brp["filter_price_lower_bound"], 10000)  # cents
        self.assertEqual(brp["filter_price_upper_bound"], 150000)
        self.assertIsNone(brp["commerce_search_and_rp_ctime_days"])
        self.assertEqual(brp["commerce_search_sort_by"], "CREATION_TIME_DESCEND")
        self.assertEqual(v["count"], 24)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "Sony A7 IV")
        self.assertEqual(items[0]["price"], 1450.0)
        self.assertEqual(items[0]["photo_url"], "https://scontent.xx.fbcdn.net/1.jpg")
        self.assertEqual(items[0]["url"], "https://www.facebook.com/marketplace/item/1/")
        self.assertEqual(len(items2), 2)

    def test_state_ok_and_empty_result_is_healthy(self):
        empty = _gql([{"node": {"__typename": "MarketplaceSearchFeedNoResults", "story_type": "NO_RESULTS"}}])
        client = self._client(lambda req: FakeResponse(200, text=empty))
        state = sites._new_state()
        items = sites.fetch_facebook_items("zzqxv", location="phoenix", http_client=client, _state=state)
        self.assertEqual(items, [])
        self.assertTrue(state["ok"])
        self.assertEqual(state["mode"], "graphql_stateless")

    def test_non_usd_currency_from_formatted_amount(self):
        client = self._client(lambda req: FakeResponse(200, text=_gql([_listing(7, formatted="£159", amount="159.00")])))
        items = sites.fetch_facebook_items("iphone", location="london", http_client=client)
        self.assertEqual(items[0]["currency"], "GBP")

    def test_stale_doc_id_refreshes_template_once_then_succeeds(self):
        posts = []

        def post(req):
            posts.append(req)
            if len(posts) == 1:
                return FakeResponse(200, text=json.dumps({"errors": [{"message": "Unknown doc_id"}]}))
            return FakeResponse(200, text=_gql([_listing(5)]))

        client = self._client(post)
        fbm_bridge.FACEBOOK_GQL_MIN_REFRESH_SEC, old = 0, fbm_bridge.FACEBOOK_GQL_MIN_REFRESH_SEC
        try:
            items = sites.fetch_facebook_items("iphone", location="phoenix", http_client=client)
        finally:
            fbm_bridge.FACEBOOK_GQL_MIN_REFRESH_SEC = old
        self.assertEqual([c["method"] for c in client.calls], ["GET", "POST", "GET", "POST"])
        self.assertEqual(len(items), 1)

    def test_post_failure_falls_back_to_ssr_and_error_page_is_unhealthy(self):
        anchor = '<a href="/marketplace/item/555666777/"><span>$180</span><span>Trek FX 2</span></a>'

        def handler(req):
            if req["method"] == "POST":
                return FakeResponse(500, text="boom")
            if "/api/graphql" in req["url"]:
                return FakeResponse(500, text="boom")
            return FakeResponse(200, text=PAGE + anchor)

        state = sites._new_state()
        items = sites.fetch_facebook_items("trek", location="phoenix", http_client=MockHttpClient(handler), _state=state)
        self.assertEqual([i["item_id"] for i in items], [555666777])
        self.assertTrue(state["ok"])

        # Everything fails or yields a page without listings: must not look healthy.
        fbm_bridge.reset_facebook_gql_cache()
        bad = MockHttpClient(lambda req: FakeResponse(200, text="<html>Log in to Facebook</html>"))
        state = sites._new_state()
        items = sites.fetch_facebook_items("trek", location="phoenix", http_client=bad, _state=state)
        self.assertEqual(items, [])
        self.assertFalse(state["ok"])
        self.assertIn("facebook", state["error"])

    def test_unresolved_location_skips_stateless_path(self):
        client = self._client(lambda req: FakeResponse(200, text=_gql([_listing(1)])))
        sites.fetch_facebook_items("iphone", location="85001", http_client=client)
        self.assertFalse(any("/api/graphql" in c["url"] for c in client.calls))

    def test_blocked_bootstrap_is_negative_cached(self):
        client = MockHttpClient(lambda req: FakeResponse(403, text="blocked"))
        for _ in range(2):
            sites.fetch_facebook_items("iphone", location="phoenix", http_client=client, _state=sites._new_state())
        gets = [c for c in client.calls if "/marketplace/phoenix/search/" in c["url"]]
        self.assertEqual(len(gets), 1)


if __name__ == "__main__":
    unittest.main()
