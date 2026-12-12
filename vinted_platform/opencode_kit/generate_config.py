#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Generate an OpenCode config wired to the Atlas Vinted MCP server.

Two modes:

  remote  Streamable HTTP MCP endpoint + per-user Bearer token
          (for cloud agents / any machine that can reach your deployment).
  stdio   OpenCode spawns ``atlas_mcp.py`` locally with this machine's DB.

Examples
--------
  # remote (cloud/OpenCode agent talking to your deployment)
  python vinted_platform/opencode_kit/generate_config.py \
      --url https://vinted-mcp.example.com/ \
      --token vp_mcp_<your-token> \
      --out opencode.json

  # local stdio agent (no network, no token)
  python vinted_platform/opencode_kit/generate_config.py --mode stdio --out opencode.json

  # print instead of writing
  python vinted_platform/opencode_kit/generate_config.py --url ... --token ... --print

``build_opencode_config()`` is importable so the dashboard (``app.py``) can hand
users the exact config to paste::

    from vinted_platform.opencode_kit.generate_config import build_opencode_config
    cfg = build_opencode_config("https://host/", "vp_mcp_...", mode="remote")
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

KIT_DIR = Path(__file__).resolve().parent
PROMPT_PATH = KIT_DIR / "vinted_sniper_prompt.md"
TEMPLATE_PATH = KIT_DIR / "opencode.json.template"
PLATFORM_DIR = KIT_DIR.parent
PROJECT_ROOT = PLATFORM_DIR.parent
DEFAULT_SCRIPT = PROJECT_ROOT / "atlas_mcp.py"
DEFAULT_PYTHON = PROJECT_ROOT / ".venv" / "bin" / "python"
DEFAULT_MODEL = "openrouter/deepseek/deepseek-chat"
SCHEMA_URL = "https://opencode.ai/config.json"

