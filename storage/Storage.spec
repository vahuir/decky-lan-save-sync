# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the storage. Builds for the system it runs on.

    pyinstaller storage/Storage.spec --noconfirm
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

a = Analysis(
    [str(ROOT / "storage" / "savesync_storage" / "__main__.py")],
    pathex=[str(ROOT / "py_modules"), str(ROOT / "storage")],
    excludes=["tkinter", "unittest", "pydoc_data", "test", "matplotlib", "numpy"],
)
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, name="LANSaveSync-storage", console=True)
