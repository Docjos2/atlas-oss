# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Slash commands in the Atlas chat: one list for the menu, /help and the parser, and every
capability of the free build's connector reachable by a command (no tool calling)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from vinted_platform import app as vapp
from vinted_platform import chat_stream as cs
from vinted_platform import db, detector

FREE_BUILD = ["/scan", "/deals", "/deal", "/dismiss", "/link", "/watchlists", "/snipe", "/edit", "/pause", "/resume",
              "/delete", "/presets", "/check", "/evaluate", "/status", "/ai", "/hours", "/sites", "/help"]
PAID_ONLY = ["/comps", "/profit", "/winners", "/niche", "/spy", "/cluster", "/store-health", "/return", "/buy", "/hold"]
ATLAS_KEY = "atl_ai_" + "k" * 43


class TestCommandList(unittest.TestCase):
    def test_free_build_lists_only_what_works_there(self):
        user = {"id": "u1", "tier": "free"}
        names = [c["name"] for c in cs.available_commands("selfhost", user, atlas_active=False)]
        self.assertEqual(names, FREE_BUILD)
        for paid in PAID_ONLY:
            self.assertNotIn(paid, names)
        with_atlas = [c["name"] for c in cs.available_commands("selfhost", user, atlas_active=True)]
        self.assertIn("/credits", with_atlas)
        self.assertEqual([n for n in with_atlas if n != "/credits"], FREE_BUILD)

    def test_every_command_has_a_short_line_an_example_and_a_group(self):
        seen = set()
        for c in cs.COMMANDS:
            with self.subTest(command=c["name"]):
                self.assertTrue(c["name"].startswith("/"))
                self.assertNotIn(c["name"], seen)
                seen.add(c["name"])
                self.assertIn(c["group"], cs.COMMAND_GROUPS)
                self.assertTrue(c["desc"])
                self.assertLessEqual(len(c["desc"]), 48, "one line on a phone-width menu row")
                self.assertTrue(c["example"].startswith(c["name"]))
                self.assertIn(c["ai"], ("", "photo_check", "chat"))
                pub = cs.public_command(c)
                self.assertEqual(pub["usage"], f"{c['name']} {c['args']}".strip())
                self.assertEqual(pub["needs_args"], c["args"].startswith("<"))
                for banned in ("autobuy", "free credit", "trial", "proxy", "OpenRouter", "Gemini"):
                    self.assertNotIn(banned.lower(), (c["desc"] + c.get("more", "")).lower())

    def test_cost_marker(self):
        check = cs._COMMAND_INDEX["/check"]
        scan = cs._COMMAND_INDEX["/scan"]
        self.assertEqual(cs.command_cost_label(scan, atlas_active=True), "Free")
        self.assertEqual(cs.command_cost_label(check, atlas_active=True, costs={"photo_check": 1, "chat": 5}), "1 credit")
        self.assertEqual(cs.command_cost_label(check, atlas_active=True, costs={"photo_check": 2}), "2 credits")
        self.assertEqual(cs.command_cost_label(check, atlas_active=False, ai_ready=True), "Uses your AI")
        self.assertEqual(cs.command_cost_label(check, atlas_active=False, ai_ready=False), "Needs AI")

    def test_parser_reads_only_the_first_word_of_a_command(self):
        cases = {
            "/scan": ("scan", ""), "/scan the deals": ("scan", "the deals"), "/DEALS": ("deals", ""), "/deals iphone 15": ("deals", "iphone 15"),
            "/watchlist": ("watchlists", ""), "/snipes": ("watchlists", ""), "/edit ps5 max 250": ("snipe_edit", "ps5 max 250"),
            "/pause ps5": ("snipe_pause", "ps5"), "/resume ps5": ("snipe_resume", "ps5"), "/delete ps5": ("snipe_delete", "ps5"),
            "/dismiss deal_ab12cd34ef56": ("deal_dismiss", "deal_ab12cd34ef56"), "/evaluate deal_ab12cd34ef56": ("deal_evaluate", "deal_ab12cd34ef56"),
            "/link https://offerup.com/item/detail/1": ("listing_link", "https://offerup.com/item/detail/1"),
            "/sites": ("sites", ""), "/ai": ("ai_status", ""), "/credits": ("credits", ""), "/hours 8-22": ("active_hours", "8-22"),
            "/help": ("help", ""), "/commands": ("help", ""), "/?": ("help", ""), "help": ("help", ""), "what can you do": ("help", ""),
            "/halp": ("unknown_command", "/halp"), "/": ("unknown_command", "/"),
        }
        for message, want in cases.items():
            with self.subTest(message=message):
                self.assertEqual(cs._parse_intent(message), want)
        self.assertEqual(cs._parse_intent("/check deal_ab12cd34ef56")[0], "verify")
        self.assertEqual(cs._parse_intent("/verify")[0], "verify")
        # A question is never mistaken for a command.
        self.assertNotEqual(cs._parse_intent("can you help me price a ps5?")[0], "help")

    def test_snipe_edit_parser(self):
        wls = [{"id": "wl_1", "query": "ps5 slim disc", "name": ""}, {"id": "wl_2", "query": "iphone 15 pro max", "name": "Phones"}]
        self.assertEqual(cs.parse_snipe_edit("ps5 max 250", wls), ("ps5", "max_price", 250.0))
        self.assertEqual(cs.parse_snipe_edit("ps5 every 10m", wls), ("ps5", "poll_interval_sec", 600))
        self.assertEqual(cs.parse_snipe_edit("ps5 words ps5 slim disc edition", wls), ("ps5", "query", "ps5 slim disc edition"))
        # The field word is found from the right, so a snipe with "max" in its name still works.
        self.assertEqual(cs.parse_snipe_edit("iphone 15 pro max max 900", wls), ("iphone 15 pro max", "max_price", 900.0))
        self.assertIsNone(cs.parse_snipe_edit("ps5 colour red", wls))
        self.assertIsNone(cs.parse_snipe_edit("ps5", wls))
        self.assertIsNone(cs.parse_snipe_edit("ps5 max lots", wls))

    def test_closest_commands(self):
        cmds = cs.available_commands("selfhost", {"id": "u", "tier": "free"}, atlas_active=False)
        self.assertEqual(cs.closest_commands("/halp", cmds)[0]["name"], "/help")
        self.assertEqual(cs.closest_commands("/watch", cmds)[0]["name"], "/watchlists")
        self.assertIn("/delete", [c["name"] for c in cs.closest_commands("/delet", cmds)])


