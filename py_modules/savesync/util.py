"""Small helpers shared by both sides of the sync."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Iterable, Optional


def slugify(name: str) -> str:
    """Normalise a game name into a stable cross-platform key.

    Both devices derive the same ``game_key`` from the shortcut name, which is
    how a shortcut called "Balatro" on the Deck is matched with the one on the
    Windows PC. Keep this deterministic: changing it invalidates every stored
    sync record.
    """
    # Strip trademark marks *before* normalising: NFKD would otherwise turn
    # "\u2122" into the letters "tm" and weld them onto the previous word.
    text = re.sub(r"[\u2122\u00ae\u00a9]", "", name)
    text = text.replace("&", " and ")
    # Drop apostrophes rather than splitting on them, so "Baldur's Gate"
    # becomes "baldurs-gate" instead of "baldur-s-gate".
    text = re.sub(r"[\u2019\u02bc']", "", text)
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-") or "unknown"


def sha256_file(path, chunk_size: int = 1024 * 1024) -> str:
    """Hash a file's contents, streaming so large saves do not blow up memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def human_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(num_bytes) < 1024.0 or unit == "GB":
            if unit == "B":
                return f"{int(num_bytes)} {unit}"
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} GB"


def first_existing(candidates: Iterable) -> Optional[object]:
    """Return the first candidate path that exists on disk, else ``None``."""
    for candidate in candidates:
        try:
            if candidate and candidate.exists():
                return candidate
        except OSError:
            continue
    return None
