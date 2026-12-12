# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Offline tests for the OfferUp adapter: GetModularFeed GraphQL primary, SSR page fallback, honest failures."""
from __future__ import annotations

import json
import unittest
from urllib.parse import parse_qs, unquote, urlsplit

from vinted_platform import sites
from vinted_platform.tests.test_sites_oss import FakeResponse, MockHttpClient

AD_TYPES = ("ModularFeedTileSellerAd", "ModularFeedTileGoogleDisplayAd")


def _listing(listing_id, title, price, image="https://images.offerup.com/a.jpg", condition=None, place="Phoenix, AZ"):
    return {
        "listingId": listing_id,
        "conditionText": condition,
        "image": {"url": image} if image else None,
        "locationName": place,
        "price": price,
        "title": title,
    }


def _feed_payload(*tiles):
    return {"data": {"modularFeed": {"looseTiles": list(tiles)}}}


def _tile(listing, typename=None):
    tile = {"listing": listing}
    if typename:
        tile["__typename"] = typename
    return tile


GOOD_PAYLOAD = _feed_payload(
    {},  # google display ad: bare object (does not match the inline fragment)
    _tile(_listing("22209fe5-2872-3717-9575-0bbbaf1a8cfe", "iPhone 16 locked", "150")),
    _tile(_listing("22209aaa-0000-3717-9575-0bbbaf1a8cff", "iPhone 15 Pro", "260.00", condition="Used - Good")),
    _tile(_listing("99ca02b7-7c8b-31e2-ae1b-de3338548c56", "Sponsored iPhone", "10"), "ModularFeedTileSellerAd"),
    _tile(_listing("aaaaaaaa-7c8b-31e2-ae1b-de3338548c56", "No image", "5", image=None)),
)


def _page_html(tiles):
    next_data = {"props": {"pageProps": {"searchFeedResponse": {"looseTiles": tiles}}}}
    return f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></body></html>'


PAGE_TILES = [
    {"__typename": "ModularFeedTileGoogleDisplayAd", "tileId": "x", "googleDisplayAd": {}},
    {"__typename": "ModularFeedTileListing", "tileId": "t1",
     "listing": _listing("11111111-2872-3717-9575-0bbbaf1a8cfe", "MacBook Air", "700")},
    {"__typename": "ModularFeedTileSellerAd", "tileId": "t2",
     "listing": _listing("22222222-2872-3717-9575-0bbbaf1a8cfe", "Promoted MacBook", "650")},
    {"__typename": "ModularFeedTileListing", "tileId": "t3",
     "listing": _listing("33333333-2872-3717-9575-0bbbaf1a8cfe", "MacBook Pro", "900")},
]


def _is_geocode(req):
    return bool(req["json"]) and req["json"].get("operationName") == "GeocodeLocation"


def _params(req):
    return {p["key"]: p["value"] for p in req["json"]["variables"]["searchParams"]}


