#!/usr/bin/env python3
"""Zip the storage's source, to run it with Python or build it with Docker.

    python scripts/package_storage.py   ->  out/LANSaveSync-storage.zip
"""

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "out" / "LANSaveSync-storage.zip"

files = [ROOT / "LICENSE", *(ROOT / "storage").rglob("*"), *(ROOT / "py_modules/savesync").rglob("*")]
TARGET.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(TARGET, "w", zipfile.ZIP_DEFLATED) as archive:
    for file in files:
        if file.is_file() and "__pycache__" not in file.parts:
            archive.write(file, f"LANSaveSync-storage/{file.relative_to(ROOT).as_posix()}")
print(TARGET)