class _Chat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "commands.db"
        db.init_db(self.db_path)
        self.user = db.create_user("cmd@example.com", "password123", db_path=self.db_path)
        self.uid = self.user["id"]
        self.ps5 = db.create_watchlist(self.uid, {"query": "ps5 slim disc", "max_price": 300}, db_path=self.db_path)
        self.phone = db.create_watchlist(self.uid, {"query": "iphone 15 pro", "max_price": 480}, db_path=self.db_path)
        self.deal, _ = db.upsert_deal(self.uid, {
            "item_id": 424242, "site": "vinted", "domain": "www.vinted.com", "title": "Nike Tech Fleece hoodie", "price": 35.0,
            "currency": "USD", "url": "https://www.vinted.com/items/424242-nike", "photo_url": "https://img.example.com/1.jpg",
            "stage1_grade": "B", "stage1_score": 72, "status": "new", "watchlist_id": self.ps5["id"]}, db_path=self.db_path)
        self.calls: list[dict] = []

    def tearDown(self):
        self.tmp.cleanup()

    def say(self, message, reply="ok", user=None, **kwargs):
        self.calls.clear()

        def fake(messages, model, base_url, api_key, **kw):
            self.calls.append({"messages": messages, "model": model})
            return reply

        with mock.patch.object(detector, "default_llm_caller", fake):
            events = list(cs.stream_chat_events(user or self.user, message, db_path=self.db_path, mode="selfhost", **kwargs))
        text = "".join(p.get("text", "") for name, p in events if name == "delta")
        return events, text

    def snipe(self, wid):
        return next((w for w in db.list_watchlists(self.uid, db_path=self.db_path) if w["id"] == wid), None)

    @staticmethod
    def named(events, kind):
        return [p for name, p in events if name == kind]


