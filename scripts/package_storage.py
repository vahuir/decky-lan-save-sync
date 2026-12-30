#!/usr/bin/env python3
"""Pack the storage's source, to run it with Python or build it with Docker.

    python scripts/package_storage.py   ->  out/LANSaveSync-storage.tar.gz

Not a zip: plugin stores take the only zip of a release to be the plugin.
"""

import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "out" / "LANSaveSync-storage.tar.gz"


def plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """The same whoever packs it, and on whatever system."""
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mode = 0o644
    return info


files = [ROOT / "LICENSE", *(ROOT / "storage").rglob("*"), *(ROOT / "py_modules/savesync").rglob("*")]
TARGET.parent.mkdir(exist_ok=True)
with tarfile.open(TARGET, "w:gz") as archive:
    for file in files:
        if file.is_file() and "__pycache__" not in file.parts:
            name = f"LANSaveSync-storage/{file.relative_to(ROOT).as_posix()}"
            archive.add(file, name, filter=plain)
print(TARGET)
