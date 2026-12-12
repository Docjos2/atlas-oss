# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from vinted_platform import sites


class SharedSearchTests(TestCase):
    def test_concurrent_searches(self):
        entered, release, joined = Event(), Event(), Event()
        calls = []

        class ObservedFuture(Future):
            def result(self, timeout=None):
                joined.set()
                return super().result(timeout=3)

        @sites._share_concurrent_searches
        def fetch(site, query, *, cookies=None, browser_runner=None, http_client=None, location=""):
            calls.append(location)
            if not location and cookies is None:
                entered.set()
                self.assertTrue(release.wait(3))
            return [{"photos": ["one"]}]

        with patch.object(sites, "Future", ObservedFuture), ThreadPoolExecutor(2) as pool:
            first = pool.submit(fetch, "facebook", "desk")
            try:
                self.assertTrue(entered.wait(3))
                second = pool.submit(fetch, site="facebook", query="desk", location="")
                self.assertTrue(joined.wait(3))
                fetch("facebook", "desk", location="Tucson")
                fetch("facebook", "desk", cookies={})
                self.assertEqual(calls, ["", "Tucson", ""])
            finally:
                release.set()
            first.result()[0]["photos"].clear()
            self.assertEqual(second.result()[0]["photos"], ["one"])
        fetch("facebook", "desk")
        self.assertEqual(len(calls), 4)

    def test_failure_does_not_poison_next_poll(self):
        attempts = iter([False, True])

        @sites._share_concurrent_searches
        def fetch(site, query, *, cookies=None, browser_runner=None, http_client=None):
            if not next(attempts):
                raise RuntimeError("offline")
            return []

        with self.assertRaises(RuntimeError):
            fetch("facebook", "desk")
        self.assertEqual(fetch("facebook", "desk"), [])
