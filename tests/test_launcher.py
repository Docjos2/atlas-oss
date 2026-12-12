# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""The desktop launcher (what Atlas.exe, Atlas.app and the Linux build run): data folder, port choice,
settings, the status window choice, start and stop."""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import argparse
import asyncio
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "packaging" / "atlas_launcher.py"

spec = importlib.util.spec_from_file_location("atlas_launcher", LAUNCHER)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class DataFolderTest(unittest.TestCase):
    def test_windows_uses_local_app_data(self) -> None:
        path = launcher.default_data_dir("win32", {"LOCALAPPDATA": r"C:\Users\sam\AppData\Local"}, Path("C:/Users/sam"))
        self.assertEqual(path.name, "Atlas")
        self.assertIn("AppData", str(path))

    def test_windows_without_env_falls_back_to_the_profile(self) -> None:
        path = launcher.default_data_dir("win32", {}, Path("/home/sam"))
        self.assertEqual(path, Path("/home/sam/AppData/Local/Atlas"))

    def test_macos_and_linux(self) -> None:
        self.assertEqual(launcher.default_data_dir("darwin", {}, Path("/Users/sam")),
                         Path("/Users/sam/Library/Application Support/Atlas"))
        self.assertEqual(launcher.default_data_dir("linux", {}, Path("/home/sam")), Path("/home/sam/.local/share/atlas"))
        self.assertEqual(launcher.default_data_dir("linux", {"XDG_DATA_HOME": "/data/x"}, Path("/home/sam")),
                         Path("/data/x/atlas"))

    def test_never_next_to_the_program(self) -> None:
        self.assertNotIn(ROOT, launcher.default_data_dir().parents)


class SettingsFileTest(unittest.TestCase):
    def test_parse(self) -> None:
        text = "# comment\n\nA=1\nexport B = two words \nC=\"quoted\"\nbad line\n1X=no\nD=a=b\n"
        self.assertEqual(launcher.parse_env_file(text), {"A": "1", "B": "two words", "C": "quoted", "D": "a=b"})

    def test_launcher_owns_address_and_data_location(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=False):
            for key in ("SELFHOST_RPM_BUDGET", "VINTED_HOST", "VINTED_PORT"):
                os.environ.pop(key, None)
            data = Path(tmp) / "data"
            data.mkdir()
            (data / launcher.SETTINGS_FILE).write_text("SELFHOST_RPM_BUDGET=42\nVINTED_HOST=0.0.0.0\nVINTED_PORT=1\n")
            launcher.prepare_environment(data, 8791)
            self.assertEqual(os.environ["SELFHOST_RPM_BUDGET"], "42")
            self.assertEqual(os.environ["VINTED_HOST"], "127.0.0.1", "the free build has no login: local only")
            self.assertEqual(os.environ["VINTED_PORT"], "8791")
            self.assertEqual(os.environ["VINTED_MODE"], "selfhost")
            self.assertEqual(Path(os.environ["VINTED_DB_PATH"]), data / "atlas_oss.db")


class PortTest(unittest.TestCase):
    def test_takes_the_next_port_when_busy(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            taken = busy.getsockname()[1]
            self.assertFalse(launcher.port_is_free(taken))
            chosen = launcher.pick_port(taken)
            self.assertNotEqual(chosen, taken)
            self.assertTrue(launcher.port_is_free(chosen))

    def test_only_atlas_modules_can_be_run(self) -> None:
        self.assertEqual(launcher.run_module("os", []), 2)


class QuitGateTest(unittest.TestCase):
    """The one route the launcher adds: stop the server, only with the token from the lock file."""

    def _call(self, method: str, path: str, token: bytes | None) -> tuple[int, list[str], list[str]]:
        passed: list[str] = []
        quits: list[str] = []

        async def inner(scope, receive, send) -> None:
            passed.append(scope["path"])

        gate = launcher.QuitGate(inner, "secret-token", lambda: quits.append("quit"))
        sent: list[dict] = []

        async def send(message: dict) -> None:
            sent.append(message)

        headers = [(b"x-atlas-token", token)] if token is not None else []
        scope = {"type": "http", "method": method, "path": path, "headers": headers}
        asyncio.run(gate(scope, None, send))
        status = sent[0]["status"] if sent else 0
        return status, passed, quits

    def test_right_token_stops_the_server(self) -> None:
        self.assertEqual(self._call("POST", launcher.QUIT_PATH, b"secret-token"), (200, [], ["quit"]))

    def test_wrong_or_missing_token_is_refused(self) -> None:
        self.assertEqual(self._call("POST", launcher.QUIT_PATH, b"nope"), (403, [], []))
        self.assertEqual(self._call("POST", launcher.QUIT_PATH, None), (403, [], []))
        self.assertEqual(self._call("GET", launcher.QUIT_PATH, b"secret-token"), (403, [], []))

    def test_everything_else_reaches_atlas(self) -> None:
        self.assertEqual(self._call("GET", "/api/health", None), (0, ["/api/health"], []))

    def test_stop_without_a_running_atlas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(launcher.stop_running(Path(tmp)), 3)


class WindowChoiceTest(unittest.TestCase):
    def _args(self, **flags: bool) -> argparse.Namespace:
        base = {"no_window": False, "smoke": False, "window": False, "window_test": False}
        base.update(flags)
        return argparse.Namespace(**base)

    def test_flags(self) -> None:
        self.assertTrue(launcher.wants_window(self._args(window=True), {}))
        self.assertFalse(launcher.wants_window(self._args(window=True, no_window=True), {}))
        self.assertFalse(launcher.wants_window(self._args(window=True, smoke=True), {}))

    def test_from_source_runs_in_the_terminal(self) -> None:
        self.assertFalse(launcher.wants_window(self._args(), {"DISPLAY": ":0"}))

    def test_parser_knows_every_documented_option(self) -> None:
        args = launcher.build_parser().parse_args(["--port", "9000", "--no-browser", "--no-window", "--data-dir", "x"])
        self.assertEqual((args.port, args.no_browser, args.no_window, args.data_dir), (9000, True, True, "x"))
        for flag in ("--stop", "--version", "--smoke", "--window", "--window-test"):
            self.assertIn(flag, launcher.__doc__)
            launcher.build_parser().parse_args([flag])


class StartStopTest(unittest.TestCase):
    def _run(self, *args: str, home: Path) -> subprocess.CompletedProcess:
        env = dict(os.environ, ATLAS_FX_FETCH="0", HOME=str(home), USERPROFILE=str(home),
                   LOCALAPPDATA=str(home / "AppData" / "Local"), XDG_DATA_HOME=str(home / "xdg"))
        for key in ("VINTED_DATA_DIR", "VINTED_DB_PATH", "ATLAS_DATA_DIR", "VINTED_PORT", "PYTHONPATH"):
            env.pop(key, None)
        return subprocess.run([sys.executable, str(LAUNCHER), *args], env=env, cwd=str(home),
                              capture_output=True, text=True, timeout=180)

    def test_version(self) -> None:
        from vinted_platform import __version__

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            out = self._run("--version", home=Path(tmp))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), f"Atlas {__version__}")

    def test_starts_answers_health_and_stops(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home = Path(tmp)
            out = self._run("--smoke", home=home)
            self.assertEqual(out.returncode, 0, f"{out.stdout[-2000:]}\n{out.stderr[-2000:]}")
            result = json.loads([ln for ln in out.stdout.splitlines() if ln.startswith("{")][-1])
            self.assertEqual(result["smoke"], "ok")
            data_dir = Path(result["data_dir"])
            self.assertIn(home.resolve(), data_dir.resolve().parents, "data must live in the user's profile")
            self.assertTrue((data_dir / "atlas_oss.db").is_file())
            self.assertTrue((data_dir / launcher.SETTINGS_FILE).is_file(), "settings file is created on first start")
            self.assertFalse((data_dir / launcher.LOCK_FILE).exists(), "lock file is removed on exit")
            self.assertEqual([p.name for p in home.iterdir() if p.suffix == ".db"], [])


    def test_runs_until_told_to_stop(self) -> None:
        """Started the normal way it serves the app; ``--stop`` ends it cleanly from another process."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home = Path(tmp)
            data = home / "data"
            port = launcher.pick_port(0, scan=0)
            env = dict(os.environ, ATLAS_FX_FETCH="0", VINTED_NO_BG="1", HOME=str(home), USERPROFILE=str(home))
            for key in ("VINTED_DATA_DIR", "VINTED_DB_PATH", "ATLAS_DATA_DIR", "VINTED_PORT", "PYTHONPATH"):
                env.pop(key, None)
            cmd = [sys.executable, str(LAUNCHER), "--no-browser", "--no-window", "--port", str(port), "--data-dir", str(data)]
            proc = subprocess.Popen(cmd, env=env, cwd=str(home), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                url = f"http://127.0.0.1:{port}"
                self.assertTrue(launcher.wait_healthy(url, deadline_sec=120), "the launcher did not start the server")
                end = time.monotonic() + 30
                while not (data / launcher.LOCK_FILE).exists() and time.monotonic() < end:
                    time.sleep(0.2)
                lock = json.loads((data / launcher.LOCK_FILE).read_text())
                self.assertEqual(lock["port"], port)
                with urllib.request.urlopen(f"{url}/", timeout=10) as resp:
                    self.assertIn(b"<html", resp.read().lower())
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    urllib.request.urlopen(urllib.request.Request(f"{url}{launcher.QUIT_PATH}", data=b"", method="POST"), timeout=10)
                self.assertEqual(refused.exception.code, 403, "stopping needs the token from the lock file")
                self.assertIsNotNone(launcher.health(url))
                stop = subprocess.run([sys.executable, str(LAUNCHER), "--stop", "--data-dir", str(data)], env=env,
                                      cwd=str(home), capture_output=True, text=True, timeout=90)
                self.assertEqual(stop.returncode, 0, stop.stdout + stop.stderr)
                self.assertEqual(proc.wait(timeout=30), 0)
                self.assertFalse((data / launcher.LOCK_FILE).exists())
                self.assertIsNone(launcher.health(url, timeout=1))
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
