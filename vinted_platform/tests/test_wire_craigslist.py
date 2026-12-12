# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Offline tests for the Craigslist JSON-API (search/full) poll path and its HTML fallback."""
from __future__ import annotations

import json
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from vinted_platform import sites
from vinted_platform.tests.test_sites_oss import FakeResponse, MockHttpClient

AREAS = [
    {"AreaID": 18, "Hostname": "phoenix", "Country": "US"},
    {"AreaID": 25, "Hostname": "toronto", "Country": "CA"},
]

HTML_PAGE = (
    '<script type="application/ld+json" id="ld_searchpage_data">{}</script>'
    '<ol class="cl-static-search-results">'
    '<li class="cl-static-search-result" title="x"><a href="https://www.craigslist.org/view/d/phoenix-civic/abc123XYZ">'
    '<div class="title">Honda Civic</div><div class="details"><div class="price">$900</div></div></a></li></ol>'
)


def row(posting_delta, posted_delta, price, title, slug, code, images=(), price_text=None):
    out = [posting_delta, posted_delta, 153, price, "1:1~33.4~-112.0", "0qu0t2", [13, code]]
    if images:
        out.append([4, *images])
    out.append([6, slug])
    if price_text:
        out.append([10, price_text])
    out.append(title)
    return out


def sapi_payload(rows, params, *, url="phoenix.craigslist.org", total=None):
    return {
        "apiVersion": 8, "errors": [],
        "data": {
            "items": rows, "params": params, "location": {"url": url, "areaId": 18},
            "totalResultCount": len(rows) if total is None else total,
            "decode": {"minPostingId": 1000, "minPostedDate": 1000} if rows else 0,
        },
    }


ROWS = [
    row(5, 90, 590, "iPhone 15 Pro", "phoenix-iphone-15-pro", "hffmykzq3SZVsGSJ9Db41u",
        images=("3:00F0F_7JdFtnhECgj_0qu0t2", "3:00H0H_1y4HiLcXyNv_0Ao0t2"), price_text="$590"),
    row(4, 80, -1, "Wanted iPhone", "phoenix-wanted-iphone", "b1opMgKjL98eRqD7WQC9ML"),
]


def make_client(*, sapi=None, sapi_status=200, html=HTML_PAGE, areas=AREAS, areas_status=200):
    def handler(req):
        url = req["url"]
        if url.startswith(sites._CRAIGSLIST_AREAS_URL):
            return FakeResponse(areas_status, json_data=areas)
        if url.startswith(sites._CRAIGSLIST_SAPI_URL):
            payload = sapi(req) if callable(sapi) else sapi
            return FakeResponse(sapi_status, json_data=payload, headers={"cache-control": "public, max-age=900"})
        return FakeResponse(200, text=html)
    return MockHttpClient(handler)


def sapi_calls(client):
    return [c for c in client.calls if c["url"].startswith(sites._CRAIGSLIST_SAPI_URL)]


