<div align="center">

<a href="#download"><img src="./assets/hero.png" width="100%" alt="Atlas. Find the listing worth flipping, first." /></a>

<h3>Atlas watches eight second-hand marketplaces for the things you flip<br />and shows you the underpriced listings first.</h3>

</div>

<p align="center">
  <a href="https://discord.gg/hNpESD4Pyn"><img src="./assets/discord-join.png" width="100%" alt="Join the Discord for help: setup help, step-by-step guides and deal tips" /></a>
</p>

<p align="center">
  <a href="https://github.com/ethanashi/atlas-oss/stargazers"><img src="https://img.shields.io/github/stars/ethanashi/atlas-oss?style=for-the-badge&logo=github&label=Star%20Atlas&color=f5c542" alt="Star Atlas on GitHub" /></a><br />
  <b>Like what you see? <a href="https://github.com/ethanashi/atlas-oss">Star the repository</a>.</b> It is free, and it is how other flippers find Atlas.
</p>

<div align="center">

<p>Free and open source. Runs on your own computer. No account, no subscription.</p>

<p>
  <a href="https://discord.gg/hNpESD4Pyn"><img src="https://img.shields.io/badge/Discord-Join%20for%20help-5865F2?logo=discord&logoColor=white" alt="Join the Discord for help" /></a>
  <a href="https://github.com/ethanashi/atlas-oss/actions/workflows/ci.yml"><img src="https://github.com/ethanashi/atlas-oss/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--only-3ee07a" alt="Licence: AGPL-3.0-only" /></a>
  <a href="#requirements"><img src="https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12 or newer" /></a>
  <a href="#download"><img src="https://img.shields.io/badge/runs%20on-Windows%20%C2%B7%20macOS%20%C2%B7%20Linux%20%C2%B7%20Docker-8f9bff" alt="Runs on Windows, macOS, Linux and Docker" /></a>
  <a href="#use-atlas-from-claude-cursor-or-any-mcp-client"><img src="https://img.shields.io/badge/MCP-Claude%20%C2%B7%20Cursor%20%C2%B7%20any%20client-6f5bd6" alt="Works with Claude, Cursor and any MCP client" /></a>
</p>

<p>
  <a href="#download"><b>Download</b></a> &nbsp;·&nbsp; <a href="#see-it-work">Screenshots</a> &nbsp;·&nbsp; <a href="#atlas-ai-built-for-flipping">Atlas AI</a> &nbsp;·&nbsp; <a href="#use-atlas-from-claude-cursor-or-any-mcp-client">MCP</a> &nbsp;·&nbsp; <a href="./docs/DEPLOY.md">Run it on a server</a> &nbsp;·&nbsp; <a href="https://resellatlas.com">resellatlas.com</a> &nbsp;·&nbsp; <a href="https://discord.gg/hNpESD4Pyn"><b>Discord</b></a>
</p>

</div>

## Download

<p align="center">
  <a href="https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas.exe"><img src="./assets/download-windows.png" width="250" alt="Download Atlas for Windows" /></a>
  <a href="https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-macOS-AppleSilicon.dmg"><img src="./assets/download-macos.png" width="250" alt="Download Atlas for macOS" /></a>
  <a href="https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-Linux-x64.tar.gz"><img src="./assets/download-linux.png" width="250" alt="Download Atlas for Linux" /></a>
</p>

<p align="center">
  Mac with an Intel processor? <a href="https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-macOS-Intel.dmg">Get the Intel build</a> &nbsp;·&nbsp; <a href="#docker">Docker</a> &nbsp;·&nbsp; <a href="#run-from-source">Run from source</a> &nbsp;·&nbsp; <a href="https://github.com/ethanashi/atlas-oss/releases/latest">All files and checksums</a>
</p>

