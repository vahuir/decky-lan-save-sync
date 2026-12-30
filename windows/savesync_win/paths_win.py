"""Where the companion keeps its own data."""

from __future__ import annotations

import os
import sys
from pathlib import Path

#: From the first name of the project. Kept: changing it would lose the pairings.
APP_NAME = "LocalSavesSync"


def data_dir() -> Path:
    """Per-user application data, created on first use."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if not base and sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    root = Path(base) / APP_NAME if base else Path.home() / f".{APP_NAME.lower()}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def runtime_dir() -> Path:
    path = data_dir() / "runtime"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_file() -> Path:
    return data_dir() / "savesync.log"


def state_file() -> Path:
    return data_dir() / "state.json"


def bundled(relative: str) -> Path:
    """Resolve a file bundled into the PyInstaller one-file executable.

    PyInstaller unpacks data files into ``sys._MEIPASS`` at runtime; during
    normal development the same files sit in the repository.
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / relative
    return Path(__file__).resolve().parents[2] / relative
