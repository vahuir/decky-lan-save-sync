"""Enumerate non-Steam shortcuts from Steam's ``shortcuts.vdf``.

Non-Steam games are the entire point of this plugin: Steam Cloud does not back
them up, so they are the saves worth syncing ourselves.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from . import vdf
from .paths import find_library_folders, find_steam_root
from .util import slugify


@dataclass
class Shortcut:
    """One non-Steam game added to Steam."""

    app_id: int
    app_name: str
    exe: str
    start_dir: str
    last_play_time: int = 0
    steam_user_id: str = ""
    #: Every plausible compatdata folder name, best guess first.
    app_id_candidates: List[int] = field(default_factory=list)

    @property
    def game_key(self) -> str:
        return slugify(self.app_name)

    @property
    def install_dir(self) -> Optional[Path]:
        cleaned = (self.start_dir or "").strip().strip('"')
        if not cleaned:
            return None
        return Path(cleaned.replace("\\", "/"))

    def to_dict(self) -> Dict[str, object]:
        return {
            "app_id": self.app_id,
            "app_name": self.app_name,
            "game_key": self.game_key,
            "exe": self.exe,
            "start_dir": self.start_dir,
            "last_play_time": self.last_play_time,
            "steam_user_id": self.steam_user_id,
        }


def legacy_app_id(exe: str, app_name: str) -> int:
    """The CRC-derived 32-bit id Steam uses for a non-Steam shortcut.

    Steam names the shortcut's ``compatdata`` folder after this value. Newer
    clients also write an ``appid`` key into shortcuts.vdf, but it is stored as
    a *signed* int32, so it has to be masked back to unsigned before use.
    """
    payload = (exe + app_name).encode("utf-8")
    return (zlib.crc32(payload) | 0x80000000) & 0xFFFFFFFF


def _app_id_candidates(entry: Dict[str, object], exe: str, app_name: str) -> List[int]:
    candidates: List[int] = []

    raw = entry.get("appid")
    if isinstance(raw, int):
        candidates.append(raw & 0xFFFFFFFF)

    # Steam has historically used both the quoted and unquoted exe string when
    # computing the CRC, so try both rather than guessing.
    for exe_variant in (exe, exe.strip('"'), f'"{exe.strip(chr(34))}"'):
        candidate = legacy_app_id(exe_variant, app_name)
        if candidate not in candidates:
            candidates.append(candidate)

    return candidates


def _userdata_dirs(steam_root: Path) -> List[Path]:
    userdata = steam_root / "userdata"
    if not userdata.is_dir():
        return []
    dirs = []
    for child in sorted(userdata.iterdir()):
        if child.is_dir() and child.name not in ("0", "anonymous"):
            dirs.append(child)
    return dirs


def load_shortcuts(steam_root: Optional[Path] = None) -> List[Shortcut]:
    """Read every non-Steam shortcut for every local Steam user."""
    steam_root = steam_root or find_steam_root()
    if steam_root is None:
        return []

    shortcuts: List[Shortcut] = []
    for user_dir in _userdata_dirs(steam_root):
        manifest = user_dir / "config" / "shortcuts.vdf"
        if not manifest.is_file():
            continue
        try:
            parsed = vdf.load_binary(manifest)
        except Exception:
            # One unreadable user profile should not hide the others.
            continue

        block = parsed.get("shortcuts") or parsed.get("Shortcuts") or {}
        if not isinstance(block, dict):
            continue

        for entry in block.values():
            if not isinstance(entry, dict):
                continue
            # Keys vary in case between Steam versions.
            lowered = {str(k).lower(): v for k, v in entry.items()}
            app_name = str(lowered.get("appname") or lowered.get("gamename") or "").strip()
            if not app_name:
                continue
            exe = str(lowered.get("exe") or lowered.get("unquotedexe") or "")
            start_dir = str(lowered.get("startdir") or lowered.get("unquotedstartdir") or "")
            candidates = _app_id_candidates(lowered, exe, app_name)

            shortcuts.append(
                Shortcut(
                    app_id=candidates[0] if candidates else 0,
                    app_name=app_name,
                    exe=exe,
                    start_dir=start_dir,
                    last_play_time=int(lowered.get("lastplaytime") or 0),
                    steam_user_id=user_dir.name,
                    app_id_candidates=candidates,
                )
            )

    return shortcuts


def resolve_prefix(
    shortcut: Shortcut,
    steam_root: Optional[Path] = None,
    libraries: Optional[List[Path]] = None,
) -> Optional[Path]:
    """Find the Proton prefix belonging to a shortcut.

    Tries each candidate app id against every Steam library, since the prefix
    lands in whichever library the game was installed to (SD card included).

    ``libraries`` lets a caller resolving many shortcuts enumerate the libraries
    once: doing it per shortcut re-parses libraryfolders.vdf and re-walks
    /run/media for every game on the device.
    """
    if libraries is None:
        steam_root = steam_root or find_steam_root()
        if steam_root is None:
            return None
        libraries = find_library_folders(steam_root)

    for app_id in shortcut.app_id_candidates or [shortcut.app_id]:
        for library in libraries:
            prefix = library / "steamapps" / "compatdata" / str(app_id) / "pfx"
            if prefix.is_dir():
                return prefix
    return None
