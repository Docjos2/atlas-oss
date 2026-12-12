# Atlas Vinted — Flipping & Speed Playbook

Paste into Discord `#start-here` or link from the app. No theory, no fluff.

**The loop:** Watch → Comp → Grade → Buy. Atlas does all four. Your job is to set the rules and keep the guardrails on.

---

## 1. How the 3-Layer Edge Works

**Layer 1 — 60–90s polling catches the drop before casual buyers.**
Watchlists poll on a rolling budget (not a fixed sleep timer), so fresh listings land in your queue in roughly 60–90 seconds on a normal Pro setup — faster with Turbo. The shared catalog cache means users watching the same query don't burn separate upstream hits. Underpriced items get graded and surfaced while the casual buyer is still scrolling.

**Layer 2 — eBay Sold Comps calculate real net profit.**
We use **completed, sold buys only** — never active asking prices, never "listed for $X" wishful thinking. Atlas pulls sold samples, takes the median, subtracts the resale fee (default **13.25%**, `EBAY_FEE_PCT`) plus listing/shipping costs, and shows the **net profit** and required minimum (`min_profit`). Needs at least **3 sold samples** (`EBAY_MIN_SOLD_SAMPLES`) before we trust the number; comps cached for 48h. No comps, no confident profit number, no buy.

**Layer 3 — 1-Credit AI Vision Grading checks the actual photos.**
Text is untrusted seller copy. The vision model (`google/gemini-2.5-flash-lite`) looks at the **real listing photos** against your plain-language A/B/C/D rubric **before you buy**: is it the item claimed, is it authentic, what grade is the condition, are there red flags? Each photo-backed check costs **1 credit** from the server-side pool. Fake, locked, damaged, parts-only or photo-mismatch = never an auto-buy.

> Speed finds it. Sold comps price it. Vision stops you from buying a lie.

---

## 2. Speed Budget Explained (elastic RPM)

RPM = **requests per minute**, a *total* budget shared by all your active watchlists — not a promise that every watchlist refreshes every minute.

| Tier | Budget | Watchlists | Rough cadence |
|---|---|---|---|
| Free | 1 RPM | up to 2 | ~2 min per watchlist |
| Pro | 12 RPM | up to 50 | **~60s across 12 watchlists**; add more and each one slows smoothly (24 → ~2 min, 50 → ~4 min) |
| Turbo | 45 RPM | up to 100 | **~15–30s** on normal sets; scales smoothly as you add watchlists |

- **Elastic, not cliff-edged:** the budget divides across active watchlists. Adding a watchlist stretches everyone's interval a little — no sudden hard stop, no "slot full" error. Min-poll floors (`PRO_MIN_POLL_SEC=30`, `TURBO_MIN_POLL_SEC=15`) only stop bursts that are too fast for a single watchlist.
- **Priority = 2× pinning:** flag a watchlist **Priority** to give it roughly double the poll share. Pin the 1–3 drops you would actually buy *right now*. Pin everything and you have pinned nothing.
- **Sleep hours (customizable anytime):** polling, AI checks, and autobuy pause outside your awake window (e.g. `07:00 → 23:00`, or overnight shifts like `09:00 → 01:00`). This prevents wasted credits and surprise 3am purchases while keeping proxy speeds fast for everyone during peak hours. You can change your window or timezone anytime under **Agent & Credits → Sleep / active hours** (or tap the top-bar `AWAKE / SLEEPING` pill). Even while sleeping, if the shared catalog cache already has a fresh result for your *exact* search, matching deals drop quietly into your morning feed for 0 credits — without ever sharing your private watchlists with anyone else.
- **Shared cache:** duplicate queries across users share one upstream catalog hit, so your RPM goes further.
- Tune it in `.env` with `FREE_RPM_BUDGET`, `PRO_RPM_BUDGET`, `TURBO_RPM_BUDGET`, `TURBO_MAX_WATCHLISTS`, `TURBO_MIN_POLL_SEC`.

**Rule of thumb:** fewer, sharper watchlists + Priority on the hottest = faster hits than 50 vague searches.

---

## 3. How to Write Killer Plain-Language A/B/C/D Rubrics

Paste one into a watchlist's **Grading rubric** field. Write it like you're telling a sharp friend what to look for in the photos. Grade the **item in the photos**, not the seller's adjectives. Always include a **HARD REJECT** line — that line is what protects autobuy.

Structure: `A = ready to flip` · `B = buy at the right price` · `C = only if cheap` · `D = pass` · `HARD REJECT = never autobuy`.

### Vintage Streetwear / Carhartt

```
A — Main label, care tag and any model/era tag are legible in the photos and match the claimed item; no holes, stains, odor or heavy pilling; zips/buttons/snaps all work; pit-to-pit and length measurements shown.
B — Same authentic model; light honest wear or one small faint mark photographed close up; measurements present; no structural damage.
C — Generic or vague listing, light fading/pilling, small marks, missing measurements; only worth it well under clean comps.
D — Heavy wear: holes, stains, broken zip, strong odor, major discoloration, or tag photos missing on a branded item.
HARD REJECT — replica/counterfeit signs, "fits like X" with no measurements on a size-critical piece, repaired or altered items, accessory/bundle-only, photos that don't show the actual jacket.
```

