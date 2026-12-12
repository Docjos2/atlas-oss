#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
"""Repository checks that need nothing but Python. Used by CI.

    python scripts/check_license_headers.py                  licence headers and LICENSE text
    python scripts/check_license_headers.py --private-files  no databases, .env files or cookies
    python scripts/check_license_headers.py --version        print the app version
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPDX = "AGPL-3.0-only"
LICENSE_SHA256 = "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0"
HEADER_SUFFIXES = {".py", ".js", ".mjs", ".css", ".html"}
SKIP_DIRS = {"assets", "node_modules", ".venv", ".git", "__pycache__", "dist", "build"}
PRIVATE_GLOBS = ("*.db", "*.db-wal", "*.db-shm", "*.sqlite", "*.sqlite3", ".env", ".env.local",
                 ".env.production", "*cookies*.json", "*.pem", "*.key", "id_rsa*", "id_ed25519*")


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        names = [n for n in out.decode("utf-8").split("\0") if n]
        if names:
            return [ROOT / n for n in names]
    except (OSError, subprocess.CalledProcessError):
        pass
    return [p for p in ROOT.rglob("*") if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts)]


def version() -> str:
    text = (ROOT / "vinted_platform" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"(\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.]+)?)"', text, re.M)
    if not match:
        raise SystemExit("vinted_platform/__init__.py has no __version__")
    return match.group(1)


def check_headers() -> int:
    problems: list[str] = []
    checked = 0
    for path in tracked_files():
        rel = path.relative_to(ROOT)
        if path.suffix.lower() not in HEADER_SUFFIXES or any(part in SKIP_DIRS for part in rel.parts):
            continue
        head = "".join(path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[:6])
        checked += 1
        if f"SPDX-License-Identifier: {SPDX}" not in head:
            problems.append(f"{rel}: missing 'SPDX-License-Identifier: {SPDX}' in the first lines")
    licence = ROOT / "LICENSE"
    if not licence.is_file():
        problems.append("LICENSE is missing")
    elif hashlib.sha256(licence.read_bytes()).hexdigest() != LICENSE_SHA256:
        problems.append("LICENSE is not the unmodified GNU AGPL version 3 text")
    for line in problems:
        print(f"::error::{line}")
    print(f"Checked {checked} source files and LICENSE: {'OK' if not problems else str(len(problems)) + ' problem(s)'}")
    return 1 if problems or not checked else 0


def check_private_files() -> int:
    hits = [str(p.relative_to(ROOT)) for p in tracked_files()
            if any(fnmatch(p.name.lower(), glob) for glob in PRIVATE_GLOBS)]
    for hit in hits:
        print(f"::error::{hit}: this kind of file must never be committed")
    print(f"Private file check: {'OK' if not hits else str(len(hits)) + ' problem(s)'}")
    return 1 if hits else 0


def main() -> int:
    if "--version" in sys.argv[1:]:
        print(version())
        return 0
    if "--private-files" in sys.argv[1:]:
        return check_private_files()
    return check_headers()


if __name__ == "__main__":
    raise SystemExit(main())
