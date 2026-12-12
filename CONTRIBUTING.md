# Contributing to Atlas

Thanks for wanting to make Atlas better. This page gets you from a fresh clone to a merged change.

Not sure whether something is a bug, or want to talk an idea through first? [Join the Discord for help](https://discord.gg/hNpESD4Pyn) and ask there.

## Set up in five minutes

```bash
git clone https://github.com/ethanashi/atlas-oss && cd atlas-oss
./run.sh                 # Windows: run.bat. Creates .venv, installs packages, starts Atlas
```

Open <http://127.0.0.1:8780>. Stop it with Ctrl+C.

Run the tests (they need no network and no keys):

```bash
ATLAS_FX_FETCH=0 .venv/bin/python -m unittest discover -s tests -t .
ATLAS_FX_FETCH=0 .venv/bin/python -m unittest discover -s vinted_platform/tests -t .
```

On Windows use `.venv\Scripts\python.exe` and `set ATLAS_FX_FETCH=0` first.

## Where things are

| Path | What |
| --- | --- |
| `vinted_platform/app.py` | The web server and its API |
| `vinted_platform/sites.py` | One fetcher per marketplace |
| `vinted_platform/monitor.py`, `scheduler.py` | Background scanning |
| `vinted_platform/detector.py` | Scoring and grading of listings |
| `vinted_platform/static/` | The web app (plain HTML, CSS and JavaScript, no build step) |
| `vinted_platform/mcp_server.py` | The MCP connector |
| `packaging/` | The desktop launcher and the `Atlas.exe` build |
| `tests/`, `vinted_platform/tests/` | Tests |
| `.github/workflows/` | CI, release and deploy |

## Making a change

1. **Open an issue first** for anything bigger than a small fix, so nobody builds something that will not be merged.
2. Keep the change small and about one thing.
3. Add or update a test when you change behaviour.
4. New source files start with the licence header used everywhere else:
   `SPDX-License-Identifier: AGPL-3.0-only`
5. Open a pull request and fill in the template: what changed and how you tested it. CI must be green.

### How pull requests are merged

This repository is published from the maintainers' working tree, which also holds the hosted service's code. An accepted pull request is applied there and arrives here with the next sync, with you credited as the author in the commit. So your pull request may be closed with a link to the commit that landed it instead of showing as "merged". That is the normal path, not a rejection.

## What will not be merged

- Automatic buying, checkout automation, or anything that spends a user's money without them pressing a button.
- Code that evades a marketplace's blocks in ways that break the law, or that collects other people's personal data.
- Bundled proxies, cookies or accounts.
- Features that need an Atlas account. The free app has none on purpose.

## Reporting bugs

Use the [bug report form](https://github.com/ethanashi/atlas-oss/issues/new/choose). The most useful thing you can attach is the text from **Logs > Copy for Discord**: it has the version, each marketplace's status and recent errors, with keys, passwords, proxies, cookies, emails and phone numbers already removed. Read it over before posting anyway.

## Security problems

Never in a public issue. See [SECURITY.md](./SECURITY.md).

## Licence of contributions

Atlas is licensed under AGPL-3.0-only. By contributing you agree that your contribution is licensed under the same terms, and you confirm that you wrote it or have the right to submit it.