### Sneakers

```
A — Clear photos of BOTH shoes, size tag legible, original laces, clean uppers, good tread, no yellowing or cracked midsole; box/extras shown if claimed.
B — Light wear: minor creasing or scuffs, clean soles, size tag visible, all parts present; box not required if stated.
C — Visible yellowing, worn laces, dirt, mild sole wear or missing extras; price must be far below clean sold comps.
D — Cracked or separated sole, heavy dirt, odor, one shoe only, unreadable size tag.
HARD REJECT — fake/rep indicators, stock or resale-site photos instead of the actual pair, mismatched sizes, "no tag photo", sole swaps, or "message for size".
```

### Electronics / Headphones / Consoles

```
A — Real photos of the device powered on, model/serial visible, clean ports, all cables/chargers/controllers present, battery health or condition shown, no cracks or water damage.
B — Light scuffs, retail box missing but every essential accessory included, fully tested and working.
C — Heavy cosmetic wear, one accessory short, battery life unknown, "tested briefly" only; needs a big discount.
D — Cracked screen, sticky/broken buttons, water damage, "for parts", no power-on photo.
HARD REJECT — iCloud/activation/account lock, carrier lock not disclosed, wiped serial, "untested / sold as seen", stock photos only, or a description asking you to take their word for it.
```

### Pokémon / TCG

```
A — Sharp corners, clean edges, well-centered, no whitening or print lines; clear front AND back photos; correct set symbol/number; sleeved/toploaded; graded slab label matches the card.
B — Minor corner softening or one faint print line, still looks pack-fresh; both sides photographed; correct set.
C — Visible whitening, light bends or surface scratches, played but complete; only at a steep discount.
D — Creases, water damage, tears, heavy bends, missing cards from a deck/set, or condition only described in text.
HARD REJECT — wrong holo pattern/counterfeit signs, fake slab, no back photo, "read description for condition", resealed packs, bulk/unsorted lots sold as a single card.
```

**Rubric tips:** name what must be *visible in a photo*, not what the seller says. Keep hard rejects absolute. Revisit a rubric after any bad buy — one line added beats one lesson relearned.

---

## 4. Autobuy Safety Checklist

Copy this into your setup notes. Do not skip a box.

- [ ] **Dry Run ON for 24h.** Global dry run + account dry run. Let it find deals, grade them, hold them — but buy nothing. Read `/api/audit` at the end of the day.
- [ ] **Conservative daily spend cap** on every account. Start at what you can afford to lose this month, not what you hope to flip. Cap is in your local currency and enforced before every buy.
- [ ] **`min_profit` floor** on each buy-enabled watchlist. No comp → no buy. Set it above Vinted fees + postage + your time. Thin margins are how flippers go broke.
- [ ] **Sleep hours active.** Awake window only (e.g. `07:00 → 23:00`). Night-time scans and buys stay paused; check the status pill says **AWAKE** when you expect action.
- [ ] **Fresh cookies, pasted cleanly.** Export cookies from a *currently logged-in* browser session on the matching regional domain (Cookie-Editor → Export JSON, or the full `Cookie:` header). No whitespace, no stale exports, no other account's cookies. Tap **Test session**; only trade when it's green. Re-paste when sessions die.
- [ ] **Buy locks on.** One item can't be double-bought across watchlists or accounts.
- [ ] **Then, and only then:** turn Dry Run off for one watchlist, one account, small cap. Watch a few real buys before scaling up.

> Speed is a weapon; safety is the trigger guard. Keep the guard on until you know exactly what the weapon does.

---

## 5. Connecting OpenCode / Claude via Remote MCP — 3-Step Quickstart

1. **Get the endpoint + token.** In the app: **Agent & Credits → Connect OpenCode**. Copy your `vp_mcp_…` token and the personalized config (`GET /api/opencode/config`). Hosted installs must set `VINTED_PUBLIC_URL` to the real HTTPS origin; `127.0.0.1` won't work for a remote client. Rotate the token any time from the same screen.
2. **Drop it into your agent.**
   - **OpenCode** — save the copied config as `opencode.json` at your project root:
     ```json
     {
       "$schema": "https://opencode.ai/config.json",
       "mcp": {
         "atlas-vinted": {
           "type": "remote",
           "url": "https://YOUR_HOST/mcp",
           "enabled": true,
           "headers": { "Authorization": "Bearer vp_mcp_…" }
         }
       }
     }
     ```
   - **Claude Code** — one command:
     ```bash
     claude mcp add --transport http atlas-vinted https://YOUR_HOST/mcp \
       --header "Authorization: Bearer vp_mcp_…"
     ```
3. **Verify with a read-only call.** Ask your agent: *"List my watchlists and check `/api/health`."* If it answers, you're live — next ask it to scan a watchlist and summarize the top graded deals. Every token is pinned to one tenant; rotate immediately if it leaks.

---

**Setup order recap:** cookies → caps + dry run → rubrics + `min_profit` → sold comp key → 24h dry run → Priority pinning → go live.