class OfferupWireTests(unittest.TestCase):
    def setUp(self):
        sites.reset_site_health()
        sites.reset_offerup_geocode_cache()

    def test_graphql_request_shape_and_parsing(self):
        client = MockHttpClient(lambda req: FakeResponse(200, json_data=GOOD_PAYLOAD))
        state = sites._new_state()
        items = sites.fetch_offerup_items(
            "iphone 15 pro", location="phoenix", min_price=1, max_price=499.5, per_page=24,
            http_client=client, _state=state,
        )
        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://offerup.com/api/graphql")
        # The WAF 403s POSTs without this header (the cause of the old "Access blocked" page).
        self.assertEqual(call["headers"].get("x-ou-operation-name"), "GetModularFeed")
        self.assertNotIn("cookie", {k.lower() for k in call["headers"]})
        body = call["json"]
        self.assertEqual(body["operationName"], "GetModularFeed")
        self.assertIn("modularFeed(params:$searchParams)", body["query"])
        self.assertNotIn("persistedQuery", json.dumps(body))
        params = _params(call)
        self.assertEqual(params["q"], "iphone 15 pro")
        self.assertEqual(params["sort"], "-posted")
        self.assertEqual(params["PRICE_MIN"], "1")
        self.assertEqual(params["PRICE_MAX"], "499.5")
        self.assertIn("lat", params)
        self.assertIn("lon", params)
        self.assertNotIn("zipCode", params)

        self.assertTrue(state["ok"])
        self.assertEqual(state["error"], "")
        # ad tiles skipped, order kept, listing without an image still returned
        self.assertEqual([i["title"] for i in items], ["iPhone 16 locked", "iPhone 15 Pro", "No image"])
        first = items[0]
        self.assertEqual(first["site"], "offerup")
        self.assertEqual(first["price"], 150.0)
        self.assertEqual(first["currency"], "USD")
        self.assertEqual(first["url"], "https://offerup.com/item/detail/22209fe5-2872-3717-9575-0bbbaf1a8cfe/")
        self.assertEqual(first["photo_url"], "https://images.offerup.com/a.jpg")
        self.assertEqual(items[1]["price"], 260.0)
        self.assertEqual(items[1]["condition"], "Used - Good")
        self.assertEqual(items[2]["photo_url"], "")
        # uuids sharing a leading digit run must not collide
        self.assertEqual(len({i["item_id"] for i in items}), 3)

    def test_aliased_graphql_tile_parsing(self):
        aliased = _feed_payload({}, {"l": {
            "i": "45ee0166-0fbb-3622-a517-eed60f9a759c",
            "t": "iPhone 13 mini",
            "p": "289",
            "c": "Used - Good",
            "m": {"u": "https://images.offerup.com/mini.jpg"},
        }})
        client = MockHttpClient(lambda req: FakeResponse(200, json_data=aliased))
        items = sites.fetch_offerup_items("iphone 13", location="phoenix", http_client=client)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "iPhone 13 mini")
        self.assertEqual(items[0]["price"], 289.0)
        self.assertEqual(items[0]["condition"], "Used - Good")
        self.assertEqual(items[0]["photo_url"], "https://images.offerup.com/mini.jpg")

    def test_price_filter_applied_client_side_too(self):
        payload = _feed_payload(
            _tile(_listing("a0000000-0000-0000-0000-000000000001", "cheap", "20")),
            _tile(_listing("a0000000-0000-0000-0000-000000000002", "ok", "200")),
            _tile(_listing("a0000000-0000-0000-0000-000000000003", "dear", "900")),
        )
        client = MockHttpClient(lambda req: FakeResponse(200, json_data=payload))
        items = sites.fetch_offerup_items("x", location="phoenix", min_price=100, max_price=500, http_client=client)
        self.assertEqual([i["title"] for i in items], ["ok"])

    def test_zip_is_geocoded_once_then_cached(self):
        def handler(req):
            if _is_geocode(req):
                return FakeResponse(200, json_data={"data": {"geocodeLocation": {"location": {
                    "latitude": 40.7528367, "longitude": -73.99616139999999}}}})
            return FakeResponse(200, json_data=GOOD_PAYLOAD)

        client = MockHttpClient(handler)
        sites.fetch_offerup_items("iphone", location="10001", http_client=client)
        self.assertEqual(len(client.calls), 2)
        geo, feed = client.calls
        self.assertEqual(geo["json"]["variables"], {"input": {"zipcode": "10001"}})
        self.assertEqual(geo["headers"].get("x-ou-operation-name"), "GeocodeLocation")
        params = _params(feed)
        self.assertEqual(params["lat"], "40.752837")
        self.assertEqual(params["lon"], "-73.996161")

        sites.fetch_offerup_items("ipad", zip_code="10001", http_client=client)
        self.assertEqual(len(client.calls), 3)  # feed only: coordinates came from the process-wide cache
        self.assertFalse(_is_geocode(client.calls[2]))

    def test_known_city_and_explicit_coords_skip_geocoding(self):
        client = MockHttpClient(lambda req: FakeResponse(200, json_data=GOOD_PAYLOAD))
        sites.fetch_offerup_items("iphone", location="phoenix", http_client=client)
        sites.fetch_offerup_items("iphone", lat=33.5, lng=-112.1, http_client=client)
        self.assertEqual(len(client.calls), 2)
        self.assertFalse(any(_is_geocode(c) for c in client.calls))
        self.assertEqual(_params(client.calls[1])["lat"], "33.5")

    def test_no_location_sends_none_and_uses_site_default(self):
        client = MockHttpClient(lambda req: FakeResponse(200, json_data=GOOD_PAYLOAD))
        sites.fetch_offerup_items("iphone", http_client=client)
        self.assertEqual(len(client.calls), 1)
        self.assertNotIn("lat", _params(client.calls[0]))

    def test_unresolvable_location_fails_honestly_without_searching(self):
        client = MockHttpClient(lambda req: FakeResponse(200, json_data={"data": {"geocodeLocation": {"location": None}}}))
        state = sites._new_state()
        items = sites.fetch_offerup_items("iphone", location="00000", http_client=client, _state=state)
        self.assertEqual(items, [])
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "offerup_location_unresolved")
        self.assertEqual(len(client.calls), 1)  # only the geocode; never a wrong-area search

    def test_blocked_graphql_falls_back_to_ssr_page_with_location_cookie(self):
        def handler(req):
            if req["method"] == "POST":
                return FakeResponse(403, text="<html><title>Access blocked | OfferUp</title></html>")
            return FakeResponse(200, text=_page_html(PAGE_TILES))

        client = MockHttpClient(handler)
        state = sites._new_state()
        items = sites.fetch_offerup_items("macbook", location="phoenix", max_price=1000, http_client=client, _state=state)
        self.assertEqual([c["method"] for c in client.calls], ["POST", "GET"])
        get = client.calls[1]
        parts = urlsplit(get["url"])
        self.assertEqual(parts.path, "/search")
        qs = parse_qs(parts.query)
        self.assertEqual(qs["q"], ["macbook"])
        self.assertEqual(qs["sort"], ["-posted"])
        self.assertEqual(qs["PRICE_MAX"], ["1000"])
        cookie = get["headers"]["cookie"]
        self.assertTrue(cookie.startswith("ou.location="))
        loc = json.loads(unquote(cookie.split("=", 1)[1]))
        self.assertIn("latitude", loc)
        self.assertIn("longitude", loc)
        self.assertTrue(state["ok"])
        self.assertEqual([i["title"] for i in items], ["MacBook Air", "MacBook Pro"])  # seller ad skipped

    def test_graphql_error_payload_falls_back(self):
        def handler(req):
            if req["method"] == "POST":
                return FakeResponse(200, json_data={"errors": [{"message": "boom"}], "data": None})
            return FakeResponse(200, text=_page_html(PAGE_TILES))

        client = MockHttpClient(handler)
        items = sites.fetch_offerup_items("macbook", location="phoenix", http_client=client)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(items), 2)

    def test_empty_result_is_healthy_zero(self):
        client = MockHttpClient(lambda req: FakeResponse(200, json_data=_feed_payload({}, {})))
        state = sites._new_state()
        items = sites.fetch_offerup_items("zzzzqqqq", location="phoenix", http_client=client, _state=state)
        self.assertEqual(items, [])
        self.assertTrue(state["ok"])
        self.assertEqual(len(client.calls), 1)

    def test_everything_blocked_is_a_failed_poll(self):
        client = MockHttpClient(lambda req: FakeResponse(403, text="<html>Access blocked | OfferUp</html>"))
        state = sites._new_state()
        items = sites.fetch_offerup_items("iphone", location="phoenix", http_client=client, _state=state)
        self.assertEqual(items, [])
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "offerup_blocked")
        self.assertEqual(state["status_code"], 403)

    def test_page_without_feed_is_a_failed_poll_not_a_healthy_zero(self):
        def handler(req):
            if req["method"] == "POST":
                return FakeResponse(500, text="oops")
            return FakeResponse(200, text="<html><body>Something changed</body></html>")

        client = MockHttpClient(handler)
        state = sites._new_state()
        items = sites.fetch_offerup_items("iphone", location="phoenix", http_client=client, _state=state)
        self.assertEqual(items, [])
        self.assertFalse(state["ok"])
        self.assertTrue(state["error"].startswith("offerup_parse_failed"))

    def test_redirect_page_is_a_failed_poll(self):
        def handler(req):
            if req["method"] == "POST":
                return FakeResponse(403, text="blocked")
            return FakeResponse(302, text="")

        state = sites._new_state()
        items = sites.fetch_offerup_items("iphone", location="phoenix", http_client=MockHttpClient(handler), _state=state)
        self.assertEqual(items, [])
        self.assertFalse(state["ok"])

    def test_fetch_site_items_records_health_and_trips_circuit(self):
        good = MockHttpClient(lambda req: FakeResponse(200, json_data=GOOD_PAYLOAD))
        self.assertEqual(len(sites.fetch_site_items("offerup", "iphone", http_client=good)), 3)
        blocked = MockHttpClient(lambda req: FakeResponse(403, text="Access blocked"))
        for _ in range(sites.CIRCUIT_ERROR_THRESHOLD):
            sites.fetch_site_items("offerup", "iphone", http_client=blocked)
        self.assertTrue(sites.is_site_circuit_open("offerup"))

    def test_uses_dedicated_browser_profile(self):
        seen = []
        orig = sites._http_request

        def spy(method, url, **kw):
            seen.append(kw.get("browser"))
            return FakeResponse(200, json_data=GOOD_PAYLOAD)

        sites._http_request = spy
        try:
            sites.fetch_offerup_items("iphone", location="phoenix")
        finally:
            sites._http_request = orig
        self.assertEqual(seen, [sites.OFFERUP_BROWSER_PROFILE])


if __name__ == "__main__":
    unittest.main()
