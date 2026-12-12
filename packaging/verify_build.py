#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Check a packaged Atlas build the way a person would use it. No dependencies.

    python packaging/verify_build.py dist/Atlas.exe [expected-version]
    python packaging/verify_build.py dist/Atlas.app [expected-version]
    python packaging/verify_build.py dist/Atlas     [expected-version]

It runs the built program from an empty folder, away from the source, and fails
unless all of this holds:

  1. it reports the expected version,
  2. its self-test passes with a throwaway profile, and the database lands in the
     per-user data folder (never next to the program),
  3. started normally (no browser), it answers its health check, serves the app
     page, and serves every file of the web interface (onboarding included)
     byte for byte from inside the package,
  4. the local AI tool server (MCP) really answers a client: over HTTP at /mcp
     (handshake, tool list, one read-only call; a session, if one is ever
     handed out, is closed with DELETE as a client would), and as a local program started
     from the very setup the app hands out in Settings > Connector, both beside
     the running app and after it has quit; that setup names the real program in
     a folder with a space in its name, never a temporary folder; nothing but
     JSON-RPC is written to standard output; no buying tool is offered,
  5. ``--stop`` shuts it down cleanly: exit code 0, lock file gone, port closed
     (the time it took is printed; on a failure the app's own log is shown),
  6. nothing was written next to the program,
  7. where a display exists (macOS, or ATLAS_VERIFY_WINDOW=1), the small status
     window opens and closes,
  8. Atlas.app links nothing outside itself and runs on the macOS version it promises.

Run it from the repository root: it compares what is served with vinted_platform/static.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STATIC = REPO / "vinted_platform" / "static"


def fail(message: str) -> "None":
    print(f"FAILED: {message}")
    raise SystemExit(1)


def executable_of(built: Path) -> Path:
    """The program inside the build: Atlas.app holds it in Contents/MacOS."""
    if built.suffix == ".app":
        return built / "Contents" / "MacOS" / "Atlas"
    return built


def profile_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in [k for k in env if k.startswith(("VINTED_", "ATLAS_"))]:
        env.pop(key)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(home / "AppData" / "Local"),
                "APPDATA": str(home / "AppData" / "Roaming"), "XDG_DATA_HOME": str(home / ".local" / "share"),
                "ATLAS_FX_FETCH": "0", "VINTED_NO_BG": "1"})
    return env


def expected_data_dir(home: Path) -> Path:
    if sys.platform.startswith("win"):
        return home / "AppData" / "Local" / "Atlas"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Atlas"
    return home / ".local" / "share" / "atlas"


def run(cmd: list[str], env: dict[str, str], cwd: Path, timeout: int = 240) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)


