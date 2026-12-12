# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Helpers shared by the connector tests: a fake HTTP client and response."""
from __future__ import annotations

import json


class FakeHeaders(dict):
    def get_list(self, key: str):
        out = []
        for k, v in self.items():
            if k.lower() == key.lower():
                if isinstance(v, (list, tuple)):
                    out.extend(v)
                else:
                    out.append(v)
        return out


class FakeResponse:
    def __init__(self, status_code: int = 200, *, text: str = "", json_data=None, headers=None):
        self.status_code = status_code
        if json_data is not None and not text:
            text = json.dumps(json_data)
        self.text = text
        self.content = text.encode("utf-8")
        self._json = json_data
        self.headers = FakeHeaders(headers or {})

    def json(self):
        if self._json is not None:
            return self._json
        return json.loads(self.text)


class MockHttpClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict] = []

    def request(self, method: str, url: str, headers=None, content=None, json=None, **kwargs):
        rec = {
            "method": method.upper(),
            "url": url,
            "headers": dict(headers or {}),
            "content": content,
            "json": json,
        }
        self.calls.append(rec)
        return self.handler(rec)

    def get(self, url: str, headers=None, **kwargs):
        return self.request("GET", url, headers=headers, **kwargs)

    def post(self, url: str, headers=None, json=None, content=None, **kwargs):
        return self.request("POST", url, headers=headers, content=content, json=json, **kwargs)
