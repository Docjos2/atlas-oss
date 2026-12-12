#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Atlas contributors
# Atlas - start the free, self-hosted build on macOS or Linux.
# Usage: ./run.sh [port]
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

# Settings: copy .env.example to .env once, then load .env (shell values win).
if [[ ! -f .env && -f .env.example ]]; then
  cp .env.example .env
  echo "[Atlas] Created .env from .env.example"
fi
if [[ -f .env ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    key="${line%%=*}"
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    [[ -n "${!key+x}" ]] && continue
    export "$key=${line#*=}"
  done < .env
fi

PORT="${1:-${VINTED_PORT:-8780}}"

PYTHON=""
for cand in python3 python3.13 python3.12 python; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" 2>/dev/null; then
    PYTHON="$cand"
    break
  fi
done
if [[ -z "$PYTHON" ]]; then
  echo "[Atlas] Python 3.12 or newer is required: https://www.python.org/downloads/" >&2
  exit 1
fi

VENV_PY="$ROOT_DIR/.venv/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "[Atlas] Creating .venv with $PYTHON ..."
  if ! "$PYTHON" -m venv .venv; then
    echo "[Atlas] Could not create .venv. On Debian or Ubuntu: sudo apt install python3-venv" >&2
    rm -rf .venv
    exit 1
  fi
fi
if ! "$VENV_PY" -c "import hashlib,pathlib,sys;h=hashlib.sha256(pathlib.Path('vinted_platform/requirements.txt').read_bytes()).hexdigest();m=pathlib.Path('.venv/.atlas-deps');sys.exit(0 if m.exists() and m.read_text().strip()==h else 1)"; then
  echo "[Atlas] Installing Python packages (first start or after an update) ..."
  "$VENV_PY" -m pip install --upgrade pip >/dev/null
  "$VENV_PY" -m pip install -r vinted_platform/requirements.txt
  "$VENV_PY" -c "import hashlib,pathlib;pathlib.Path('.venv/.atlas-deps').write_text(hashlib.sha256(pathlib.Path('vinted_platform/requirements.txt').read_bytes()).hexdigest())"
fi

export VINTED_MODE="selfhost"
export VINTED_HOST="${VINTED_HOST:-127.0.0.1}"
export VINTED_PORT="$PORT"
export VINTED_DATA_DIR="${VINTED_DATA_DIR:-$ROOT_DIR/data}"
export VINTED_DB_PATH="${VINTED_DB_PATH:-$VINTED_DATA_DIR/atlas_oss.db}"
export VINTED_PUBLIC_URL="${VINTED_PUBLIC_URL:-http://127.0.0.1:$PORT}"
mkdir -p "$VINTED_DATA_DIR"

echo "[Atlas] Open http://127.0.0.1:$PORT   (database: $VINTED_DB_PATH, stop with Ctrl+C)"
exec "$VENV_PY" -m vinted_platform.app
