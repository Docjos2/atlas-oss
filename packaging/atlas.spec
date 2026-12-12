# -*- mode: python ; coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-only
# PyInstaller spec for the packaged Atlas app. One spec, three results:
#
#   Windows  dist/Atlas.exe   one file, double-click to run
#   macOS    dist/Atlas.app   a normal app bundle (the release puts it in a .dmg)
#   Linux    dist/Atlas       one file
#
# Build from the repository root, on the system you are building for:
#
#   pip install -r vinted_platform/requirements.txt -r packaging/requirements-build.txt
#   pyinstaller --noconfirm --clean packaging/atlas.spec
#   python packaging/verify_build.py dist/Atlas.exe      (or dist/Atlas.app, dist/Atlas)
#
# The version comes from vinted_platform/__init__.py, the one place it is written.
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent
PKG = ROOT / "vinted_platform"
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', (PKG / "__init__.py").read_text(encoding="utf-8")).group(1)

# Everything in the package that is not Python source: the web UI, prompts, templates.
datas = []
for path in sorted(PKG.rglob("*")):
    rel = path.relative_to(ROOT)
    if not path.is_file() or path.suffix in {".py", ".pyc", ".pyo"}:
        continue
    if any(part in {"__pycache__", "tests", "data", "node_modules"} for part in rel.parts):
        continue
    datas.append((str(path), str(rel.parent)))
for extra in ("LICENSE", "THIRD_PARTY_NOTICES.md", ".env.example"):
    if (ROOT / extra).is_file():
        datas.append((str(ROOT / extra), "."))
if (ROOT / "scripts" / "local_browser_fetch.mjs").is_file():
    datas.append((str(ROOT / "scripts" / "local_browser_fetch.mjs"), "scripts"))

binaries = []
# Every module of the app, by file: parts of it are loaded by name at run time.
hiddenimports = []
for path in sorted(PKG.rglob("*.py")):
    rel = path.relative_to(ROOT).with_suffix("")
    if any(part in {"__pycache__", "tests", "data"} for part in rel.parts):
        continue
    parts = list(rel.parts[:-1] if rel.name == "__init__" else rel.parts)
    hiddenimports.append(".".join(parts))
hiddenimports += collect_submodules("uvicorn")
# The small status window (Atlas.app, and Linux without a terminal) uses tkinter.
try:
    import tkinter  # noqa: F401

    hiddenimports.append("tkinter")
except Exception:
    print("atlas.spec: this Python has no tkinter; the build will run without the status window")
# Packages that load plugins or read their own metadata at run time.
for package in ("fastmcp", "mcp", "impit"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    except Exception:
        continue
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden
for dist_name in ("fastmcp", "mcp", "starlette", "uvicorn", "pydantic", "aiohttp", "cryptography"):
    try:
        datas += copy_metadata(dist_name, recursive=True)
    except Exception:
        pass

version_file = None
if sys.platform.startswith("win"):
    nums = [int(x) for x in re.findall(r"\d+", VERSION)[:4]]
    nums += [0] * (4 - len(nums))
    version_file = str(Path(workpath) / "atlas_version_info.txt")
    Path(workpath).mkdir(parents=True, exist_ok=True)
    Path(version_file).write_text(
        "VSVersionInfo(\n"
        f"  ffi=FixedFileInfo(filevers={tuple(nums)}, prodvers={tuple(nums)}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),\n"
        "  kids=[\n"
        "    StringFileInfo([StringTable('040904B0', [\n"
        "      StringStruct('CompanyName', 'Atlas contributors'),\n"
        "      StringStruct('FileDescription', 'Atlas - marketplace deal radar'),\n"
        f"      StringStruct('FileVersion', '{VERSION}'),\n"
        "      StringStruct('InternalName', 'Atlas'),\n"
        "      StringStruct('LegalCopyright', 'AGPL-3.0-only. Source: https://github.com/ethanashi/atlas-oss'),\n"
        "      StringStruct('OriginalFilename', 'Atlas.exe'),\n"
        "      StringStruct('ProductName', 'Atlas'),\n"
        f"      StringStruct('ProductVersion', '{VERSION}')])]),\n"
        "    VarFileInfo([VarStruct('Translation', [1033, 1200])])\n"
        "  ]\n"
        ")\n",
        encoding="utf-8",
    )

IS_MAC = sys.platform == "darwin"
icon_file = ROOT / "packaging" / ("atlas.icns" if IS_MAC else "atlas.ico")
icon = str(icon_file) if icon_file.is_file() else None

a = Analysis(
    [str(ROOT / "packaging" / "atlas_launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "IPython", "matplotlib", "numpy.tests"],
    noarchive=False,
)
pyz = PYZ(a.pure)
if IS_MAC:
    # A folder build inside Atlas.app: it starts at once (nothing to unpack) and is
    # what macOS expects. There is no terminal, so the launcher shows its window.
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="Atlas",
        debug=False,
        strip=False,
        upx=False,
        console=False,
        argv_emulation=False,
        icon=icon,
    )
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Atlas")
    app = BUNDLE(
        coll,
        name="Atlas.app",
        icon=icon,
        bundle_identifier="com.resellatlas.atlas",
        version=VERSION,
        info_plist={
            "CFBundleName": "Atlas",
            "CFBundleDisplayName": "Atlas",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "11.0",
            "LSApplicationCategoryType": "public.app-category.utilities",
            "NSHighResolutionCapable": True,
            "NSHumanReadableCopyright": "AGPL-3.0-only. Source: https://github.com/ethanashi/atlas-oss",
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="Atlas",
        debug=False,
        strip=False,
        upx=False,          # UPX-packed files trip more antivirus false alarms
        runtime_tmpdir=None,
        console=True,       # the window shows the address and is how you stop Atlas
        icon=icon,
        version=version_file,
    )