def last_json(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return {}


def fetch(url: str, timeout: float = 10.0) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - local URL
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (OSError, urllib.error.URLError):
        return 0, b""


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def tree_listing(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*")} if folder.is_dir() else {folder.name}


# ---- The AI tool server (MCP): prove a client can really talk to the build ----

MCP_PROTOCOL = "2025-03-26"
MCP_CLIENT = {"name": "atlas-build-check", "version": "1"}
# Buying and store automation belong to Atlas Cloud; none of it may be offered here.
MCP_FORBIDDEN_TOOL = re.compile(r"_hold\b|_fire\b|_buy\b|autobuy|ebay|dropship|_cj_|checkout|spend|_locks?_|dry_run", re.I)
# No tool the free build offers may describe buying, spend caps, buy locks or live money.
MCP_BUYING_WORDS = re.compile(
    r"\bbuy(?:s|ing)?\b|\bbought\b|autobuy|\bspend\b|live money|money moves|dry[_ -]?run|buy[_ ]locks?|daily[_ ](?:spend[_ ])?cap|purchas", re.I)
MCP_READ_ONLY_TOOL = "vinted_watchlist_list"


def source_mcp_tools() -> set[str]:
    """The tools the shipped server defines, read from its source."""
    tree = ast.parse((STATIC.parent / "mcp_server.py").read_text(encoding="utf-8"))
    return {
        node.name for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(ast.unparse(d).split("(")[0].endswith("tool") for d in node.decorator_list)
    }


def check_tools(tools: list[dict], where: str) -> list[str]:
    """The tool list a client sees: names, descriptions and argument names."""
    names = sorted(str(t.get("name", "")) for t in tools)
    for tool in tools:
        args = " ".join((tool.get("inputSchema") or {}).get("properties", {}) or {})
        found = MCP_BUYING_WORDS.search(f"{tool.get('description') or ''} {args}")
        if found:
            fail(f"{where}: the tool {tool.get('name')} offers or describes buying ({found.group(0)!r}); the free build never buys")
    check_tool_list(names, where)
    return names


def check_tool_list(names: list[str], where: str) -> None:
    wanted = source_mcp_tools()
    if len(names) < 8:
        fail(f"{where}: only {len(names)} tools listed: {names}")
    bad = [n for n in names if MCP_FORBIDDEN_TOOL.search(n)]
    if bad:
        fail(f"{where}: buying or store tools are offered by the free build: {bad}")
    if set(names) != wanted:
        fail(f"{where}: the tools differ from vinted_platform/mcp_server.py: extra {sorted(set(names) - wanted)}, missing {sorted(wanted - set(names))}")


def mcp_post(url: str, payload: dict, session: str = "", token: str = "") -> tuple[int, dict, str]:
    """One JSON-RPC message to the HTTP endpoint. Returns (status, reply, session id)."""
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if session:
        headers["Mcp-Session-Id"] = session
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - local URL
            status, body, sid = resp.status, resp.read().decode("utf-8", "replace"), resp.headers.get("mcp-session-id") or session
    except urllib.error.HTTPError as exc:
        return exc.code, {}, session
    reply: dict = {}
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line.startswith("{"):
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if found.get("id") == payload.get("id"):
                reply = found
    return status, reply, sid


def mcp_close(url: str, session: str, token: str = "") -> int:
    """End an HTTP session the way a polite client does (DELETE with its id),
    so nothing is left open on the server when Atlas is asked to stop."""
    if not session:
        return 0
    headers = {"Mcp-Session-Id": session}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310 - local URL
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (OSError, urllib.error.URLError):
        return 0


def mcp_http_session(url: str, token: str = "") -> list[str]:
    """initialize, initialized, tools/list and one read-only call over HTTP,
    then close the session."""
    label = "MCP over HTTP " + ("with the token" if token else "without a token")
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": MCP_PROTOCOL, "capabilities": {}, "clientInfo": MCP_CLIENT}}
    status, reply, sid = mcp_post(url, init, token=token)
    if status != 200 or "result" not in reply:
        fail(f"{label}: initialize answered HTTP {status}: {str(reply)[:400]}")
    server = (reply["result"].get("serverInfo") or {}).get("name") or ""
    mcp_post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, sid, token)
    status, reply, _ = mcp_post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, sid, token)
    if status != 200:
        fail(f"{label}: tools/list answered HTTP {status}")
    names = check_tools((reply.get("result") or {}).get("tools", []), label)
    status, reply, _ = mcp_post(url, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                      "params": {"name": MCP_READ_ONLY_TOOL, "arguments": {}}}, sid, token)
    if status != 200 or "result" not in reply or reply["result"].get("isError"):
        fail(f"{label}: calling {MCP_READ_ONLY_TOOL} failed (HTTP {status}): {str(reply)[:400]}")
    if not server:
        fail(f"{label}: the server did not give its name")
    # Atlas serves MCP without sessions (each request stands alone), so there is
    # normally nothing to close; if a session id is ever handed out, end it.
    if sid:
        closed = mcp_close(url, sid, token)
        if closed not in (200, 202, 204):
            fail(f"{label}: closing the session (DELETE) answered HTTP {closed}")
    return names


