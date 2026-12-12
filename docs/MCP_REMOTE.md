# Use Atlas from Claude and DeepSeek on your phone (remote MCP)

Atlas has an MCP connector, so an AI assistant can add snipes, scan Marktplaats (and the other seven marketplaces) and list deals when you ask. This guide makes that connector reachable from your phone, with no computer of your own needed beyond a small server.

> **A connector address is a password.** The link you give your assistant carries a secret token. Anyone who has the link can read and change your snipes. The rules below keep the rest of Atlas (which has no login) off the internet, and the connector refuses every request without a valid token.

## How it fits together

- Claude's connectors are called **from Anthropic's servers**, not from your phone. So the address must be a public `https://` address. A private Tailscale or home address will not work for Claude.
- Only the connector is exposed, never the Atlas web app. The connector runs as its own small process on its own port, with a token required on every request.
- The connector scans when you ask ("scan now"). For around-the-clock scanning, also run the full Atlas on the same server ([DEPLOY.md](./DEPLOY.md)) and keep its port private. Both use the same database.

## 1. Start the connector on a server

On a Linux server (see [DEPLOY.md](./DEPLOY.md) for ways to get one), with Python 3.12 or newer:

```bash
git clone https://github.com/Docjos2/atlas-oss.git && cd atlas-oss
git checkout claude/friendly-sagan-a18hbs      # until Marktplaats is merged
python3 -m venv .venv && .venv/bin/pip install -r vinted_platform/requirements.txt
.venv/bin/python -m vinted_platform.mcp_server --transport http --host 127.0.0.1 --port 8781 --require-token
```

`--require-token` makes the connector reject any request without the token. It is also switched on by itself when `--host` is anything other than `127.0.0.1` or `localhost`. You can set `ATLAS_MCP_REQUIRE_TOKEN=1` instead of the flag.

Print your token (once, on the server):

```bash
.venv/bin/python -m vinted_platform.mcp_server --show-token
```

## 2. Give it a public https address

Point one of these at port **8781** (the connector), never at 8780 (the web app):

- **Tailscale Funnel:** `tailscale funnel --bg 8781`
- **Cloudflare Tunnel:** `cloudflared tunnel --url http://127.0.0.1:8781` (the quick tunnel's address changes each time it restarts; a named tunnel on your own domain stays fixed)
- **exe.dev:** `ssh exe.dev share port atlas 8781`, then `ssh exe.dev share set-public atlas`. This is safe only because the connector itself requires the token, and only if nothing else is shared on that VM.

Check it from your phone's browser: `https://<your-address>/healthz` should answer `{"ok": true, ...}`. Opening `https://<your-address>/` without a token should answer 401.

Your connector address is then:

```
https://<your-address>/?token=<your-token>
```

## 3. Add it to Claude

1. In a browser, open **claude.ai > Settings > Connectors > Add custom connector**.
2. Name it `Atlas` and paste the connector address, with the token on the end.
3. Open the Claude app on your phone. The connector is part of your account, so it shows up there. Turn it on for a chat and ask: *"List my Atlas snipes."*

Custom connectors may need a paid Claude plan, and the menu names change now and then. If you cannot find it, search Claude's help for "custom connector".

Then just ask, for example:

- *"Add a snipe for an iPhone 13 under 300 euro on Marktplaats near Utrecht, 25 km."*
- *"Scan now and show me the best deals."*

## 4. DeepSeek

DeepSeek's own chat app does not have a place to add MCP connectors. DeepSeek models are used through an app that supports MCP and lets you bring a DeepSeek API key (for example Cherry Studio, Chatbox or LibreChat; check that the one you pick supports MCP "Streamable HTTP" servers and runs where you need it). In that app's MCP settings add a server:

- **Type:** Streamable HTTP
- **URL:** `https://<your-address>/?token=<your-token>`

If the client wants a header instead of a URL token, use `Authorization: Bearer <your-token>`. Both are accepted.

## If the link leaks

Make a new token on the server. The old link stops working at once:

```bash
.venv/bin/python -m vinted_platform.mcp_server --rotate-token
```

Then update the connector address in Claude and in your DeepSeek app.

## Troubleshooting

- **401 on every request:** the token is missing or old. Print it again with `--show-token`.
- **Claude says it cannot connect:** the address is not public, or the tunnel is down. Test `/healthz` from your phone on mobile data.
- **Tools list is empty in your app:** the app may need the `/` at the end of the address before `?token=`.

Not tested here: the tunnels, a real Claude phone connector and a DeepSeek client. What was tested: the connector over HTTP with the token in the URL, rejection without it, and a Marktplaats snipe, scan and deal list through it.
