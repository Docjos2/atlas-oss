# Third-party notices

Atlas is licensed under AGPL-3.0-only (see `LICENSE`). This file lists material in, or used by,
this repository that comes from someone else, with its licence. Everything listed is compatible
with distributing Atlas under the AGPL-3.0, or is not distributed here at all.

## Included in this repository

| What | Files | Origin | Licence | Notes |
| --- | --- | --- | --- | --- |
| Facebook Marketplace and Mercari fetch logic (session bootstrap, request replay) | `vinted_platform/fbm_bridge.py`, `scripts/local_browser_fetch.mjs` | Modelled on FBM Sniper Community (`lib/fb-session.js`, `lib/fb-scraper.js`, `lib/mercari-client.js`) | MIT | Compatible with AGPL-3.0. The MIT notice is reproduced below. |
| Marketplace and app logos (Facebook, Vinted, Wallapop, Craigslist, OfferUp, Mercari, Kijiji, Kleinanzeigen, Leboncoin, OLX, eBay, Discord, Telegram) | `vinted_platform/static/sites/*.png` | Each company's own logo | Trademarks of their owners (not a copyright licence) | Not covered by this project's licence. Shown only to name the site a listing comes from. Atlas is not affiliated with or endorsed by these companies. |

The interface icons in `vinted_platform/static/app.js` and the README images in `assets/` were made for Atlas.

## Python packages

Installed by `pip install -r vinted_platform/requirements.txt`; not included in this repository.
All can be combined with AGPL-3.0 code (permissive licences, plus MPL-2.0 for certifi).

| Package | Licence | Required by |
| --- | --- | --- |
| aiohttp | Apache-2.0 AND MIT | Atlas |
| cryptography | Apache-2.0 OR BSD-3-Clause | Atlas |
| fastmcp | Apache-2.0 | Atlas |
| impit | Apache-2.0 | Atlas |
| pydantic | MIT | Atlas |
| python-multipart | Apache-2.0 | Atlas |
| starlette | BSD-3-Clause | Atlas |
| uvicorn | BSD-3-Clause | Atlas |
| aiofile | Apache-2.0 | another package |
| aiohappyeyeballs | PSF-2.0 | another package |
| aiosignal | Apache-2.0 | another package |
| annotated-types | MIT | another package |
| anyio | MIT | another package |
| attrs | MIT | another package |
| beartype | MIT | another package |
| cachetools | MIT | another package |
| caio | Apache-2.0 | another package |
| certifi | MPL-2.0 | another package |
| cffi | MIT-0 | another package |
| click | BSD-3-Clause | another package |
| cyclopts | Apache-2.0 | another package |
| dnspython | ISC | another package |
| docstring-parser | MIT | another package |
| email-validator | Unlicense | another package |
| exceptiongroup | MIT | another package |
| fastmcp-slim | Apache-2.0 | another package |
| frozenlist | Apache-2.0 | another package |
| griffelib | ISC | another package |
| h11 | MIT | another package |
| httpcore2 | BSD-3-Clause | another package |
| httpx2 | BSD-3-Clause | another package |
| idna | BSD-3-Clause | another package |
| joserfc | BSD (package metadata) | another package |
| jsonref | MIT | another package |
| jsonschema | MIT | another package |
| jsonschema-path | Apache-2.0 | another package |
| jsonschema-specifications | MIT | another package |
| markdown-it-py | MIT | another package |
| mcp | MIT | another package |
| mcp-types | MIT | another package |
| mdurl | MIT | another package |
| multidict | Apache-2.0 | another package |
| openapi-pydantic | MIT | another package |
| opentelemetry-api | Apache-2.0 | another package |
| packaging | Apache-2.0 OR BSD-2-Clause | another package |
| pathable | Apache-2.0 | another package |
| platformdirs | MIT | another package |
| propcache | Apache-2.0 | another package |
| py-key-value-aio | Apache-2.0 | another package |
| pycparser | BSD-3-Clause | another package |
| pydantic-core | MIT | another package |
| pydantic-settings | MIT | another package |
| pygments | BSD-2-Clause | another package |
| pyjwt | MIT | another package |
| pyperclip | BSD (package metadata) | another package |
| python-dotenv | BSD-3-Clause | another package |
| pyyaml | MIT | another package |
| referencing | MIT | another package |
| rich | MIT | another package |
| rich-rst | MIT | another package |
| rpds-py | MIT | another package |
| sse-starlette | BSD-3-Clause | another package |
| truststore | MIT | another package |
| typing-extensions | PSF-2.0 | another package |
| typing-inspection | MIT | another package |
| uncalled-for | MIT | another package |
| watchfiles | MIT | another package |
| websockets | BSD-3-Clause | another package |
| yarl | Apache-2.0 | another package |

## Node packages (optional)

Only needed for the optional browser helper (`scripts/local_browser_fetch.mjs`); not included.

| Package | Licence | Use |
| --- | --- | --- |
| puppeteer | Apache-2.0 | optional, listed in package.json |
| puppeteer-extra | MIT | optional, used only if you install it |
| puppeteer-extra-plugin-stealth | MIT | optional, used only if you install it |
| undici | MIT | optional, used only if you install it |

## FBM Sniper Community

```
MIT License

Copyright (c) 2026 FBM Sniper contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