class TestCommandsInTheFreeBuild(_Chat):
    def test_help_lists_this_builds_commands_grouped_and_never_calls_the_model(self):
        for message in ("/help", "help", "what can you do"):
            events, text = self.say(message)
            self.assertEqual(self.calls, [], message)
            for group in cs.COMMAND_GROUPS:
                self.assertIn(f"**{group}**", text)
            for name in FREE_BUILD:
                self.assertIn(f"`{name}", text)
            for paid in PAID_ONLY:
                self.assertNotIn(f"`{paid}", text)
            self.assertNotIn("/credits", text)
            self.assertIn("Example: `/edit ps5 max 250`", text)
            self.assertIn("Free.", text)
            self.assertLess(text.index("**Find deals**"), text.index("**Watchlists**"))
            self.assertLess(text.index("**Check a deal**"), text.index("**Settings and status**"))

    def test_an_unknown_command_gets_the_closest_ones_not_the_model(self):
        self.user = db.update_user(self.uid, {"byok_api_key": "sk-user-" "secret-key-123456", "byok_model": "openai/gpt-4.1"},
                                   db_path=self.db_path) or db.get_user_by_email("cmd@example.com", db_path=self.db_path)
        user = db.get_user_by_email("cmd@example.com", db_path=self.db_path)
        events, text = self.say("/halp", user=user)
        self.assertEqual(self.calls, [])
        self.assertIn("`/halp` is not a command here", text)
        self.assertIn("`/help`", text)

    def test_edit_pause_and_resume_change_the_snipe(self):
        events, text = self.say("/edit ps5 max 250")
        self.assertEqual(self.snipe(self.ps5["id"])["max_price"], 250)
        self.assertIn("max price is now", text)
        self.assertEqual(self.named(events, "refresh")[0]["what"], ["watchlists"])
        events, text = self.say("/edit ps5 every 10m")
        self.assertEqual(self.snipe(self.ps5["id"])["poll_interval_sec"], 600)
        self.assertIn("every 10 minutes", text)
        self.say("/edit iphone words iphone 15 pro max")
        self.assertEqual(self.snipe(self.phone["id"])["query"], "iphone 15 pro max")
        events, text = self.say("/pause ps5")
        self.assertFalse(self.snipe(self.ps5["id"])["enabled"])
        self.assertIn("is paused", text)
        self.say("/resume ps5")
        self.assertTrue(self.snipe(self.ps5["id"])["enabled"])
        events, text = self.say("/edit nothing max 3")
        self.assertIn("/edit <snipe> <what> <new value>", text)
        self.assertEqual(self.named(events, "done")[0]["error_count"], 1)
        events, text = self.say("/pause")
        self.assertIn("Say which snipe", text)

    def test_delete_asks_first_and_only_deletes_on_confirm(self):
        events, text = self.say("/delete iphone")
        self.assertIsNotNone(self.snipe(self.phone["id"]))  # still there
        confirm = self.named(events, "confirm")[0]
        self.assertEqual(confirm["action"], "watchlist_delete")
        self.assertEqual(confirm["send"], f"/delete {self.phone['id']} confirm")
        self.assertIn("Nothing is deleted until you confirm", text)
        events, text = self.say(confirm["send"])
        self.assertIsNone(self.snipe(self.phone["id"]))
        self.assertIn("Deleted **iphone 15 pro**", text)
        self.assertIsNotNone(self.snipe(self.ps5["id"]))
        events, text = self.say("/delete zzz")
        self.assertIn("No snipe matches", text)
        self.assertEqual(self.named(events, "confirm"), [])

    def test_deal_detail_dismiss_and_evaluate(self):
        did = self.deal["id"]
        events, text = self.say(f"/deal {did}")
        self.assertIn("Nike Tech Fleece hoodie", text)
        self.assertIn(f"/check {did}", text)
        self.assertTrue(self.named(events, "artifact"))
        events, text = self.say("/deal")
        self.assertIn("Say which deal", text)
        verdict = {"status": "done", "grade": "A", "score": 90, "reason": "priced well under the usual"}
        with mock.patch.object(detector, "evaluate_deal_stage2", return_value=verdict) as ev:
            events, text = self.say(f"/evaluate {did}")
        self.assertEqual(ev.call_args.args[0], self.uid)
        self.assertEqual(ev.call_args.args[1]["id"], did)
        self.assertTrue([p for p in self.named(events, "tool_end") if p["name"] == "atlas_deal_evaluate" and p["status"] == "ok"])
        events, text = self.say(f"/dismiss {did}")
        self.assertIn("Dismissed", text)
        self.assertEqual(db.get_deal(self.uid, did, db_path=self.db_path)["status"], "dismissed")
        self.assertEqual(self.named(events, "refresh")[0]["what"], ["deals"])

    def test_link_attaches_only_a_listing_atlas_already_has(self):
        events, text = self.say("/link https://www.vinted.com/items/424242-nike")
        self.assertIn("already one of your deals", text)
        self.assertTrue(self.named(events, "artifact"))
        with mock.patch.object(cs, "_vinted_item_lookup", side_effect=AssertionError("only Vinted pages are ever looked up")):
            events, text = self.say("/link https://offerup.com/item/detail/123")
        self.assertIn("OfferUp", text)
        self.assertIn("screenshot", text)
        self.assertEqual(self.named(events, "artifact"), [])
        events, text = self.say("/link")
        for site in ("Facebook Marketplace", "OfferUp", "Craigslist", "Mercari", "Vinted", "Wallapop", "Kijiji", "Marktplaats"):
            self.assertIn(site, text)

    def test_sites_ai_credits_and_hours(self):
        events, text = self.say("/sites")
        self.assertIn("marketplaces", text)
        self.assertIn("Facebook Marketplace", text)
        with mock.patch.dict(os.environ, {"ATLAS_VISION_API_KEY": "", "VISION_API_KEY": "", "OPENROUTER_API_KEY": "",
                                          "OPENROUTER_VISION_API_KEY": ""}):
            events, text = self.say("/ai")
            self.assertIn("No AI model is set up yet", text)
            events, text = self.say("/credits")
            self.assertIn("Atlas AI is not the AI in use", text)
            self.assertEqual(self.named(events, "credits"), [])
        events, text = self.say("/hours 8-22")
        self.assertIn("8:00 and 22:00", text)
        user = db.get_user(self.uid, db_path=self.db_path)
        self.assertTrue(user["active_hours_enabled"])
        self.assertEqual((user["active_start_hour"], user["active_end_hour"]), (8, 22))
        events, text = self.say("/hours off")
        self.assertIn("all day", text)
        self.assertFalse(db.get_user(self.uid, db_path=self.db_path)["active_hours_enabled"])
        events, text = self.say("/hours banana")
        self.assertIn("/hours 8-22", text)
        self.assertEqual(self.named(events, "done")[0]["error_count"], 1)

    def test_ai_and_credits_with_atlas_ai_never_name_a_model_or_vendor(self):
        from vinted_platform import atlas_ai_client

        db.update_user(self.uid, {"byok_api_key": ATLAS_KEY, "byok_model": "", "byok_base_url": ""}, db_path=self.db_path)
        user = db.get_user_by_email("cmd@example.com", db_path=self.db_path)
        status = {"selected": True, "has_key": True, "reachable": True, "balance": 42, "low": False,
                  "costs": {"chat": 5, "photo_check": 1}}
        with mock.patch.object(atlas_ai_client, "status", return_value=status):
            events, text = self.say("/credits", user=user)
            self.assertIn("**42 Atlas AI credits**", text)
            self.assertIn("5 credits", text)
            self.assertIn("Each picture you attach to a question: 1 more", text)
            self.assertEqual(self.named(events, "credits")[0], {"balance": 42, "low": False, "costs": {"chat": 5, "photo_check": 1}})
            events, ai_text = self.say("/ai", user=user)
            events, help_text = self.say("/help", user=user)
        self.assertIn("Atlas AI", ai_text)
        self.assertIn("`/credits`", help_text)
        self.assertIn("1 credit.", help_text)  # /check
        for text in (text, ai_text, help_text):
            for vendor in ("openrouter", "gemini", "gpt", "claude", "deepseek"):
                self.assertNotIn(vendor, text.lower())
            for banned in ("free credit", "free trial", "autobuy"):
                self.assertNotIn(banned, text.lower())

    def test_scan_and_deals_take_words(self):
        events, text = self.say("/deals nike")
        self.assertIn("Nike Tech Fleece hoodie", text)
        events, text = self.say("/deals zzz")
        self.assertIn("No deal matches `zzz`", text)
        events, text = self.say("/scan zzz")
        self.assertIn("No live snipe matches `zzz`", text)

    def test_check_uses_the_attached_deal(self):
        seen = {}

        def fake_verify(user, deal, *args, **kwargs):
            seen["deal"] = deal["id"]
            return {"ok": True, "grade": "B", "score": 80, "verdict": "review", "authenticity": "likely real", "condition": "good",
                    "summary": "Looks fine", "flags": [], "model": "m"}

        with mock.patch.object(detector, "verify_deal_photo", fake_verify):
            self.say("/check", deal_id=self.deal["id"])
        self.assertEqual(seen.get("deal"), self.deal["id"])

    def test_free_build_never_offers_buying(self):
        for message in ("/buy", "/hold"):
            events, text = self.say(message)
            self.assertEqual(self.named(events, "approval_required"), [])
            self.assertIn("does not buy for you", text)


class TestCommandsRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "route.db"
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_menu_reads_the_same_list_as_the_parser(self):
        app = vapp.create_app(db_path=self.db_path, mode="selfhost", start_background=False)
        with TestClient(app) as client:
            body = client.get("/api/chat/commands").json()
            self.assertEqual([c["name"] for c in body["commands"]], FREE_BUILD)
            self.assertEqual(body["groups"], list(cs.COMMAND_GROUPS))
            self.assertEqual(body["ai"], {"ready": False, "atlas": False})
            for c in body["commands"]:
                self.assertEqual(set(c) >= {"name", "usage", "args", "takes_args", "needs_args", "desc", "more", "example", "group", "ai"}, True)
                # every listed command is one the parser knows
                self.assertNotEqual(cs._parse_intent(c["name"])[0], "unknown_command", c["name"])
            self.assertNotIn("api_key", json.dumps(body))
            user = db.ensure_selfhost_user(db_path=self.db_path)
            db.update_user(user["id"], {"byok_api_key": ATLAS_KEY, "byok_model": "", "byok_base_url": ""}, db_path=self.db_path)
            body = client.get("/api/chat/commands").json()
            self.assertEqual(body["ai"], {"ready": True, "atlas": True})
            self.assertIn("/credits", [c["name"] for c in body["commands"]])

    def test_the_list_needs_a_signed_in_user_on_the_hosted_app(self):
        app = vapp.create_app(db_path=self.db_path, mode="hosted", start_background=False)
        with TestClient(app) as client:
            self.assertEqual(client.get("/api/chat/commands").status_code, 401)


if __name__ == "__main__":
    unittest.main()