Double-click it and Atlas opens in your browser. There is no installer, no account and nothing else to set up. The downloads are not code-signed yet, so your system asks once before the first start: [what to click](#quick-start).

## Coming from FBM Sniper Community?

This repository used to be **FBM Sniper Community**. Atlas 3 is its next version, and it is a new app.

- **What changed:** eight marketplaces in one watchlist (version 2 had Facebook Marketplace, Wallapop and Vinted), an app that opens in your browser from one small program, an [MCP connector](#use-atlas-from-claude-cursor-or-any-mcp-client) for Claude, Cursor and other AI clients, and optional paid [Atlas AI](#atlas-ai-built-for-flipping) photo checks.
- **What does not carry over:** Atlas does not read the old app's settings or watchlists. You set your snipes up again, which takes a few minutes.
- **Where the old app lives:** its last code is on the [`legacy-fbm-sniper`](https://github.com/ethanashi/atlas-oss/tree/legacy-fbm-sniper) branch (tag `fbm-sniper-final`), still under the MIT licence. Old links and old release downloads keep working.
- **Help moving over:** **[join the Discord for help moving over](https://discord.gg/hNpESD4Pyn)** and say what you used in the old app.

## See it work

<p align="center">
  <img src="./assets/showcase.gif" width="100%" alt="The Atlas app: the Deals page, a photo check on a listing, the snipe editor and the Logs page" />
</p>

<p align="center"><em>The real app, running the free build with example listings.</em></p>

You want an **iPhone 15 Pro under $500**. Tell Atlas once, pick the marketplaces near you and leave it running. When one is listed at **$349**, it is on your Deals page with **$151 under your limit** on the card. Open the listing, look at the photos, message the seller.

| Find it | Check it | Act on it |
| :--- | :--- | :--- |
| Save a search once: words, city, max price, words to skip. New matches arrive by themselves. | Every card shows a price level, a grade, a score and what it saves against your limit, in one currency. | **Open listing** takes you to the marketplace. You talk to the seller and you decide. |

**Rather just ask for it?** Atlas has an MCP connector: plug in Claude, Cursor or any MCP client and say "add a snipe for an iPhone 15 Pro under $500". [How to connect it](#use-atlas-from-claude-cursor-or-any-mcp-client).

## Eight marketplaces, one watchlist

<p align="center">
  <img src="./assets/marketplaces.png" width="100%" alt="Facebook Marketplace, OfferUp, Craigslist, Mercari, Vinted, Wallapop and Kijiji" />
</p>

<details>
<summary><strong>Countries and notes for each marketplace</strong></summary>

| Marketplace | Countries | Notes |
| --- | --- | --- |
| Facebook Marketplace | US, CA, GB, EU | Type a city or a US ZIP code; no Facebook location ID needed. May need the optional browser helper. |
| Vinted | US, GB, FR, DE, ES, IT, NL, PL | Pick the Vinted country site. |
| Wallapop | ES, IT, PT |  |
| Craigslist | US, CA | Needs a Craigslist city, for example `phoenix`. |
| OfferUp | US | Uses a city or ZIP code. |
| Mercari | US | May need the optional browser helper. |
| Kijiji | CA |  |
| Marktplaats | NL | Leave the place empty for all of the Netherlands, or type a postcode (`1012AB`) or a city (`Utrecht`), with an optional radius in km (`Utrecht, 10`; 25 km if you give none). |

</details>

## Quick start

Pick your system. About a minute with a download; a couple of minutes from source while the packages install. Atlas opens at <http://127.0.0.1:8780> (or the next free port). There is no login.

### Windows

1. Download **[`Atlas.exe`](https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas.exe)** (Windows 10 or 11, 64-bit).
2. Double-click it. A window shows the address and your browser opens on Atlas. Close that window to stop Atlas.

> **Windows asks first.** Microsoft Defender SmartScreen shows "Windows protected your PC" because the file is not code-signed yet. Choose **More info**, then **Run anyway**.

### macOS

1. Download **[`Atlas-macOS-AppleSilicon.dmg`](https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-macOS-AppleSilicon.dmg)** for a Mac with Apple silicon (M1 or newer), or **[`Atlas-macOS-Intel.dmg`](https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-macOS-Intel.dmg)** for a Mac with an Intel processor. Not sure? Apple menu > About This Mac. Needs macOS 11 or newer.
2. Open the file and drag **Atlas** onto **Applications**.
3. Open Atlas from Applications. A small window says "Atlas is running" and your browser opens. **Quit Atlas** in that window stops it.

> **macOS asks first.** It says Atlas cannot be opened because Apple could not check it: the app is not notarised yet.
> - **macOS 15 or newer:** try to open Atlas once, then go to **System Settings > Privacy & Security**, scroll down and choose **Open Anyway**.
> - **macOS 14 or older:** right-click Atlas, choose **Open**, then **Open** again.
> - **Or, once, in Terminal:** `xattr -dr com.apple.quarantine /Applications/Atlas.app`

### Linux

```bash
curl -LO https://github.com/ethanashi/atlas-oss/releases/latest/download/Atlas-Linux-x64.tar.gz
tar -xzf Atlas-Linux-x64.tar.gz
chmod +x Atlas
./Atlas
```

For x64 systems with glibc 2.35 or newer (Ubuntu 22.04, Debian 12, Fedora 36 and later). Stop it with Ctrl+C. On ARM, use Docker or run from source.

### Docker

```bash
git clone https://github.com/ethanashi/atlas-oss && cd atlas-oss
docker compose up -d --build
```

Stop it with `docker compose down`.

### Run from source

```bash
git clone https://github.com/ethanashi/atlas-oss && cd atlas-oss && ./run.sh
```

Needs Python 3.12 or newer. On Windows: install [Python](https://www.python.org/downloads/), download this repository as a ZIP, unzip it and double-click `run.bat`. The first start creates a Python environment in `.venv`, installs the packages and copies `.env.example` to `.env`; later starts take a few seconds. Stop with Ctrl+C. Another port: `./run.sh 8790` or `run.bat 8790`.

**Check a download before you run it:** every release lists SHA-256 checksums in `SHA256SUMS.txt`. Compare with `Get-FileHash Atlas.exe` (Windows PowerShell) or `shasum -a 256 <file>` (macOS, Linux).

**Where your data lives:** the downloaded apps keep your snipes and deals in your user profile (`%LOCALAPPDATA%\Atlas` on Windows, `~/Library/Application Support/Atlas` on macOS, `~/.local/share/atlas` on Linux), never next to the program, so a newer download picks up where the old one stopped. Extra options: `Atlas --help`.

<p align="center">
  <a href="https://discord.gg/hNpESD4Pyn"><img src="./assets/discord-setup.png" width="100%" alt="Join the Discord for step-by-step setup" /></a>
</p>

## What you get

| | |
| :---: | :---: |
| <img src="./assets/shot-deals.png" alt="The Deals page: listings with price levels, grades, scores and Open listing buttons" /> | <img src="./assets/shot-check.png" alt="One deal opened, with the result of a photo check" /> |
| **Deals** as they arrive, best first | **Photo check**: a grade for what the photos show |
| <img src="./assets/shot-editor.png" alt="The watchlist with the snipe editor open" /> | <img src="./assets/shot-logs.png" alt="The Logs page with each marketplace's status and the Copy for Discord button" /> |
| **Snipes**: your saved searches, each with its own limit | **Logs**: what every marketplace is doing, and why |

<table>
<tr>
<td width="30%"><img src="./assets/shot-phone.png" alt="Atlas on a phone-sized screen" /></td>
<td>

- **Deal cards** show a price level (Great deal, Good deal, Fair price or Over your max), a grade, a score and the saving against your limit ("Saves $40 vs your max $200"). The main button is **Open listing**: you buy on the marketplace yourself.
- **Currencies:** prices default to US dollars. In Settings > Marketplaces > **Show prices in**, choose another currency or each listing's own. Converted amounts are marked ≈.
- **Photo checks (optional, needs AI):** **Verify photo** grades a listing's photos from A to F. Automatic checks for new deals are off until you turn them on, with a daily limit so costs cannot run away.
- **Chat (optional, needs AI):** ask about a deal or set up snipes in plain language. Type `/` for the list of commands. Paste a screenshot of a listing and ask what it is worth.
- **Logs:** every marketplace as Working or Blocked, every error, and a **Copy for Discord** button that strips secrets before you share.
- **Connector (MCP):** use Atlas from Claude, Cursor or any MCP client: ask it to add a snipe, run a scan or list deals. [Setup takes a minute](#use-atlas-from-claude-cursor-or-any-mcp-client). On a phone, with Claude or DeepSeek: [remote connector guide](./docs/MCP_REMOTE.md). No server at all: [run a Marktplaats snipe inside Claude](./docs/CLAUDE_SNIPE.md).
- **Works on your phone's browser** when the phone can reach the computer running Atlas.

</td>
</tr>
</table>

## Atlas AI: Built for flipping

<p align="center">
  <a href="https://api.resellatlas.com/atlas-ai"><img src="./assets/atlas-ai.png" width="100%" alt="Atlas AI. Built for flipping. A second opinion on every listing: photo checks and deal chat. Prepaid packs, no subscription." /></a>
</p>

**A second opinion before you message the seller.** Atlas AI is the AI service we run for Atlas, set up for resellers out of the box. It does two things:

- **Photo checks.** It looks at a listing's photos and grades what it sees from A to F, so you catch the cracked screen before you drive across town.
- **Chat about a deal.** Ask whether a price is fair, what to look out for, or have it set up a snipe for you.

| Pack | Price | Covers |
| :--- | :--- | :--- |
| **Flipper** | $7, one-time · the one to try it with | **1,000 photo checks and 200 chat replies** (2,000 credits) |
| **Power** | $19, one-time · **recommended**, better value | **3,000 photo checks and 600 chat replies** (6,000 credits) |

Prepaid and one-time: $7 and $19. **No subscription.** You buy a pack, you get a key, you paste it into Atlas. Another pack tops up the same key. There are no free credits and no trial, because everything else in Atlas already works without AI.

**[Get Atlas AI credits](https://api.resellatlas.com/atlas-ai)** &nbsp;·&nbsp; or open **Settings > AI model** in the app to use your own key, free.

<details>
<summary><strong>Atlas AI or your own key: the differences</strong></summary>

| | Your own key | Atlas AI |
| --- | --- | --- |
| Cost | Free from Atlas; your provider bills you | Prepaid packs: $7 and $19 |
| What you get | A key from your AI provider | A key starting `atl_ai_` after checkout |
| Setup | Pick a provider, paste a key, test it | Paste one key |
| Providers | OpenRouter, OpenAI, Anthropic, Google Gemini, xAI Grok, or any OpenAI-compatible server such as Ollama | Run by Atlas |
| Where your data goes | Listing text and photos go to your provider | Listing text and photos go to the Atlas AI service |

- **Your own key:** in **Settings > AI model** choose the provider, paste the key, press **Test connection**, then save. The key is stored on your machine and never sent back to the browser. For Ollama, set the base URL to `http://localhost:11434/v1`.
- **Atlas AI:** Buy a pack at <https://api.resellatlas.com/atlas-ai>, then paste the key in **Settings > AI model**. When credits run out, automatic photo checks pause and the Logs page says so.

</details>

<p align="center">
  <a href="https://discord.gg/hNpESD4Pyn"><img src="./assets/discord-ai.png" width="100%" alt="Join the Discord for tips on getting more out of Atlas AI" /></a>
</p>

## Use Atlas from Claude, Cursor or any MCP client

Atlas has a built-in **MCP server**, so an AI client can work your Atlas for you: ask it to add a snipe, run a scan or list today's deals, in plain words. MCP (Model Context Protocol) is the standard way AI clients plug into other programs. It is free, it is in every download, and it needs no AI key in Atlas itself.

**What your AI client can do**

- **Snipes:** list your snipes (`vinted_watchlist_list`), add one (`vinted_watchlist_add`), change one (`vinted_watchlist_update`), delete one (`vinted_watchlist_delete`), list the marketplaces a snipe can use (`vinted_sites_list`).
- **Deals:** scan right now (`vinted_scan_now`), list the deals found (`vinted_deals_list`), show one deal in full (`vinted_deal_detail`), dismiss a deal (`vinted_dismiss_deal`), have the AI look at a deal (needs AI set up) (`vinted_evaluate_deal`), check a Vinted listing live (`vinted_item_info`).
- **Settings and status:** see how fast your snipes are scanned (`vinted_speed_status`), set quiet hours (`vinted_set_active_hours`), read or change the AI settings (your key is never shown) (`vinted_ai_settings`).

The tool names start with `vinted_` because Vinted was the first marketplace Atlas read. They work for snipes and deals on all eight. The free build has no tool that buys anything.

**Set it up in a minute**

1. Start Atlas and open **Settings > Connector**.
2. Pick your client (Claude Code, Cursor, OpenCode, Grok or Gemini) and press **Copy config**. The config is written for your computer, with your address and token already in it.
3. Paste it where your client keeps its MCP servers (Claude Code: `.mcp.json` in your project folder) and restart the client.

Two ways to connect, and what the copied config looks like:

<details open>
<summary><strong>Over the local address</strong> (Grok, Gemini and any client that connects to an MCP server by URL)</summary>

The address is `http://127.0.0.1:8780/mcp` (Settings > Connector shows yours). The token is on the same page; **Replace token** makes a new one.

```json
{
  "mcpServers": {
    "atlas": {
      "url": "http://127.0.0.1:8780/mcp",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

Gemini calls the address `httpUrl` instead of `url`; **Copy config** gets that right for you. Atlas has to be running.

</details>

<details>
<summary><strong>As a local program</strong> (Claude Code, Cursor, OpenCode)</summary>

The client starts Atlas's MCP server itself, so no token is needed. For Claude Code, Settings > Connector also shows a one-line command you can run instead of editing a file:

```bash
claude mcp add atlas -- python -m vinted_platform.mcp_server
```

The copied `.mcp.json` has the full paths for your computer filled in. Its shape:

```json
{
  "mcpServers": {
    "atlas": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "vinted_platform.mcp_server"],
      "cwd": "/path/to/atlas-oss",
      "env": { "VINTED_DB_PATH": "/path/to/atlas-oss/data/atlas_oss.db" }
    }
  }
}
```

With the downloaded app the command is the app itself: `Atlas -m vinted_platform.mcp_server`.

</details>

<details>
<summary><strong>On Windows with the downloaded <code>Atlas.exe</code></strong> (Claude Desktop, Claude Code, Cursor)</summary>

1. **Put `Atlas.exe` where it can stay.** It is one file, with nothing to unzip, and it lands in your Downloads folder. Move it to a folder of its own first, for example `C:\Users\You\Atlas\Atlas.exe`, then start it.
2. **Copy the config from Atlas.** Open **Settings > Connector**, pick your client and press **Copy config**: it has the real path on your computer in it. For Claude Desktop pick **Cursor**; Claude Desktop reads the same format.
3. **Paste it into your client**, then quit the client fully and open it again:
   - **Claude Desktop:** Settings > Developer > Edit Config. The file is `%APPDATA%\Claude\claude_desktop_config.json`.
   - **Claude Code:** `.mcp.json` in your project folder, or run `claude mcp add atlas -- "C:\Users\You\Atlas\Atlas.exe" -m vinted_platform.mcp_server`.
   - **Cursor:** `%USERPROFILE%\.cursor\mcp.json`.

If you would rather type it, this is all the config needs. In JSON every backslash is written twice; a space in the path is fine inside the quotes.

```json
{
  "mcpServers": {
    "atlas": {
      "command": "C:\\Users\\You\\Atlas\\Atlas.exe",
      "args": ["-m", "vinted_platform.mcp_server"]
    }
  }
}
```

4. **Client wants an address instead?** Use `http://127.0.0.1:8780/mcp` while Atlas is running (Settings > Connector shows the exact address and the token).
5. **Check it worked.** Your client now lists a server called `atlas` with its tools (in Claude Code: `claude mcp list`). Ask it: *"List my Atlas snipes."*

**Atlas.exe has to stay in that folder.** The config holds its full path. If you move or rename it, copy the config again from Settings > Connector.

Stuck on Windows? **[Join the Discord for step-by-step help](https://discord.gg/hNpESD4Pyn)**.

</details>

**Then just ask**

- *"Add a snipe for a Nintendo Switch OLED under $180 on Facebook Marketplace and OfferUp."*
- *"Scan now and show me the five best deals you found today."*
- *"Open the iPhone deal: is anything off about it? Dismiss the ones that say parts only."*

**Keep it safe.** The token is a password to your Atlas: anyone who has it can read and change your snipes. Do not paste it into chats or screenshots, and press **Replace token** in Settings > Connector if it gets out. Atlas listens on your own computer only (`127.0.0.1`); leave it that way unless you know what you are doing.

**[Join the Discord for step-by-step MCP setup](https://discord.gg/hNpESD4Pyn)**: say which client you use and where you got stuck.

## Why it is free

The scanner, the deal cards, the logs and the connector are free and open source under the AGPL. No account, no feature timer, no ads.

We earn money from two optional things: [Atlas AI](#atlas-ai-built-for-flipping) credit packs, for people who want photo checks and chat without setting up an AI key of their own, and [Atlas Cloud](#atlas-cloud) once it opens, for people who would rather have it hosted. If you never pay for either, Atlas still does its whole job.

Two things the free app does not do, so nobody is surprised:

- **It does not buy for you.** The main button is **Open listing**. You message the seller and pay on the marketplace.
- **It does not come with proxies.** It reads the marketplaces from your own connection. If one blocks you, slow your snipes down first; if you already have a proxy provider, paste your proxies in **Settings > Scanning**.

## Atlas Cloud

Would you rather not run anything yourself? **Atlas Cloud** will be the hosted version: we run Atlas for you, so it keeps scanning when your computer is off and there is nothing to install or update. **It is not open yet.**

| | Free app (this repository) | Atlas Cloud |
| --- | --- | --- |
| Price | Free | Paid. Not open yet |
| Where it runs | Your computer, or your own server | Our servers |
| Scans while your computer is off | Only if you [run it on a server](#run-it-around-the-clock-yourself) | Yes |
| Installing and updating | You do it | We do it |

**[Join the Discord to hear when it opens](https://discord.gg/hNpESD4Pyn)**. It will be a separate, paid service; this repository stays free and complete on its own.

## Use Atlas on your phone

Atlas installs on a phone like an app: its own icon, full screen, a tab bar along the bottom. It needs a private `https://` address to your copy, and [the phone guide](./docs/PHONE.md) shows how to set that up in a few minutes (Tailscale, or a server). The free build has no login, so never open it to the internet.

## Run it around the clock yourself

Atlas scans while it is running. To keep your own copy scanning when your computer is off, put it on a small server: **[docs/DEPLOY.md](./docs/DEPLOY.md)** covers [exe.dev](https://exe.dev) and any Linux box step by step, with one-click updates and automatic rollback from GitHub Actions. The Docker image is `ghcr.io/ethanashi/atlas-oss`.

## Your first snipe

A **snipe** is a saved search. A short tour on first launch walks you through it; you can replay it from Settings.

1. Choose your country and enter a city or ZIP code for local results.
2. Pick your marketplaces. Try `iPhone 15 Pro` with a maximum of `500 USD`.
3. Add words to skip, such as `cracked` or `parts`.
4. Save it and open **Deals** to watch matches arrive.

## Requirements

- **The downloads:** Windows 10 or 11 (64-bit), macOS 11 or newer, or x64 Linux with glibc 2.35 or newer. Nothing else to install.
- **From source:** Python 3.12 or newer. On Windows, tick "Add python.exe to PATH" in the installer. On Debian or Ubuntu you may also need `sudo apt install python3-venv`.
- **Docker:** Compose 2.24 or newer.
- An internet connection. Atlas reads the marketplaces from your own connection.
- **Optional: Node.js 18 or newer** for the browser helper. Facebook Marketplace and Mercari sometimes block plain requests; if the Logs page shows them as blocked, run `npm install` and then `npx puppeteer browsers install chrome` in this folder. The helper opens a hidden browser only to start a session and closes it straight away. It works when you run from source; it is not inside the downloaded apps or the Docker image.

## Configuration

Most settings (AI, currency, proxies, alerts) are in the app under **Settings**. The rest live in a settings file that Atlas reads on start:

- from source and Docker: `.env` next to `run.sh` (created from `.env.example` on first start);
- the downloaded apps: `settings.env` in the data folder (`%LOCALAPPDATA%\Atlas`, `~/Library/Application Support/Atlas` or `~/.local/share/atlas`).

**How fast snipes are scanned:** a new snipe is checked every 60 seconds. You can make one snipe as fast as every 15 seconds (`SELFHOST_MIN_POLL_SEC`). All snipes share 60 requests a minute (`SELFHOST_RPM_BUDGET`), so the more snipes and marketplaces you add, the less often each one is checked. Scanning faster makes it more likely a marketplace blocks you.

<details>
<summary><strong>All settings and their defaults</strong></summary>

| Setting | In `.env.example` | What it does |
| --- | --- | --- |
| **Server** | | |
| `VINTED_PORT` | `8780` | Port for the dashboard. `./run.sh 9000` or `run.bat 9000` uses another port for one run. |
| `VINTED_HOST` | `127.0.0.1` | Address the dashboard listens on. The free build has no login, so keep 127.0.0.1 unless you trust every device on your network. |
| `VINTED_DATA_DIR` | `./data` (commented out) | Folder for the database and caches. |
| `VINTED_DB_PATH` | `./data/atlas_oss.db` (commented out) | SQLite database file. |
| `VINTED_PUBLIC_URL` | `http://127.0.0.1:8780` (commented out) | Address Atlas uses in links it builds (for example the MCP URL). Set it if you open Atlas through another address. |
| `ATLAS_SOURCE_URL` | `https://github.com/ethanashi/atlas-oss` | Where people using your copy can get its source code (the in-app Source code link). If you run a changed copy for other people, point this at your changed source. |
| **Scanning** | | |
| `VINTED_NO_BG` | `0` | Set to 1 to turn off background scanning; only Scan now will search. |
| `VINTED_BG_TICK_SEC` | `15` | How often, in seconds, the scanner wakes up to run snipes that are due. Minimum 10; 30 when unset. |
| `SELFHOST_MIN_POLL_SEC` | `15` | Fastest any one snipe may be scanned, in seconds. 10 when unset. New snipes start at 60. |
| `SELFHOST_RPM_BUDGET` | `60` | Requests per minute shared by all snipes. Each marketplace a snipe searches is one request, so with many snipes each one is scanned less often. |
| `VINTED_CATALOG_CACHE_TTL_SEC` | `15` | Seconds an identical search result is reused between snipes. |
| `VINTED_PROXY_LIST` | (empty) | Optional proxies, comma separated, as http://user:pass@host:port. You can also paste them in Settings > Scanning. |
| `ATLAS_FX_FETCH` | `1` | Set to 0 to stop downloading daily exchange rates (ECB reference rates); built-in rates are used instead. |
| **AI (optional)** | | |
| `IN_HOUSE_LLM_API_KEY` | (empty) | Fallback API key for photo checks and chat, used only when no AI is set up in Settings > AI model. |
| `IN_HOUSE_LLM_BASE_URL` | `https://openrouter.ai/api/v1` | OpenAI-compatible endpoint for the fallback key. |
| `IN_HOUSE_LLM_MODEL` | `deepseek/deepseek-chat` | Chat model for the fallback key. |
| `IN_HOUSE_VISION_MODEL` | `google/gemini-2.5-flash-lite` | Model for photo checks with the fallback key. It must accept images. |
| `ATLAS_AI_BASE_URL` | `https://api.resellatlas.com/v1` (commented out) | Atlas AI service address. Only change it if told to. |
| **Advanced** | | |
| `VINTED_USER_ID` | `usr_selfhost` (commented out) | Force a user id for local stdio MCP runs. |

</details>

## Troubleshooting

Start with the **Logs** page. The top rows show each marketplace as Working or Blocked with its last error; below is every event, newest first.

| Problem | What to do |
| --- | --- |
| Windows says "Windows protected your PC" | The download is not code-signed yet. **More info**, then **Run anyway**. |
| macOS says Atlas cannot be opened | The app is not notarised yet. **System Settings > Privacy & Security > Open Anyway** (see [Quick start](#macos)). |
| Linux says "Permission denied" | `chmod +x Atlas`, then `./Atlas`. |
| The Atlas window says it could not start | Open `atlas.log` in the data folder (see [Quick start](#quick-start)) and share it. |
| `Python 3.12 or newer is required` | Install Python from python.org, then run the launcher again. |
| Port 8780 is already in use | The downloaded apps pick the next free port by themselves. From source: `./run.sh 8790` (or `run.bat 8790`). |
| A marketplace shows Blocked | Slow the snipe down. For Facebook and Mercari, install the browser helper (see Requirements). Respect any limits shown by the marketplace. |
| No deals appear | Check the snipe's max price, location and marketplaces, then press Scan now and read the Logs page. |
| Photo checks stopped | The daily limit was reached or Atlas AI credits ran out. The Logs page says which. |
| Package install failed | Delete the `.venv` folder and run the launcher again. |

**Still stuck? [Join the Discord for help](https://discord.gg/hNpESD4Pyn)**: press **Copy for Discord** on the Logs page and paste it there. Secrets are removed first.

<p align="center">
  <a href="https://discord.gg/hNpESD4Pyn"><img src="./assets/discord-help.png" width="100%" alt="Stuck? Join the Discord for help: paste your Logs and we'll help you fix it" /></a>
</p>

## Updating

- **The downloads:** get the newer one from the [releases page](https://github.com/ethanashi/atlas-oss/releases/latest) and use it instead of the old one. Your data stays where it is.
- **From source:** `git pull`, then `./run.sh` or `run.bat`. Packages are reinstalled only when they changed.
- **Docker:** `git pull && docker compose up -d --build`.

From source your snipes and deals are in `data/atlas_oss.db` (Docker: the `atlas_oss_data` volume). Copy that file somewhere safe before a big update.

## Community and support

**[Join the Discord for help, guides and updates](https://discord.gg/hNpESD4Pyn)**: it is where filters get swapped, finds get shown off and setup problems get sorted out.

- **Stuck?** In Atlas open **Logs**, press **Copy for Discord**, and paste the result with one line about what you expected. Keys, passwords, proxies, cookies, emails and phone numbers are removed before the text is copied.
- **Tuning a search?** Share the marketplace, your search words and your max price.
- **Found a bug?** Discord is quickest; [issues](https://github.com/ethanashi/atlas-oss/issues) work too.

## Contributing

Bug reports, ideas and pull requests are welcome. **[CONTRIBUTING.md](./CONTRIBUTING.md)** has the five-minute setup and how changes get merged; the short version is keep it small and say what you tested. Everyone taking part follows the [code of conduct](./CODE_OF_CONDUCT.md).

**Planning something big? [Join the Discord to talk it through first](https://discord.gg/hNpESD4Pyn)**, before you write a large pull request.

## Security

Found a way to read someone's keys, cookies or data, or to make Atlas do something it should not? **Please do not open a public issue.** Report it privately as described in **[SECURITY.md](./SECURITY.md)**.

## Licence

Copyright (C) 2026 Atlas contributors

Atlas is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License, version 3 only (SPDX: `AGPL-3.0-only`). It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY. The full text is in [`LICENSE`](./LICENSE).

In plain words: you may use, study, change and share Atlas, at home or at work, for free.

**If you host it for other people:** the AGPL asks one thing more than most licences. When people use your copy over a network, you must offer them the source code of the version you run, changes included, under this same licence. Atlas has a **View source** link in Settings for exactly this; it points to `ATLAS_SOURCE_URL`, so if you run a changed copy for others, point that setting at your changed source.

Third-party code and assets are listed in [`THIRD_PARTY_NOTICES.md`](./THIRD_PARTY_NOTICES.md); the photos inside the example screenshots are credited in [`assets/CREDITS.md`](./assets/CREDITS.md). Marketplace names are trademarks of their owners; Atlas is not affiliated with or endorsed by them. Discord is a trademark of Discord Inc.

The hosted services (Atlas AI, Atlas Cloud and their billing) are separate. They are not in this repository and are not covered by this licence.

**Earlier versions.** This repository used to hold FBM Sniper Community. Its versions, up to the tag `fbm-sniper-final`, were released under the MIT licence and remain available under it on the [`legacy-fbm-sniper`](https://github.com/ethanashi/atlas-oss/tree/legacy-fbm-sniper) branch. Atlas 3.0 and later are `AGPL-3.0-only`. See [`NOTICE`](./NOTICE).

## Your responsibility

Reading marketplaces automatically may be against a marketplace's terms of use. You are responsible for following each marketplace's terms and the law where you live, and for what you buy. Keep scan speeds reasonable. Atlas does not promise that you will find deals or make money.

---

<p align="center">
  <img src="./assets/atlas-mark.svg" width="56" alt="Atlas" />
</p>

<p align="center"><a href="https://github.com/ethanashi/atlas-oss/stargazers"><img src="https://img.shields.io/github/stars/ethanashi/atlas-oss?style=for-the-badge&logo=github&label=Star%20Atlas&color=f5c542" alt="Star Atlas on GitHub" /></a></p>

<p align="center">If Atlas found you a deal, **[star the repository](https://github.com/ethanashi/atlas-oss)**: it is how other flippers find it. Then [come and show us what you found](https://discord.gg/hNpESD4Pyn).</p>

<p align="center">
  <a href="https://discord.gg/hNpESD4Pyn"><img src="./assets/discord-footer.png" width="100%" alt="Join the Discord for help, guides and updates" /></a>
</p>