AGENT_DESCRIPTION = (
    "Autonomous Vinted deal reviewer: pulls new deals, verifies them live, "
    "evaluates authenticity/condition/margin via AI photo grading, then flags or dismisses "
    "within the user's price caps and dry-run settings."
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _normalize_url(url: str) -> str:
    """Normalize an MCP endpoint URL (endpoint lives at the server root)."""
    raw = (url or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    if "://" not in raw:
        host = raw.split("/", 1)[0]
        scheme = "http" if host.split(":")[0] in ("localhost", "127.0.0.1", "0.0.0.0") else "https"
        raw = f"{scheme}://{raw}"
    base, _, rest = raw.partition("://")
    host_path = rest.rstrip("/")
    return f"{base}://{host_path}/"


def _json_escape(value: str) -> str:
    """Escape a value for safe substitution inside a JSON string literal."""
    return json.dumps(value)[1:-1]


def _strip_comment_lines(text: str) -> str:
    """Drop whole-line ``//`` comments from the template (URLs are untouched)."""
    out: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("//"):
            continue
        out.append(line)
    return "\n".join(out)


def _render_template(mcp_url: str, mcp_token: str, prompt_path: str) -> dict[str, Any] | None:
    """Render ``opencode.json.template`` into a dict, or None if unavailable."""
    try:
        text = TEMPLATE_PATH.read_text(encoding="utf-8")
    except OSError:
        return None
    rendered = (
        _strip_comment_lines(text)
        .replace("{{MCP_URL}}", _json_escape(mcp_url))
        .replace("{{MCP_TOKEN}}", _json_escape(mcp_token))
        .replace("{{PROMPT_PATH}}", _json_escape(prompt_path))
    )
    try:
        cfg = json.loads(rendered)
    except json.JSONDecodeError:
        return None
    if not isinstance(cfg, dict) or "mcp" not in cfg:
        return None
    return cfg


def _prompt_file(prompt_path: Path | None) -> str:
    p = Path(prompt_path) if prompt_path else PROMPT_PATH
    return str(p.resolve())


# --------------------------------------------------------------------------- #
# public API (reused by app.py)
# --------------------------------------------------------------------------- #
def build_opencode_config(
    mcp_url: str,
    mcp_token: str,
    mode: str = "remote",
    *,
    model: str = DEFAULT_MODEL,
    prompt_path: str | Path | None = None,
    include_agent: bool = True,
    python_bin: str | Path | None = None,
    script_path: str | Path | None = None,
    db_path: str | Path | None = None,
    user_id: str | None = None,
    use_template: bool = True,
) -> dict[str, Any]:
    """Build a ready-to-write OpenCode config dict for the Atlas Vinted MCP server.

    Args:
        mcp_url: Remote MCP endpoint (server root), e.g. ``https://host/``.
        mcp_token: The user's ``vp_mcp_...`` token. Empty in selfhost mode is ok
            (the server then falls back to the local self-host user).
        mode: ``"remote"`` (Streamable HTTP + Bearer) or ``"stdio"`` (spawn
            ``atlas_mcp.py`` locally).
        model: OpenCode model id used by the agent.
        prompt_path: Path to the sniper prompt; defaults to the kit file.
        include_agent: Add the ``vinted-sniper`` primary agent block.
        python_bin: Interpreter used in stdio mode (defaults to ``.venv/bin/python``).
        script_path: ``atlas_mcp.py`` path used in stdio mode.
        db_path: Optional DB path exposed to the stdio child process.
        user_id: Optional ``VINTED_USER_ID`` exposed to the stdio child process.
        use_template: Prefer rendering ``opencode.json.template`` when it parses.

    Returns:
        A JSON-serializable dict matching the OpenCode config schema.
    """
    mode = (mode or "remote").strip().lower()
    if mode not in ("remote", "stdio"):
        raise ValueError("mode must be 'remote' or 'stdio'")

    prompt = _prompt_file(Path(prompt_path) if prompt_path else None)
    url = _normalize_url(mcp_url) if mcp_url else ""
    token = (mcp_token or "").strip()

    if mode == "remote":
        if not url:
            raise ValueError("mcp_url is required in remote mode")
        cfg = _render_template(url, token, prompt) if use_template else None
        if cfg is None:
            server: dict[str, Any] = {"type": "remote", "url": url, "enabled": True}
            if token:
                server["headers"] = {"Authorization": f"Bearer {token}"}
            cfg = {"$schema": SCHEMA_URL, "mcp": {"vinted": server}}
            if Path(prompt).is_file():
                cfg["instructions"] = [prompt]
            if include_agent:
                cfg["agent"] = {
                    "vinted-sniper": {
                        "description": AGENT_DESCRIPTION,
                        "mode": "primary",
                        "prompt": prompt,
                    }
                }
        cfg["model"] = model
        agent = cfg.setdefault("agent", {}) if include_agent else cfg.get("agent")
        if include_agent and isinstance(agent, dict):
            entry = agent.setdefault("vinted-sniper", {})
            entry["description"] = AGENT_DESCRIPTION
            entry["mode"] = "primary"
            entry["prompt"] = prompt
            entry["model"] = model
            entry["tools"] = {"vinted_*": True}
        elif not include_agent:
            cfg.pop("agent", None)
        if isinstance(cfg["mcp"]["vinted"], dict):
            srv = cfg["mcp"]["vinted"]
            srv["type"] = "remote"
            srv["url"] = url
            srv["enabled"] = True
            if token:
                srv["headers"] = {"Authorization": f"Bearer {token}"}
            else:
                srv.pop("headers", None)
        return cfg

    # ---- stdio (local) -----------------------------------------------------
    py = str(Path(python_bin).resolve()) if python_bin else str(DEFAULT_PYTHON)
    script = str(Path(script_path).resolve()) if script_path else str(DEFAULT_SCRIPT)
    environment: dict[str, str] = {}
    if user_id:
        environment["VINTED_USER_ID"] = str(user_id)
    if db_path:
        environment["VINTED_DB_PATH"] = str(Path(db_path).resolve())
    environment.setdefault("VINTED_MODE", "selfhost")

    server = {
        "type": "local",
        "command": [py, script],
        "enabled": True,
        "environment": environment,
    }
    cfg = {"$schema": SCHEMA_URL, "model": model, "mcp": {"vinted": server}}
    if Path(prompt).is_file():
        cfg["instructions"] = [prompt]
    if include_agent:
        cfg["agent"] = {
            "vinted-sniper": {
                "description": AGENT_DESCRIPTION,
                "mode": "primary",
                "model": model,
                "prompt": prompt,
                "tools": {"vinted_*": True},
            }
        }
    return cfg


def write_config(config: dict[str, Any], out_path: str | Path) -> Path:
    """Write the config to ``out_path`` (pretty JSON) and return the path."""
    p = Path(out_path).expanduser()
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="generate_config",
        description="Generate an OpenCode config for the Atlas Vinted MCP server.",
    )
    parser.add_argument("--url", default="", help="Remote MCP URL (server root), e.g. https://host/")
    parser.add_argument("--token", default="", help="Per-user MCP token (vp_mcp_...)")
    parser.add_argument(
        "--mode", choices=("remote", "stdio"), default="remote", help="remote (default) or stdio"
    )
    parser.add_argument("--out", default="opencode.json", help="Output path (default opencode.json)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"OpenCode model id (default {DEFAULT_MODEL})")
    parser.add_argument("--print", dest="print_only", action="store_true", help="Print to stdout, do not write")
    parser.add_argument("--no-agent", action="store_true", help="Omit the vinted-sniper agent block")
    parser.add_argument("--user-id", default="", help="stdio mode: VINTED_USER_ID for the child process")
    parser.add_argument("--db-path", default="", help="stdio mode: VINTED_DB_PATH for the child process")
    parser.add_argument("--python", default="", help="stdio mode: interpreter path")
    parser.add_argument("--script", default="", help="stdio mode: atlas_mcp.py path")
    args = parser.parse_args(argv)

    if args.mode == "remote" and not args.url:
        parser.error("--url is required in remote mode (e.g. https://vinted-mcp.example.com/)")
    if args.mode == "remote" and not args.token:
        print(
            "warning: no --token given; the config will have no Authorization header "
            "(only works against a selfhost-mode server)",
            file=sys.stderr,
        )

    try:
        cfg = build_opencode_config(
            args.url,
            args.token,
            mode=args.mode,
            model=args.model,
            include_agent=not args.no_agent,
            python_bin=args.python or None,
            script_path=args.script or None,
            db_path=args.db_path or None,
            user_id=args.user_id or None,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(cfg, indent=2, ensure_ascii=False)
    if args.print_only:
        print(text)
        return 0

    path = write_config(cfg, args.out)
    server = cfg["mcp"]["vinted"]
    target = server.get("url") or " ".join(server.get("command") or [])
    print(
        f"wrote {path}\n"
        f"  mode    : {args.mode}\n"
        f"  server  : {target}\n"
        f"  auth    : {'Bearer token' if server.get('headers') else 'none (selfhost)'}\n"
        f"  prompt  : {_prompt_file(None)}\n"
        f"  tools   : vinted_watchlist_*, vinted_deals_list, vinted_deal_detail, "
        f"vinted_sites_list, vinted_item_info, vinted_evaluate_deal, vinted_speed_status, ...",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
