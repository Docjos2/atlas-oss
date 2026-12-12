#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Atlas desktop launcher: the entry point of the packaged app
(Atlas.exe on Windows, Atlas.app on macOS, the Atlas binary on Linux).

Double-click it and it:

  1. keeps its data in your user profile, never next to the program
     (Windows: %LOCALAPPDATA%\\Atlas, macOS: ~/Library/Application Support/Atlas,
     Linux: ~/.local/share/atlas),
  2. starts the local Atlas server on a free port on 127.0.0.1,
  3. opens your browser on it,
  4. stops cleanly when you close its window, press Ctrl+C, or run it with --stop.

On Windows the window is the console. On macOS (and on Linux when there is no
terminal) it is a small "Atlas is running" window with Open and Quit buttons.

It also runs from source:  python packaging/atlas_launcher.py

Options:
  --port N         use this port (default: 8780, or the next free one)
  --no-browser     do not open a browser window
  --data-dir PATH  keep the database somewhere else
  --window         show the small status window (the default inside Atlas.app)
  --no-window      never show it; run in the terminal
  --stop           stop the Atlas that is running from this data folder
  --version        print the version and exit
  --smoke          start, check the health endpoint, stop (used by the release build)
  --window-test    open the status window, check health, close it (release build)
  -m MODULE        run an Atlas module instead, for example the local MCP server:
                   Atlas.exe -m vinted_platform.mcp_server
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import runpy
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "Atlas"
DEFAULT_PORT = 8780
PORT_SCAN = 20
SETTINGS_FILE = "settings.env"
LOCK_FILE = "atlas.lock"
LOG_FILE = "atlas.log"
LOG_MAX_BYTES = 2_000_000
QUIT_PATH = "/__atlas/quit"
QUIT_HEADER = "x-atlas-token"
RUNNABLE_MODULE_PREFIX = "vinted_platform."


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    """Folder holding the program's files (the unpacked bundle when packaged)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def default_data_dir(platform: str | None = None, env: dict[str, str] | None = None, home: Path | None = None) -> Path:
    """Per-user data folder. Never the folder the program was started from."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = home or Path.home()
    if platform.startswith("win"):
        base = env.get("LOCALAPPDATA") or env.get("APPDATA")
        return (Path(base) if base else home / "AppData" / "Local") / APP_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    base = env.get("XDG_DATA_HOME")
    return (Path(base) if base else home / ".local" / "share") / APP_NAME.lower()


def parse_env_file(text: str) -> dict[str, str]:
    """KEY=value lines; blank lines and # comments ignored. No shell expansion."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if not key or not key.replace("_", "a").isalnum() or key[0].isdigit():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(preferred: int = DEFAULT_PORT, host: str = "127.0.0.1", scan: int = PORT_SCAN) -> int:
    """The preferred port if free, else the next free one, else any free port."""
    for port in range(preferred, preferred + max(0, scan)):
        if 0 < port < 65536 and port_is_free(port, host):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def health(url: str, timeout: float = 2.0) -> dict | None:
    """The health payload of an Atlas server at ``url``, or None."""
    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=timeout) as resp:  # noqa: S310 - local URL
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return data if isinstance(data, dict) and data.get("ok") else None


def wait_healthy(url: str, deadline_sec: float = 60.0, stop: threading.Event | None = None) -> dict | None:
    end = time.monotonic() + deadline_sec
    while time.monotonic() < end:
        if stop is not None and stop.is_set():
            return None
        data = health(url, timeout=1.5)
        if data:
            return data
        time.sleep(0.25)
    return None


def running_instance(data_dir: Path) -> str | None:
    """URL of an Atlas already running from this data folder, if it answers."""
    try:
        info = json.loads((data_dir / LOCK_FILE).read_text(encoding="utf-8"))
        url = f"http://127.0.0.1:{int(info['port'])}"
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return url if health(url, timeout=1.0) else None


def prepare_environment(data_dir: Path, port: int) -> None:
    """Set the settings the app reads at import time. Must run before importing it."""
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = data_dir / SETTINGS_FILE
    if not settings.exists():
        example = bundle_dir() / ".env.example"
        if example.is_file():
            settings.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    if settings.is_file():
        for key, value in parse_env_file(settings.read_text(encoding="utf-8", errors="replace")).items():
            # Values already set in the environment win; the launcher owns where
            # the server listens and where the data lives.
            if key in {"VINTED_PORT", "VINTED_HOST", "VINTED_DATA_DIR", "VINTED_DB_PATH", "VINTED_PUBLIC_URL"}:
                continue
            os.environ.setdefault(key, value)
    os.environ["VINTED_MODE"] = "selfhost"
    os.environ["VINTED_HOST"] = "127.0.0.1"
    os.environ["VINTED_PORT"] = str(port)
    os.environ["VINTED_DATA_DIR"] = str(data_dir)
    os.environ["VINTED_DB_PATH"] = str(data_dir / "atlas_oss.db")
    os.environ["VINTED_PUBLIC_URL"] = f"http://127.0.0.1:{port}"


def _install_console_close_handler(stop) -> None:
    """Windows: closing the console window stops the server instead of killing it."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        handler_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

        def _handler(event: int) -> bool:
            if event in (2, 5, 6):  # close, logoff, shutdown
                stop()
                time.sleep(4)  # Windows ends the process when this returns
                return True
            return False

        _install_console_close_handler._ref = handler_type(_handler)  # keep it alive
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_install_console_close_handler._ref, True)
    except Exception:  # pragma: no cover - best effort only
        pass


