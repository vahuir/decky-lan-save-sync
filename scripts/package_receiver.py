#!/usr/bin/env python3
"""Zip the receiver's source, to run it with Python or build it with Docker.

    python scripts/package_receiver.py   ->  out/lan-save-sync-receiver.zip
"""

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "out" / "lan-save-sync-receiver.zip"

files = [ROOT / "LICENSE", *(ROOT / "receiver").rglob("*"), *(ROOT / "py_modules/savesync").rglob("*")]
TARGET.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as archive:
    for file in files:
        if file.is_file() and "__pycache__" not in file.parts:
            archive.write(file, f"lan-save-sync-receiver/{file.relative_to(ROOT).as_posix()}")
print(TARGET)
