"""What makes a save the same one on every device: a Steam user and a game.

A key reads ``<account>.steam-<app id>`` or ``<account>.shortcut-<name>``. It
travels in URLs and names folders on the storage, so it only ever holds digits,
lowercase ASCII letters, dashes and one dot.
"""

from __future__ import annotations

import hashlib
import re
from typing import Optional, Tuple

from .util import slugify

#: 64-bit Steam ids are this plus the account number.
STEAM64_BASE = 76561197960265728
MAX_NAME = 100

_GAME = r"steam-[1-9]\d{0,9}|shortcut-[a-z0-9]+(?:-[a-z0-9]+)*"
_GAME_RE = re.compile(_GAME, re.ASCII)
_KEY_RE = re.compile(rf"(\d{{1,10}})\.({_GAME})", re.ASCII)


def account_id(value: object) -> str:
    """The account number, from either form of a Steam id. "" if it is neither."""
    try:
        number = int(str(value))
    except ValueError:
        return ""
    if number > STEAM64_BASE:
        number -= STEAM64_BASE
    return str(number) if 0 < number < 1 << 32 else ""


def steam_game(app_id: int) -> str:
    return f"steam-{app_id}"


def shortcut_game(name: str) -> str:
    """By name: the id Steam gives a shortcut differs between devices."""
    slug = slugify(name)
    if slug == "unknown" or len(slug) > MAX_NAME:
        # Nothing left of a name in another script, or too long for a folder.
        digest = hashlib.sha256(name.strip().encode("utf-8")).hexdigest()[:10]
        slug = f"{slug[:MAX_NAME].strip('-')}-{digest}"
    return f"shortcut-{slug}"


def make_key(user: str, game: str) -> str:
    return f"{user}.{game}"


def is_game(game: str) -> bool:
    return len(game) < 200 and _GAME_RE.fullmatch(game) is not None


def split_key(game_key: str) -> Optional[Tuple[str, str]]:
    """The user and the game in a key, or ``None`` if it is not a valid one."""
    match = _KEY_RE.fullmatch(game_key) if len(game_key) < 200 else None
    return (match.group(1), match.group(2)) if match else None