class CraigslistWireTests(unittest.TestCase):
    def setUp(self):
        sites.reset_craigslist_cache()

    def tearDown(self):
        sites.reset_craigslist_cache()

    def test_json_api_request_and_normalized_items(self):
        client = make_client(sapi=sapi_payload(ROWS, {"query": "iphone", "sort": "date", "postedToday": "1"}))
        state = sites._new_state()
        items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client, _state=state)
        self.assertTrue(state["ok"])
        self.assertEqual(state["status_code"], 200)
        call = sapi_calls(client)[0]
        qs = parse_qs(urlsplit(call["url"]).query)
        self.assertEqual(qs["batch"], ["18-0-360-0-0"])
        self.assertEqual(qs["searchPath"], ["sss"])
        self.assertEqual(qs["query"], ["iphone"])
        self.assertEqual(qs["sort"], ["date"])
        self.assertEqual(qs["postedToday"], ["1"])
        self.assertEqual(qs["cc"], ["US"])
        self.assertNotIn("purveyor", qs)
        self.assertEqual(call["headers"]["origin"], "https://phoenix.craigslist.org")
        # only the Areas lookup and the one JSON call: no HTML page
        self.assertEqual(len(client.calls), 2)
        self.assertEqual([i["title"] for i in items], ["iPhone 15 Pro", "Wanted iPhone"])
        first = items[0]
        self.assertEqual(first["url"], "https://www.craigslist.org/view/d/phoenix-iphone-15-pro/hffmykzq3SZVsGSJ9Db41u")
        self.assertEqual(first["item_id"], sites._item_id({}, first["url"]))
        self.assertEqual(first["price"], 590.0)
        self.assertEqual(first["currency"], "USD")
        self.assertEqual(first["photo_url"], "https://images.craigslist.org/00F0F_7JdFtnhECgj_0qu0t2_600x450.jpg")
        self.assertEqual(first["site"], "craigslist")
        self.assertEqual(first["domain"], "phoenix.craigslist.org")
        self.assertIsNone(items[1]["price"])
        self.assertEqual(items[1]["photo_url"], "")

    def test_filters_are_sent_exactly_and_owner_cars_use_cto(self):
        params = {"query": "honda civic car", "sort": "date", "postedToday": "1", "purveyor": "owner",
                  "min_price": "1000", "max_price": "9500.5"}
        client = make_client(sapi=sapi_payload(ROWS, params))
        state = sites._new_state()
        items = sites.fetch_craigslist_items("honda civic car", location="phoenix", min_price=1000, max_price=9500.5,
                                             http_client=client, _state=state)
        self.assertEqual(len(items), 2)
        qs = parse_qs(urlsplit(sapi_calls(client)[0]["url"]).query)
        self.assertEqual(qs["searchPath"], ["cto"])
        self.assertEqual(qs["purveyor"], ["owner"])
        self.assertEqual(qs["min_price"], ["1000"])
        self.assertEqual(qs["max_price"], ["9500.5"])
        self.assertEqual(qs["query"], ["honda civic car"])
        # parameters are in sorted order so identical searches share the site's cached object
        keys = [kv.split("=")[0] for kv in urlsplit(sapi_calls(client)[0]["url"]).query.split("&")]
        self.assertEqual(keys, sorted(keys))

    def test_canadian_city_uses_its_country_and_currency(self):
        client = make_client(sapi=sapi_payload(ROWS, {"query": "bike", "sort": "date", "postedToday": "1"},
                                               url="toronto.craigslist.org"))
        items = sites.fetch_craigslist_items("bike", location="toronto", http_client=client)
        qs = parse_qs(urlsplit(sapi_calls(client)[0]["url"]).query)
        self.assertEqual(qs["batch"], ["25-0-360-0-0"])
        self.assertEqual(qs["cc"], ["CA"])
        self.assertEqual(items[0]["currency"], "CAD")

    def test_new_posts_filter_can_be_disabled(self):
        client = make_client(sapi=sapi_payload(ROWS, {"query": "iphone", "sort": "date"}))
        with mock.patch.object(sites, "CRAIGSLIST_NEW_POSTS_ONLY", False):
            items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        self.assertEqual(len(items), 2)
        self.assertNotIn("postedToday", parse_qs(urlsplit(sapi_calls(client)[0]["url"]).query))

    def test_repeat_poll_inside_cache_window_makes_no_request(self):
        client = make_client(sapi=sapi_payload(ROWS, {"query": "iphone", "sort": "date", "postedToday": "1"}))
        a = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        n_calls = len(client.calls)
        state = sites._new_state()
        b = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client, _state=state)
        self.assertEqual(len(client.calls), n_calls)
        self.assertEqual(a, b)
        self.assertTrue(state["ok"])
        b[0]["title"] = "mutated"  # callers cannot corrupt the cache
        self.assertEqual(sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)[0]["title"],
                         "iPhone 15 Pro")
        # a different exact search is a different request
        sites.fetch_craigslist_items("ipad", location="phoenix", http_client=client)
        self.assertEqual(len(sapi_calls(client)), 2)
        # after the window the site is asked again
        with mock.patch.object(sites.time, "time", return_value=__import__("time").time() + 901):
            sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        self.assertEqual(len(sapi_calls(client)), 3)

    def test_areas_list_is_fetched_once(self):
        client = make_client(sapi=sapi_payload(ROWS, {"query": "iphone", "sort": "date", "postedToday": "1"}))
        sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        sites.fetch_craigslist_items("ipad", location="phoenix", http_client=client)
        areas_calls = [c for c in client.calls if c["url"].startswith(sites._CRAIGSLIST_AREAS_URL)]
        self.assertEqual(len(areas_calls), 1)

    def test_empty_search_is_a_healthy_empty_poll(self):
        client = make_client(sapi=sapi_payload([], {"query": "zzqx", "sort": "date", "postedToday": "1"}))
        state = sites._new_state()
        self.assertEqual(sites.fetch_craigslist_items("zzqx", location="phoenix", http_client=client, _state=state), [])
        self.assertTrue(state["ok"])
        self.assertEqual(len(client.calls), 2)

    def test_params_not_echoed_falls_back_to_html(self):
        # the API answered a different (broadened) search: never return it as the user's search
        client = make_client(sapi=sapi_payload(ROWS, {"sort": "date"}))
        state = sites._new_state()
        items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client, _state=state)
        self.assertEqual([i["title"] for i in items], ["Honda Civic"])
        self.assertIn("/search/sss", urlsplit(client.calls[-1]["url"]).path)
        self.assertTrue(state["ok"])

    def test_other_city_in_answer_falls_back_to_html(self):
        client = make_client(sapi=sapi_payload(ROWS, {"query": "iphone", "sort": "date", "postedToday": "1"},
                                               url="sfbay.craigslist.org"))
        items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        self.assertEqual([i["title"] for i in items], ["Honda Civic"])

    def test_api_http_error_falls_back_to_html(self):
        client = make_client(sapi={"error": "url is unsupported"}, sapi_status=400)
        items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        self.assertEqual([i["title"] for i in items], ["Honda Civic"])
        self.assertEqual(len(sapi_calls(client)), 1)

    def test_rate_limit_is_reported_and_not_retried_on_html(self):
        for status, error in ((429, "craigslist_rate_limited"), (403, "craigslist_blocked")):
            sites.reset_craigslist_cache()
            client = make_client(sapi={"x": 1}, sapi_status=status)
            state = sites._new_state()
            items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client, _state=state)
            self.assertEqual(items, [])
            self.assertFalse(state["ok"])
            self.assertEqual(state["status_code"], status)
            self.assertEqual(state["error"], error)
            self.assertEqual(len(client.calls), 2)  # Areas + one refused API call; no HTML retry

    def test_failed_calls_are_not_cached(self):
        client = make_client(sapi={"error": "x"}, sapi_status=400)
        sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        self.assertEqual(len(sapi_calls(client)), 2)

    def test_unknown_city_or_areas_failure_uses_html(self):
        client = make_client(sapi=sapi_payload(ROWS, {}), areas=AREAS)
        items = sites.fetch_craigslist_items("iphone", location="nowhereville", http_client=client)
        self.assertEqual([i["title"] for i in items], ["Honda Civic"])
        self.assertEqual(sapi_calls(client), [])
        sites.reset_craigslist_cache()
        client = make_client(sapi=sapi_payload(ROWS, {}), areas_status=500)
        items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client)
        self.assertEqual([i["title"] for i in items], ["Honda Civic"])
        # a failed Areas fetch is not retried on every poll
        sites.fetch_craigslist_items("ipad", location="phoenix", http_client=client)
        self.assertEqual(len([c for c in client.calls if c["url"].startswith(sites._CRAIGSLIST_AREAS_URL)]), 1)

    def test_html_block_page_is_an_error_not_an_empty_search(self):
        client = make_client(sapi={"x": 1}, sapi_status=500, html="<html><body>Just a moment...</body></html>")
        state = sites._new_state()
        items = sites.fetch_craigslist_items("iphone", location="phoenix", http_client=client, _state=state)
        self.assertEqual(items, [])
        self.assertFalse(state["ok"])
        self.assertEqual(state["error"], "craigslist_unrecognized_page")

    def test_returns_all_rows_up_to_cap_even_with_small_per_page(self):
        rows = [row(i, 100 - i, 10 + i, f"Phone {i}", f"phoenix-phone-{i}", f"code{i:04d}") for i in range(1, 51)]
        client = make_client(sapi=sapi_payload(rows, {"query": "phone", "sort": "date", "postedToday": "1"}))
        items = sites.fetch_craigslist_items("phone", location="phoenix", per_page=24, http_client=client)
        self.assertEqual(len(items), 50)

    def test_fetch_site_items_records_health(self):
        client = make_client(sapi=sapi_payload(ROWS, {"query": "iphone", "sort": "date", "postedToday": "1"}))
        items = sites.fetch_site_items("craigslist", "iphone", location="phoenix", http_client=client)
        self.assertEqual(len(items), 2)


if __name__ == "__main__":
    unittest.main()
