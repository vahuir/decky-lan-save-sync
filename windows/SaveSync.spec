# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the LAN Save Sync companion.

Builds a single self-contained LANSaveSync.exe, or LANSaveSync.app on a Mac. The shared ``savesync`` package is
pulled straight out of ``py_modules`` so the executable and the Decky plugin are
built from the identical source.

    pyinstaller windows/SaveSync.spec --noconfirm
"""

import os
import sys
from pathlib import Path

# SPECPATH is provided by PyInstaller and points at this file's directory.
REPO_ROOT = Path(SPECPATH).resolve().parent
PY_MODULES = REPO_ROOT / "py_modules"

# Data files keep the same relative layout the source tree uses, so
# savesync_win.paths_win.bundled() resolves them identically frozen or not.
datas = [
    (str(REPO_ROOT / "data" / "gamedb.json"), "data"),
    (str(REPO_ROOT / "windows" / "savesync_win" / "webui" / "index.html"),
     os.path.join("windows", "savesync_win", "webui")),
]

hiddenimports = [
    "savesync",
    "savesync.appinfo",
    "savesync.archive",
    "savesync.autosync",
    "savesync.identity",
    "savesync.users",
    "savesync.client",
    "savesync.discovery",
    "savesync.exclusions",
    "savesync.gamedb",
    "savesync.manifest",
    "savesync.matching",
    "savesync.p256",
    "savesync.pairing",
    "savesync.pake",
    "savesync.paths",
    "savesync.protocol",
    "savesync.provider",
    "savesync.rules",
    "savesync.server",
    "savesync.shortcuts",
    "savesync.state",
    "savesync.steamapps",
    "savesync.syncengine",
    "savesync.tls",
    "savesync.util",
    "savesync.vdf",
    "savesync.version",
    "savesync.versions",
    "savesync.wikidb",
]

a = Analysis(
    [str(REPO_ROOT / "windows" / "savesync_win" / "__main__.py")],
    pathex=[str(PY_MODULES), str(REPO_ROOT / "windows")],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    # Trim the GUI toolkits we never touch; the interface is served in a browser.
    excludes=["tkinter", "unittest", "pydoc_data", "test", "matplotlib", "numpy"],
    noarchive=False,
)

pyz = PYZ(a.pure)

if sys.platform == "darwin":
    sys.path[:0] = [str(REPO_ROOT / "windows"), str(PY_MODULES)]
    from savesync.version import VERSION
    from savesync_win.startup_mac import LABEL
    from savesync_win.tray import make_image

    icon = Path(workpath) / "LANSaveSync.icns"
    make_image(16).save(icon)

    # A folder inside the bundle rather than one file: it starts faster, and
    # macOS can check it.
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="LANSaveSync", console=False, upx=False)
    app = BUNDLE(
        COLLECT(exe, a.binaries, a.datas, name="LANSaveSync", upx=False),
        name="LANSaveSync.app",
        icon=str(icon),
        bundle_identifier=LABEL,
        version=VERSION,
        info_plist={
            # Only the menu bar icon, not one in the Dock too.
            "LSUIElement": True,
            # Without a window, macOS would slow its timers down.
            "LSAppNapIsDisabled": True,
            "NSLocalNetworkUsageDescription":
                "LAN Save Sync finds your other devices on this network to sync saves with them.",
            "NSDocumentsFolderUsageDescription": "Some games keep their saves in Documents.",
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="LANSaveSync",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        runtime_tmpdir=None,
        # Windowed: no console flashes up when launched from Explorer. Use
        # "LANSaveSync.exe --console" from a terminal for logs, or read savesync.log.
        console=False,
        disable_windowed_traceback=False,
        icon=str(REPO_ROOT / "assets" / "savesync.ico")
        if (REPO_ROOT / "assets" / "savesync.ico").is_file()
        else None,
    )
