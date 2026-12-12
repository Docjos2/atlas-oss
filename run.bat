@echo off
REM SPDX-License-Identifier: AGPL-3.0-only
REM SPDX-FileCopyrightText: 2026 Atlas contributors
REM Atlas - start the free, self-hosted build on Windows. Usage: run.bat [port]
setlocal
cd /d "%~dp0"

REM Settings: copy .env.example to .env once, then load .env (values already set win).
if not exist ".env" if exist ".env.example" (
    copy ".env.example" ".env" >nul
    echo [Atlas] Created .env from .env.example
)
if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        if not defined %%A set "%%A=%%B"
    )
)

set "PORT=%~1"
if "%PORT%"=="" set "PORT=%VINTED_PORT%"
if "%PORT%"=="" set "PORT=8780"

set PY_CMD=
where py >nul 2>&1
if not errorlevel 1 set PY_CMD=py -3
if not defined PY_CMD (
    where python >nul 2>&1
    if not errorlevel 1 set PY_CMD=python
)
if not defined PY_CMD goto :nopython
%PY_CMD% -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)"
if errorlevel 1 goto :nopython

if not exist ".venv\Scripts\python.exe" (
    echo [Atlas] Creating .venv ...
    %PY_CMD% -m venv .venv
    if errorlevel 1 goto :failed
)
".venv\Scripts\python.exe" -c "import hashlib,pathlib,sys;h=hashlib.sha256(pathlib.Path('vinted_platform/requirements.txt').read_bytes()).hexdigest();m=pathlib.Path('.venv/.atlas-deps');sys.exit(0 if m.exists() and m.read_text().strip()==h else 1)"
if errorlevel 1 (
    echo [Atlas] Installing Python packages - first start or after an update ...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    ".venv\Scripts\python.exe" -m pip install -r "vinted_platform\requirements.txt"
    if errorlevel 1 goto :failed
    ".venv\Scripts\python.exe" -c "import hashlib,pathlib;pathlib.Path('.venv/.atlas-deps').write_text(hashlib.sha256(pathlib.Path('vinted_platform/requirements.txt').read_bytes()).hexdigest())"
)

if not defined VINTED_DATA_DIR set "VINTED_DATA_DIR=%CD%\data"
if not defined VINTED_DB_PATH set "VINTED_DB_PATH=%VINTED_DATA_DIR%\atlas_oss.db"
if not defined VINTED_HOST set "VINTED_HOST=127.0.0.1"
if not defined VINTED_PUBLIC_URL set "VINTED_PUBLIC_URL=http://127.0.0.1:%PORT%"
if not exist "%VINTED_DATA_DIR%" mkdir "%VINTED_DATA_DIR%"
set "VINTED_MODE=selfhost"
set "VINTED_PORT=%PORT%"

echo [Atlas] Open http://127.0.0.1:%PORT%   (database: %VINTED_DB_PATH%, stop with Ctrl+C)
".venv\Scripts\python.exe" -m vinted_platform.app
if errorlevel 1 pause
goto :eof

:nopython
echo [Atlas] Python 3.12 or newer is required: https://www.python.org/downloads/
echo [Atlas] Tick "Add python.exe to PATH" in the installer.
pause
exit /b 1

:failed
echo [Atlas] Setup failed. See the messages above.
pause
exit /b 1