class QuitGate:
    """Wraps the app with one extra route so the launcher can be told to stop.

    ``POST /__atlas/quit`` with the token from the lock file (readable only by
    you) stops the server cleanly. Everything else goes to Atlas untouched.
    """

    def __init__(self, app, token: str, on_quit) -> None:
        self.app = app
        self.token = token.encode("ascii")
        self.on_quit = on_quit

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http" or scope.get("path") != QUIT_PATH:
            await self.app(scope, receive, send)
            return
        sent = b""
        for key, value in scope.get("headers") or []:
            if key.lower() == QUIT_HEADER.encode("ascii"):
                sent = value
        ok = scope.get("method") == "POST" and hmac.compare_digest(sent, self.token)
        body = b'{"ok": true}' if ok else b'{"ok": false}'
        await send({"type": "http.response.start", "status": 200 if ok else 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii"))]})
        await send({"type": "http.response.body", "body": body})
        if ok:
            self.on_quit()


def read_lock(data_dir: Path) -> dict:
    try:
        info = json.loads((data_dir / LOCK_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def write_lock(data_dir: Path, port: int, token: str) -> None:
    """The lock file says which port this Atlas uses. Only you can read it."""
    path = data_dir / LOCK_FILE
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "port": port, "token": token}, handle)
    except OSError:
        pass


def remove_lock(data_dir: Path) -> None:
    try:
        if int(read_lock(data_dir).get("pid", -1)) == os.getpid():
            (data_dir / LOCK_FILE).unlink()
    except (OSError, ValueError, TypeError):
        pass


# How Atlas leaves once it is asked to stop. Open requests and streams (an AI
# client's MCP session, a browser's live updates) get SHUTDOWN_GRACE_SEC to
# finish; after SHUTDOWN_FORCE_SEC nothing more is waited for; and if something
# still hangs at SHUTDOWN_EXIT_SEC the process removes its lock file and leaves,
# so a quit or ``--stop`` always ends well inside STOP_DEADLINE_SEC.
SHUTDOWN_GRACE_SEC = 5
SHUTDOWN_FORCE_SEC = 15.0
SHUTDOWN_EXIT_SEC = 30.0
STOP_DEADLINE_SEC = 60.0


def stop_running(data_dir: Path, deadline_sec: float = STOP_DEADLINE_SEC) -> int:
    """``Atlas --stop``: ask the Atlas running from this data folder to stop."""
    info = read_lock(data_dir)
    try:
        url = f"http://127.0.0.1:{int(info['port'])}"
        token = str(info["token"])
    except (KeyError, ValueError, TypeError):
        print("[Atlas] Atlas is not running.")
        return 3
    if not health(url, timeout=1.5):
        print("[Atlas] Atlas is not running.")
        return 3
    request = urllib.request.Request(f"{url}{QUIT_PATH}", data=b"", method="POST", headers={QUIT_HEADER: token})
    try:
        with urllib.request.urlopen(request, timeout=5):  # noqa: S310 - local URL
            pass
    except (OSError, urllib.error.URLError) as exc:
        print(f"[Atlas] Could not ask Atlas to stop: {exc}", file=sys.stderr)
        return 1
    end = time.monotonic() + deadline_sec
    while time.monotonic() < end:
        if not health(url, timeout=1.0) and not (data_dir / LOCK_FILE).exists():
            print("[Atlas] Stopped.")
            return 0
        time.sleep(0.25)
    print("[Atlas] Atlas did not stop in time.", file=sys.stderr)
    return 1


def in_app_bundle() -> bool:
    """True when running as the double-clicked macOS app (Atlas.app)."""
    return sys.platform == "darwin" and is_frozen() and ".app/Contents/" in str(Path(sys.executable).resolve())


def has_terminal() -> bool:
    for stream in (sys.stdin, sys.stdout):
        try:
            if stream is not None and stream.isatty():
                return True
        except (OSError, ValueError):
            continue
    return False


def wants_window(args, env: dict[str, str] | None = None) -> bool:
    """Whether to show the small status window instead of running in a terminal."""
    env = os.environ if env is None else env
    if args.no_window or args.smoke:
        return False
    if args.window or args.window_test:
        return True
    if in_app_bundle():
        return True
    if sys.platform.startswith("linux") and is_frozen() and not has_terminal():
        return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))
    return False


