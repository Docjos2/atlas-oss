# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""The MCP endpoint must refuse tokenless requests whenever it can be reached from outside."""
from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from starlette.testclient import TestClient

from vinted_platform import db, mcp_server

_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


class McpRemoteAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "atlas.db")
        db.init_db(self.db_path)
        self.token = db.ensure_selfhost_user(self.db_path)["mcp_token"]

    def _post(self, app, **kw):
        with TestClient(app) as client:
            return client.post("/", json=_INIT, headers=_HEADERS, **kw)

    def test_local_selfhost_still_works_without_token(self) -> None:
        app = mcp_server.create_mcp_http_app(db_path=self.db_path, mode="selfhost", require_token=False)
        self.assertEqual(self._post(app).status_code, 200)

    def test_require_token_rejects_missing_and_wrong_token(self) -> None:
        app = mcp_server.create_mcp_http_app(db_path=self.db_path, mode="selfhost", require_token=True)
        self.assertEqual(self._post(app).status_code, 401)
        self.assertEqual(self._post(app, params={"token": "vp_mcp_nope"}).status_code, 401)

    def test_require_token_accepts_url_token_and_bearer_header(self) -> None:
        app = mcp_server.create_mcp_http_app(db_path=self.db_path, mode="selfhost", require_token=True)
        self.assertEqual(self._post(app, params={"token": self.token}).status_code, 200)
        with TestClient(app) as client:
            r = client.post("/", json=_INIT,
                            headers={**_HEADERS, "authorization": f"Bearer {self.token}"})
        self.assertEqual(r.status_code, 200)

    def test_health_check_stays_open(self) -> None:
        app = mcp_server.create_mcp_http_app(db_path=self.db_path, mode="selfhost", require_token=True)
        with TestClient(app) as client:
            self.assertEqual(client.get("/healthz").status_code, 200)

    def test_env_flag_turns_it_on(self) -> None:
        from unittest import mock
        with mock.patch.dict("os.environ", {"ATLAS_MCP_REQUIRE_TOKEN": "1"}):
            app = mcp_server.create_mcp_http_app(db_path=self.db_path, mode="selfhost")
        self.assertEqual(self._post(app).status_code, 401)

    def test_show_token_prints_the_token(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mcp_server.main(["--show-token", "--db-path", self.db_path])
        self.assertEqual(out.getvalue().strip(), self.token)

    def test_rotate_token_replaces_the_old_one(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mcp_server.main(["--rotate-token", "--db-path", self.db_path])
        new = out.getvalue().strip()
        self.assertTrue(new.startswith("vp_mcp_"))
        self.assertNotEqual(new, self.token)
        app = mcp_server.create_mcp_http_app(db_path=self.db_path, mode="selfhost", require_token=True)
        self.assertEqual(self._post(app, params={"token": self.token}).status_code, 401)
        self.assertEqual(self._post(app, params={"token": new}).status_code, 200)

    def test_non_loopback_host_requires_token(self) -> None:
        from unittest import mock
        with mock.patch.object(mcp_server, "serve_http") as serve:
            mcp_server.main(["--transport", "http", "--host", "0.0.0.0", "--db-path", self.db_path])
            self.assertTrue(serve.call_args.kwargs["require_token"])
            mcp_server.main(["--transport", "http", "--host", "127.0.0.1", "--db-path", self.db_path])
            self.assertFalse(serve.call_args.kwargs["require_token"])
            mcp_server.main(["--transport", "http", "--host", "127.0.0.1", "--require-token",
                             "--db-path", self.db_path])
            self.assertTrue(serve.call_args.kwargs["require_token"])


if __name__ == "__main__":
    unittest.main()
