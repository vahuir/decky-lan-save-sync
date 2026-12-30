# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the receiver. Builds for the system it runs on.

    pyinstaller receiver/Receiver.spec --noconfirm
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent

a = Analysis(
    [str(ROOT / "receiver" / "savesync_receiver" / "__main__.py")],
    pathex=[str(ROOT / "py_modules"), str(ROOT / "receiver")],
    excludes=["tkinter", "unittest", "pydoc_data", "test", "matplotlib", "numpy"],
)
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, name="lan-save-sync-receiver", console=True)