def redirect_output_to_log(data_dir: Path) -> None:
    """With no terminal to print to, keep the server's messages in atlas.log."""
    path = data_dir / LOG_FILE
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            path.replace(path.with_suffix(".log.1"))
        handle = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the process
    except OSError:
        return
    sys.stdout = handle
    sys.stderr = handle


class StatusWindow:
    """The small window Atlas.app shows: status, Open Atlas, Quit Atlas.

    Built with tkinter (part of Python). ``create`` returns None when no
    window can be opened, and the launcher then runs without one.
    """

    BG = "#0d0b14"
    FG = "#f7f3ea"
    MUTED = "#a8a3b8"
    GREEN = "#3ee07a"

    def __init__(self, tk, root, url: str, data_dir: Path, version: str, on_quit) -> None:
        self.tk = tk
        self.root = root
        self.url = url
        self.on_quit = on_quit
        self.closed = False
        root.title(APP_NAME)
        root.configure(bg=self.BG, padx=26, pady=22)
        root.resizable(False, False)
        self.status = tk.Label(root, text="Atlas is starting...", bg=self.BG, fg=self.FG, font=("Helvetica", 18, "bold"))
        self.status.pack(anchor="w")
        self.detail = tk.Label(root, text="This takes a few seconds.", bg=self.BG, fg=self.MUTED, font=("Helvetica", 12), justify="left")
        self.detail.pack(anchor="w", pady=(6, 16))
        row = tk.Frame(root, bg=self.BG)
        row.pack(anchor="w")
        self.open_button = tk.Button(row, text="Open Atlas", command=self.open_browser, state="disabled", highlightbackground=self.BG, padx=10, pady=4)
        self.open_button.pack(side="left")
        tk.Button(row, text="Quit Atlas", command=self.close, highlightbackground=self.BG, padx=10, pady=4).pack(side="left", padx=(10, 0))
        note = f"Atlas {version}. Closing this window stops Atlas.\nYour data is kept in: {data_dir}"
        tk.Label(root, text=note, bg=self.BG, fg=self.MUTED, font=("Helvetica", 11), justify="left").pack(anchor="w", pady=(18, 0))
        root.protocol("WM_DELETE_WINDOW", self.close)
        if sys.platform == "darwin":
            try:
                root.createcommand("tk::mac::Quit", self.close)
                root.createcommand("tk::mac::ReopenApplication", self.raise_window)
            except Exception:  # pragma: no cover - older Tk
                pass

    @classmethod
    def create(cls, url: str, data_dir: Path, version: str, on_quit) -> "StatusWindow | None":
        try:
            import tkinter as tk

            root = tk.Tk()
        except Exception:  # no tkinter, or no display
            return None
        try:
            return cls(tk, root, url, data_dir, version, on_quit)
        except Exception:
            try:
                root.destroy()
            except Exception:
                pass
            return None

    def open_browser(self) -> None:
        webbrowser.open(self.url)

    def raise_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
        except Exception:
            pass

    def show_running(self) -> None:
        self.status.configure(text="Atlas is running", fg=self.GREEN)
        self.detail.configure(text=f"Open it in your browser:  {self.url}")
        self.open_button.configure(state="normal")

    def show_failed(self) -> None:
        self.status.configure(text="Atlas could not start")
        self.detail.configure(text=f"See {LOG_FILE} in your data folder, then quit and try again.")

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.on_quit()
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self, poll) -> None:
        """Run until closed. ``poll(window)`` is called a few times a second."""

        def tick() -> None:
            if self.closed:
                return
            try:
                poll(self)
            except Exception:
                pass
            if not self.closed:
                self.root.after(200, tick)

        self.root.after(200, tick)
        self.root.mainloop()


