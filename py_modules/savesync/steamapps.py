"""Enumerate installed Steam games that Steam Cloud does not cover.

Plenty of Steam games never enabled cloud saves, which leaves them exactly as
stranded as a non-Steam shortcut. They are turned into :class:`Shortcut`
objects, so everything from prefix resolution onwards is shared.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import paths, vdf
from .appinfo import AppInfoReader
from .shortcuts import Shortcut, _userdata_dirs


@dataclass
class SteamApp(Shortcut):
    """An installed Steam game without Steam Cloud."""

    has_linux_build: bool = False


def _lowered(block: Any) -> Dict[str, Any]:
    # Key case varies between Steam versions.
    return {str(k).lower(): v for k, v in block.items()} if isinstance(block, dict) else {}


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def load_installed(libraries: List[Path]) -> List[SteamApp]:
    """Every app with a manifest in any library, tools and runtimes included."""
    apps: Dict[int, SteamApp] = {}
    for library in libraries:
        steamapps = library / "steamapps"
        for manifest in sorted(steamapps.glob("appmanifest_*.acf")):
            try:
                state = _lowered(_lowered(vdf.load_text(manifest)).get("appstate"))
            except (OSError, ValueError):
                continue
            app_id = _int(state.get("appid"))
            name = str(state.get("name") or "").strip()
            if not app_id or not name or app_id in apps:
                continue
            install_dir = str(state.get("installdir") or "").strip()
            apps[app_id] = SteamApp(
                app_id=app_id,
                app_name=name,
                exe="",
                start_dir=str(steamapps / "common" / install_dir) if install_dir else "",
                last_play_time=_int(state.get("lastplayed")),
                app_id_candidates=[app_id],
            )
    return list(apps.values())


def load_launch_options(steam_root: Path) -> Dict[int, str]:
    """Launch options per app id.

    Steam keeps these per user. When several users set them for one game, the
    one who played it last wins: theirs is the prefix with the current save.
    """
    options: Dict[int, str] = {}
    played: Dict[int, int] = {}
    for user_dir in _userdata_dirs(steam_root):
        try:
            block = vdf.load_text(user_dir / "config" / "localconfig.vdf")
        except (OSError, ValueError):
            continue
        for key in ("userlocalconfigstore", "software", "valve", "steam", "apps"):
            block = _lowered(block).get(key)
        for app_id, entry in _lowered(block).items():
            values = _lowered(entry)
            text = str(values.get("launchoptions") or "")
            last = _int(values.get("lastplayed"))
            if text and app_id.isdigit() and last >= played.get(int(app_id), 0):
                options[int(app_id)] = text
                played[int(app_id)] = last
    return options


def load_cloudless_games(
    steam_root: Path,
    libraries: List[Path],
    reader: AppInfoReader,
    logger: Optional[Callable[[str], None]] = None,
) -> List[SteamApp]:
    """Installed Steam *games* that Steam Cloud does not back up."""
    installed = load_installed(libraries)
    infos = reader.lookup(steam_root, [app.app_id for app in installed])

    games: List[SteamApp] = []
    unknown: List[str] = []
    for app in installed:
        info = infos.get(app.app_id)
        if info is None:
            unknown.append(app.app_name)
            continue
        if info.app_type != "game" or info.has_cloud:
            continue
        # Prefer the metadata name: it is the same on every device, and the
        # name is what matches a game across them.
        app.app_name = info.name or app.app_name
        app.has_linux_build = info.has_linux_build
        games.append(app)

    if unknown and logger:
        logger(f"no Steam metadata, so left alone: {', '.join(sorted(unknown))}")

    # Launch options only matter for finding a Proton prefix.
    if games and not paths.is_windows():
        options = load_launch_options(steam_root)
        for app in games:
            app.launch_options = options.get(app.app_id, "")
    return games
