# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""The app boots from a clean checkout and serves what the free build promises."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

os.environ.setdefault("ATLAS_FX_FETCH", "0")
os.environ.setdefault("VINTED_MODE", "selfhost")

FREE_SITES = {"facebook", "vinted", "wallapop", "craigslist", "offerup", "mercari", "kijiji", "marktplaats"}
# Parts of the hosted service that are not in this repository.
HOSTED_ONLY_MODULES = ("billing", "atlas_ai_gateway", "autobuy", "buyer")
HOSTED_ONLY_ROUTES = (
    ("POST", "/api/deals/deal_1/buy"),
    ("POST", "/api/deals/deal_1/hold"),
    ("POST", "/api/webhooks/stripe"),
    ("GET", "/api/billing/status"),
)


class AppBootTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from starlette.testclient import TestClient

        from vinted_platform import app as atlas_app

        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.app = atlas_app.create_app(db_path=Path(cls.tmp.name) / "test.db", mode="selfhost", start_background=False)
        cls.client_cm = TestClient(cls.app)
        cls.client = cls.client_cm.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client_cm.__exit__(None, None, None)
        cls.tmp.cleanup()

    def test_health_reports_the_version(self) -> None:
        from vinted_platform import __version__

        data = self.client.get("/api/health").json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["db_ok"])
        self.assertEqual(data["mode"], "selfhost")
        self.assertEqual(data["version"], __version__)

    def test_version_has_one_source(self) -> None:
        from vinted_platform import __version__

        self.assertRegex(__version__, r"^\d+\.\d+\.\d+")
        pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], __version__)

    def test_ui_is_served(self) -> None:
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("<html", page.text.lower())
        for asset in ("/static/app.js", "/static/styles.css", "/manifest.webmanifest"):
            self.assertEqual(self.client.get(asset).status_code, 200, asset)

    def test_exactly_the_eight_free_marketplaces(self) -> None:
        sites = {s["id"] for s in self.client.get("/api/sites").json()["sites"]}
        self.assertEqual(sites, FREE_SITES)

    def test_source_link_points_at_this_repository(self) -> None:
        from vinted_platform import config

        pkg = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        repo = pkg["repository"]["url"]
        self.assertRegex(repo, r"^https://github\.com/[\w.-]+/[\w.-]+$")
        if not os.environ.get("ATLAS_SOURCE_URL"):
            self.assertEqual(config.ATLAS_SOURCE_URL, repo)
        me = self.client.get("/api/me").json()
        self.assertEqual(me.get("source_url"), config.ATLAS_SOURCE_URL)
        self.assertTrue(me["source_url"].startswith("https://"), "AGPL section 13: the app must link to its source")

    def test_no_login_in_the_free_build(self) -> None:
        self.assertEqual(self.client.get("/api/me").status_code, 200)

    def test_hosted_only_parts_are_absent(self) -> None:
        for name in HOSTED_ONLY_MODULES:
            self.assertIsNone(importlib.util.find_spec(f"vinted_platform.{name}"), name)
        for method, path in HOSTED_ONLY_ROUTES:
            self.assertIn(self.client.request(method, path).status_code, (404, 405), path)


class RepositoryFilesTest(unittest.TestCase):
    def test_readme_images_and_links_exist(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        refs = set(re.findall(r"""(?:src|srcset|href)=["'](\./[^"'#?]+)""", readme))
        refs |= set(re.findall(r"\]\((\./[^)#?\s]+)", readme))
        self.assertTrue(refs)
        for ref in sorted(refs):
            self.assertTrue((ROOT / ref[2:]).exists(), f"README points at a missing file: {ref}")

    def test_readme_has_no_placeholders(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for bad in ("OWNER/", "YOUR-", ".example/", "@@"):
            self.assertNotIn(bad, readme)

    def test_licence_is_agpl(self) -> None:
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", text.splitlines()[0])
        self.assertEqual(json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["license"], "AGPL-3.0-only")

    def test_workflow_actions_are_pinned_to_commits(self) -> None:
        workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        self.assertGreaterEqual(len(workflows), 3)
        for wf in workflows:
            text = wf.read_text(encoding="utf-8")
            self.assertRegex(text, r"(?m)^permissions:", f"{wf.name}: set least-privilege permissions")
            for ref in re.findall(r"(?m)^\s*(?:-\s*)?uses:\s*(\S+)", text):
                if ref.startswith("./"):
                    continue
                self.assertRegex(ref, r"@[0-9a-f]{40}$", f"{wf.name}: pin {ref} to a commit SHA")


if __name__ == "__main__":
    unittest.main()