def mcp_stdio_session(entry: dict, env: dict[str, str], work: Path, label: str) -> list[str]:
    """Run the local-program setup a client would: start it with pipes, shake hands,
    list the tools, call a read-only one, close stdin and wait for it to leave.
    Every line it writes to standard output must be a JSON-RPC message."""
    cmd = [entry["command"], *entry.get("args", [])]
    run_env = dict(env)
    run_env.update({str(k): str(v) for k, v in (entry.get("env") or {}).items()})
    cwd = entry.get("cwd") or str(work)
    err_path = work / f"mcp-{re.sub(r'[^a-z0-9]+', '-', label.lower())}.err"
    with err_path.open("wb") as err:
        proc = subprocess.Popen(cmd, env=run_env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        lines: "queue.Queue[bytes | None]" = queue.Queue()

        def pump() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                lines.put(raw)
            lines.put(None)

        threading.Thread(target=pump, daemon=True).start()
        seen: list[bytes] = []

        def send(message: dict) -> None:
            assert proc.stdin is not None
            proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            proc.stdin.flush()

        def reply_to(wanted: int, timeout: float = 150.0) -> dict:
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    raw = lines.get(timeout=1.0)
                except queue.Empty:
                    continue
                if raw is None:
                    break
                seen.append(raw)
                try:
                    found = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                if isinstance(found, dict) and found.get("id") == wanted:
                    return found
            proc.kill()
            err.flush()
            fail(f"{label}: no answer to message {wanted}. Standard output so far: {b''.join(seen)[-600:]!r}\n"
                 f"standard error: {err_path.read_text(encoding='utf-8', errors='replace')[-1500:]}")
            return {}

        try:
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": MCP_PROTOCOL, "capabilities": {}, "clientInfo": MCP_CLIENT}})
            if "result" not in reply_to(1):
                fail(f"{label}: initialize was refused")
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            names = check_tools((reply_to(2).get("result") or {}).get("tools", []), label)
            send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": MCP_READ_ONLY_TOOL, "arguments": {}}})
            called = reply_to(3)
            if "result" not in called or called["result"].get("isError"):
                fail(f"{label}: calling {MCP_READ_ONLY_TOOL} failed: {str(called)[:500]}")
            assert proc.stdin is not None
            proc.stdin.close()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                fail(f"{label}: still running 30 seconds after its input was closed")
            while True:
                try:
                    raw = lines.get(timeout=5.0)
                except queue.Empty:
                    break
                if raw is None:
                    break
                seen.append(raw)
        finally:
            if proc.poll() is None:
                proc.kill()
    for raw in seen:
        text = raw.decode("utf-8", "replace").strip()
        if not text:
            continue
        try:
            message = json.loads(text)
        except ValueError:
            message = None
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            fail(f"{label}: something other than a JSON-RPC message was written to standard output, which breaks AI clients: {text[:300]!r}")
    return names


def check_mcp(exe: Path, url: str, env: dict[str, str], data: Path, work: Path) -> dict:
    """With the app running: the HTTP endpoint, the setup the app hands out, and the
    local-program (stdio) server started from that setup beside the running app."""
    http_names = mcp_http_session(f"{url}/mcp")
    status, body = fetch(f"{url}/api/me")
    me = json.loads(body.decode("utf-8")) if status == 200 else {}
    token = str((me.get("user") or me).get("mcp_token") or "")
    if token:
        mcp_http_session(f"{url}/mcp", token=token)

    status, body = fetch(f"{url}/api/mcp/local-config")
    if status != 200:
        fail(f"/api/mcp/local-config answered HTTP {status}")
    raw = body.decode("utf-8")
    handed = json.loads(raw)
    configs = handed.get("configs") or {}
    if json.loads(json.dumps(configs)) != configs:
        fail("the setup the app hands out does not survive being copied as JSON")
    if handed.get("mcp_url") != f"{url}/mcp":
        fail(f"the app gives {handed.get('mcp_url')} as its address, expected {url}/mcp")
    entry = ((configs.get("claude_code") or {}).get("mcpServers") or {}).get("atlas") or {}
    for client in ("claude_code", "cursor"):
        if ((configs.get(client) or {}).get("mcpServers") or {}).get("atlas", {}).get("command") != entry.get("command"):
            fail(f"the {client} setup names a different program")
    command = Path(str(entry.get("command") or ""))
    if not command.is_absolute() or not command.is_file():
        fail(f"the setup the app hands out starts {entry.get('command')!r}, which is not a program on this computer")
    if not os.path.samefile(command, exe):
        fail(f"the setup the app hands out starts {command}, not the Atlas program that is running ({exe})")
    cwd = Path(str(entry.get("cwd") or ""))
    if not cwd.is_dir():
        fail(f"the setup names a working folder that does not exist: {cwd}")
    if re.search(r"_MEI[A-Za-z0-9_]+", str(cwd)) or re.search(r"_MEI[A-Za-z0-9_]+", str(command)):
        fail(f"the setup points into the build's temporary unpack folder, which is gone once Atlas quits: {command} / {cwd}")
    cli = str(handed.get("claude_code_cli") or "")
    if " " in str(command) and f'"{command}"' not in cli:
        fail(f"the one-line command does not quote a path with a space in it: {cli}")
    if not Path(str((entry.get("env") or {}).get("VINTED_DB_PATH") or "")).is_file():
        fail("the setup names a database that does not exist")
    if os.path.samefile(str(entry["env"]["VINTED_DB_PATH"]), data / "atlas_oss.db") is False:
        fail("the setup names a different database than the running app uses")

    stdio_names = mcp_stdio_session(entry, env, work, "MCP local program beside the running app")
    return {"tools": len(http_names), "stdio_tools": len(stdio_names), "token_checked": bool(token),
            "entry": entry, "command": str(command), "cwd": str(cwd)}


def check_served_run(exe: Path, work: Path) -> dict:
    """Start the build like a user would (minus the browser), look at it from outside, stop it."""
    home = work / "home-run"
    data = work / "data-run"
    home.mkdir()
    env = profile_env(home)
    port = free_port()
    log = (work / "run.log").open("w", encoding="utf-8")
    cmd = [str(exe), "--no-browser", "--no-window", "--port", str(port), "--data-dir", str(data)]
    proc = subprocess.Popen(cmd, env=env, cwd=str(work), stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    try:
        end = time.monotonic() + 120
        health = {}
        while time.monotonic() < end:
            if proc.poll() is not None:
                break
            status, body = fetch(f"{url}/api/health", timeout=2)
            if status == 200:
                health = json.loads(body.decode("utf-8"))
                break
            time.sleep(0.5)
        if not health.get("ok"):
            log.close()
            fail(f"the build did not answer its health check on port {port}:\n{(work / 'run.log').read_text(encoding='utf-8', errors='replace')[-2500:]}")

        status, page = fetch(f"{url}/")
        if status != 200 or b"<html" not in page.lower():
            fail(f"the app page was not served (HTTP {status})")
        if page != (STATIC / "index.html").read_bytes():
            fail("the app page served by the build differs from vinted_platform/static/index.html")
        refs = sorted(set(re.findall(r'(?:src|href)="(/[^"#?]+)', page.decode("utf-8", "replace"))))
        for ref in refs:
            status, body = fetch(url + ref)
            if status != 200 or not body:
                fail(f"the app page links {ref}, which the build does not serve (HTTP {status})")

        served = 0
        onboarding = []
        for path in sorted(STATIC.rglob("*")):
            if not path.is_file() or path.name == ".DS_Store":
                continue
            rel = path.relative_to(STATIC).as_posix()
            status, body = fetch(f"{url}/static/{urllib.parse.quote(rel)}")
            want = path.read_bytes()
            if status != 200 or hashlib.sha256(body).digest() != hashlib.sha256(want).digest():
                fail(f"static/{rel} is not served from inside the build (HTTP {status}, {len(body)} of {len(want)} bytes)")
            served += 1
            if "onboard" in rel.lower() or (path.suffix in {".js", ".html", ".css"} and b"onboard" in want.lower()):
                onboarding.append(rel)

        mcp = check_mcp(exe, url, env, data, work)

        asked = time.monotonic()
        stop = run([str(exe), "--stop", "--data-dir", str(data)], env, work, timeout=90)
        stop_seconds = time.monotonic() - asked
        if stop.returncode != 0:
            log.flush()
            fail(f"--stop exited {stop.returncode} after {stop_seconds:.1f} s:\n{stop.stdout[-800:]}\n{stop.stderr[-800:]}\n"
                 f"the app's own messages:\n{(work / 'run.log').read_text(encoding='utf-8', errors='replace')[-2500:]}")
        try:
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            fail("the build was still running 30 seconds after --stop")
        if code != 0:
            fail(f"the build exited with code {code} after --stop")
        if (data / "atlas.lock").exists():
            fail("the lock file was left behind after a clean stop")
        if port_open(port):
            fail(f"port {port} is still open after the build stopped")
    finally:
        if proc.poll() is None:
            proc.kill()
        log.close()
    text = (work / "run.log").read_text(encoding="utf-8", errors="replace")
    if "MCP mount skipped" in text:
        fail(f"the local AI tool server did not load in the build: {mcp_skip_reason(text)}")
    if not (data / "atlas_oss.db").is_file():
        fail(f"no database in the data folder that was asked for ({data})")
    # The setup a user copied must still work after Atlas has quit.
    if not Path(mcp["cwd"]).is_dir():
        fail(f"the working folder in the copied setup is gone once Atlas quits: {mcp['cwd']}")
    mcp_stdio_session(mcp["entry"], env, work, "MCP local program with the app closed")
    return {"port": port, "static_files": served, "page_links": len(refs), "onboarding_files": onboarding, "health": health, "mcp": mcp,
            "stop_seconds": stop_seconds}


def mcp_skip_reason(text: str) -> str:
    for line in text.splitlines():
        if "MCP mount skipped" in line:
            return line.split("MCP mount skipped:", 1)[-1].strip()[:600] or "no reason given"
    return "no reason given"


def macho_files(app: Path) -> list[Path]:
    found = []
    for path in app.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            with path.open("rb") as handle:
                magic = handle.read(4)
        except OSError:
            continue
        if magic in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
            found.append(path)
    return found


def version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


def check_macos_bundle(app: Path) -> str:
    """Atlas.app must carry everything it needs (nothing from Homebrew or another
    folder on the build machine) and run on the macOS version its Info.plist promises."""
    import platform
    import plistlib

    with (app / "Contents" / "Info.plist").open("rb") as handle:
        info = plistlib.load(handle)
    promised = str(info.get("LSMinimumSystemVersion") or "")
    if not promised:
        fail("Info.plist has no LSMinimumSystemVersion")
    arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    files = macho_files(app)
    newest: tuple[tuple[int, ...], str] = ((0,), "")
    for path in files:
        links = subprocess.run(["otool", "-arch", arch, "-L", str(path)], capture_output=True, text=True).stdout
        for line in links.splitlines()[1:]:
            target = line.strip().split(" (", 1)[0]
            if target.startswith(("/usr/local/", "/opt/", "/Users/", "/Library/Frameworks/Python")):
                fail(f"{path.relative_to(app)} needs {target}, which only exists on the build machine")
        load = subprocess.run(["otool", "-arch", arch, "-l", str(path)], capture_output=True, text=True).stdout
        need = ""
        found = re.search(r"cmd LC_BUILD_VERSION.*?minos (\S+)", load, re.S) or re.search(r"cmd LC_VERSION_MIN_MACOSX.*?version (\S+)", load, re.S)
        if found:
            need = found.group(1)
        if need and version_tuple(need) > newest[0]:
            newest = (version_tuple(need), f"{path.relative_to(app)} needs macOS {need}")
    if newest[0] > version_tuple(promised):
        fail(f"Info.plist promises macOS {promised}, but {newest[1]}")
    return f"{len(files)} program files, all inside the app; newest macOS any of them needs: {'.'.join(map(str, newest[0]))} (promised: {promised})"


def check_window(exe: Path, work: Path) -> str:
    """Open the status window for real, where a display exists."""
    wanted = sys.platform == "darwin" or os.environ.get("ATLAS_VERIFY_WINDOW") == "1"
    if os.environ.get("ATLAS_VERIFY_WINDOW") == "0" or not wanted:
        return "not checked on this system"
    home = work / "home-window"
    data = work / "data-window"
    home.mkdir()
    env = profile_env(home)
    for key in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    proc = run([str(exe), "--window-test", "--data-dir", str(data)], env, work, timeout=180)
    report = {}
    if (data / "window-test.json").is_file():
        report = last_json((data / "window-test.json").read_text(encoding="utf-8"))
    if proc.returncode != 0 or report.get("smoke") != "ok" or not report.get("window"):
        fail(f"the status window test failed (exit {proc.returncode}):\n{proc.stdout[-1200:]}\n{proc.stderr[-1200:]}")
    return "opened and closed"


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    built = Path(sys.argv[1]).resolve()
    expected = sys.argv[2] if len(sys.argv) > 2 else ""
    exe = executable_of(built)
    if not exe.is_file():
        fail(f"{exe} does not exist")
    if not (STATIC / "index.html").is_file():
        fail(f"run this from the repository: {STATIC} is missing")
    before = tree_listing(built if built.is_dir() else built.parent)
    work = Path(tempfile.mkdtemp(prefix="atlas-verify-"))
    try:
        home = work / "home"
        home.mkdir()
        env = profile_env(home)

        version = run([str(exe), "--version"], env, work, timeout=180)
        if version.returncode != 0 or "Atlas" not in version.stdout:
            fail(f"--version exited {version.returncode}: {version.stdout[-500:]} {version.stderr[-1500:]}")
        reported = version.stdout.strip().split()[-1]
        if expected and reported != expected:
            fail(f"the build reports version {reported}, expected {expected}")

        smoke = run([str(exe), "--smoke"], env, work)
        report = last_json(smoke.stdout)
        if smoke.returncode != 0 or report.get("smoke") != "ok":
            fail(f"--smoke exited {smoke.returncode}:\n{smoke.stdout[-1500:]}\n{smoke.stderr[-2500:]}")
        if "MCP mount skipped" in (smoke.stdout + smoke.stderr):
            fail(f"the local AI tool server did not load in the build: {mcp_skip_reason(smoke.stdout + smoke.stderr)}")
        data_dir = expected_data_dir(home)
        if Path(report["data_dir"]).resolve() != data_dir.resolve():
            fail(f"data went to {report['data_dir']}, expected {data_dir}")
        if not (data_dir / "atlas_oss.db").is_file():
            fail(f"no database in the profile folder {data_dir}")
        if not (data_dir / "settings.env").is_file():
            fail("the settings file was not created in the profile folder")

        # A real user's folder often has a space in it (C:\\Users\\Some Name\\Downloads).
        spaced = work / "Some Name" / "Atlas Folder"
        spaced.mkdir(parents=True)
        if built.is_dir():
            shutil.copytree(built, spaced / built.name, symlinks=True)
        else:
            shutil.copy2(built, spaced / built.name)
        spaced_exe = executable_of(spaced / built.name)
        spaced_before = tree_listing(spaced)
        served = check_served_run(spaced_exe, work)
        if tree_listing(spaced) != spaced_before:
            fail(f"the build wrote next to itself: {sorted(tree_listing(spaced) ^ spaced_before)[:10]}")
        window = check_window(exe, work)
        # ATLAS_VERIFY_BUNDLE=0 skips this for a build made with a package-manager Python,
        # whose libraries target the build computer's own macOS. Release builds never set it.
        check_bundle = built.suffix == ".app" and sys.platform == "darwin" and os.environ.get("ATLAS_VERIFY_BUNDLE") != "0"
        bundle = check_macos_bundle(built) if check_bundle else ""

        after = tree_listing(built if built.is_dir() else built.parent)
        if after != before:
            fail(f"the build wrote next to itself: {sorted(after ^ before)[:10]}")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    size_of = built if built.is_file() else exe
    total = sum(p.stat().st_size for p in built.rglob("*") if p.is_file()) if built.is_dir() else size_of.stat().st_size
    print(f"OK: {built.name} ({total / 1_048_576:.1f} MB) version {reported}")
    print(f"  self-test passed; data in the profile folder ({data_dir.name})")
    print(f"  started on a free port ({served['port']}), health ok, app page served with {served['page_links']} linked files")
    print(f"  {served['static_files']} web interface files served from inside the build, byte for byte")
    print(f"  onboarding: {len(served['onboarding_files'])} file(s) mention it ({', '.join(served['onboarding_files'][:6]) or 'none in this tree'})")
    mcp = served["mcp"]
    print(f"  AI tool server (MCP): {mcp['tools']} tools over HTTP at /mcp (no token"
          f"{' and with the token' if mcp['token_checked'] else ''}), none for buying; one read-only call answered")
    print(f"  the setup the app hands out starts the real program from a folder with a space in its name: {mcp['command']}")
    print(f"  local program (stdio): {mcp['stdio_tools']} tools, only JSON-RPC on standard output, exits when its input closes; "
          "works beside the running app and after it quits")
    print(f"  --stop shut it down cleanly in {served['stop_seconds']:.1f} s (exit 0, lock file removed, port closed); "
          "nothing written next to the program")
    print(f"  status window: {window}")
    if bundle:
        print(f"  app bundle: {bundle}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