def run_module(module: str, argv: list[str]) -> int:
    """``Atlas.exe -m vinted_platform.mcp_server``: run one of Atlas's own modules."""
    if not module.startswith(RUNNABLE_MODULE_PREFIX):
        print(f"[Atlas] Only Atlas modules can be run this way ({RUNNABLE_MODULE_PREFIX}*).", file=sys.stderr)
        return 2
    data_dir = Path(os.environ.get("VINTED_DATA_DIR") or default_data_dir())
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("VINTED_MODE", "selfhost")
    os.environ.setdefault("VINTED_DATA_DIR", str(data_dir))
    os.environ.setdefault("VINTED_DB_PATH", str(data_dir / "atlas_oss.db"))
    sys.argv = [module, *argv]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=APP_NAME, description="Start Atlas on this computer.")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--window", action="store_true", help="show the small status window")
    parser.add_argument("--no-window", action="store_true", help="run in the terminal")
    parser.add_argument("--stop", action="store_true", help="stop the running Atlas")
    parser.add_argument("--version", action="store_true")
    parser.add_argument("--smoke", action="store_true", help="start, check health, stop")
    parser.add_argument("--window-test", action="store_true", help="open the status window, check health, close it")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) >= 2 and argv[0] == "-m":
        return run_module(argv[1], argv[2:])
    # macOS passes -psn_... to an app opened from Finder on older systems.
    argv = [arg for arg in argv if not arg.startswith("-psn_")]
    args = build_parser().parse_args(argv)

    root = bundle_dir()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    if args.version:
        from vinted_platform import __version__

        print(f"{APP_NAME} {__version__}")
        return 0

    data_dir = Path(args.data_dir or os.environ.get("ATLAS_DATA_DIR") or default_data_dir()).expanduser()
    if args.stop:
        return stop_running(data_dir)

    testing = args.smoke or args.window_test
    window_mode = wants_window(args)
    open_browser = not args.no_browser and not testing
    if not testing:
        existing = running_instance(data_dir)
        if existing:
            print(f"[Atlas] Already running at {existing}")
            if open_browser:
                webbrowser.open(existing)
            return 0

    try:
        preferred = args.port or int(os.environ.get("VINTED_PORT") or DEFAULT_PORT)
    except ValueError:
        preferred = DEFAULT_PORT
    # The self-tests never compete for the usual port: they take any free one.
    port = pick_port(preferred, scan=0 if testing and not args.port else PORT_SCAN)
    if args.port and port != args.port:
        print(f"[Atlas] Port {args.port} is in use; using {port} instead.")
    prepare_environment(data_dir, port)
    url = f"http://127.0.0.1:{port}"
    report_stream = sys.stdout
    if sys.stdout is None or sys.stderr is None or (window_mode and is_frozen() and not args.window_test):
        redirect_output_to_log(data_dir)

    import uvicorn

    from vinted_platform import __version__
    from vinted_platform.app import create_app

    background = not testing and os.environ.get("VINTED_NO_BG", "0") not in ("1", "true", "yes")
    application = create_app(mode="selfhost", start_background=background)
    token = secrets.token_urlsafe(32)
    stopping = threading.Event()
    served_out = threading.Event()
    guard_lock = threading.Lock()
    guard: list[threading.Thread] = []

    def shutdown_guard() -> None:
        if served_out.wait(SHUTDOWN_FORCE_SEC):
            return
        print(f"[Atlas] Still stopping after {SHUTDOWN_FORCE_SEC:.0f} s; no longer waiting for open connections.", file=sys.stderr)
        server.force_exit = True
        if served_out.wait(SHUTDOWN_EXIT_SEC - SHUTDOWN_FORCE_SEC):
            return
        print(f"[Atlas] Still stopping after {SHUTDOWN_EXIT_SEC:.0f} s; leaving now.", file=sys.stderr)
        remove_lock(data_dir)
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except (OSError, ValueError):
                pass
        os._exit(1 if testing else 0)

    def stop() -> None:
        stopping.set()
        server.should_exit = True
        with guard_lock:
            if not guard:
                guard.append(threading.Thread(target=shutdown_guard, name="atlas-stop-guard", daemon=True))
                guard[0].start()

    def serve() -> None:
        try:
            server.run()
        finally:
            served_out.set()

    server = uvicorn.Server(uvicorn.Config(QuitGate(application, token, stop), host="127.0.0.1", port=port,
                                           log_level="warning" if testing else "info",
                                           timeout_graceful_shutdown=SHUTDOWN_GRACE_SEC))
    _install_console_close_handler(stop)
    result: dict = {"ok": False, "started": False, "failed": False}

    def after_start() -> None:
        data = wait_healthy(url, deadline_sec=90.0, stop=stopping)
        if testing:
            result["ok"] = bool(data and data.get("db_ok", True) and data.get("version") == __version__)
            result["health"] = data
            result["started"] = bool(data)
            result["failed"] = not data
            if args.smoke:
                stop()
            return
        if not data:
            result["failed"] = True
            print("[Atlas] The server did not answer. See the messages above.", file=sys.stderr)
            return
        write_lock(data_dir, port, token)
        result["started"] = True
        print("")
        print(f"  Atlas {__version__} is running:  {url}")
        print(f"  Your data is kept in:  {data_dir}")
        if window_mode:
            print("  Quit from the Atlas window to stop it.")
        else:
            print("  Keep this window open. Close it (or press Ctrl+C) to stop Atlas.")
        print("")
        if open_browser:
            webbrowser.open(url)

    threading.Thread(target=after_start, name="atlas-open", daemon=True).start()

    window = StatusWindow.create(url, data_dir, __version__, stop) if window_mode else None
    window_shown = window is not None
    try:
        if window is None:
            if args.window_test:
                print("[Atlas] The status window could not be opened here.", file=sys.stderr)
                return 1
            serve()
        else:
            serving = threading.Thread(target=serve, name="atlas-server", daemon=True)
            serving.start()
            state = {"shown": False, "close_at": 0.0}

            def poll(win: StatusWindow) -> None:
                if not serving.is_alive():
                    win.close()
                    return
                if result["failed"] and not state["shown"]:
                    state["shown"] = True
                    win.show_failed()
                    if args.window_test:
                        state["close_at"] = time.monotonic() + 0.5
                elif result["started"] and not state["shown"]:
                    state["shown"] = True
                    win.show_running()
                    if args.window_test:
                        state["close_at"] = time.monotonic() + 1.5
                if state["close_at"] and time.monotonic() >= state["close_at"]:
                    win.close()

            window.run(poll)
            stop()
            serving.join(timeout=20)
            result["stopped"] = not serving.is_alive()
    except KeyboardInterrupt:
        pass
    finally:
        stopping.set()
        remove_lock(data_dir)

    if testing:
        ok = bool(result["ok"]) and (not args.window_test or (window_shown and result.get("stopped", False)))
        line = json.dumps({"smoke": "ok" if ok else "failed", "version": __version__, "port": port, "window": window_shown,
                           "data_dir": str(data_dir), "health": result.get("health")})
        try:
            print(line, file=report_stream if report_stream is not None else sys.stdout, flush=True)
        except (OSError, ValueError):
            pass
        if args.window_test:
            try:
                (data_dir / "window-test.json").write_text(line, encoding="utf-8")
            except OSError:
                pass
        return 0 if ok else 1
    print("[Atlas] Stopped.")
    return 0


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    raise SystemExit(main())
