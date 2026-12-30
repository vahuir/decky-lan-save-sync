"""Work out where a non-Steam game keeps its saves.

Two strategies, in order of confidence:

1. **Curated database** (``data/gamedb.json``) - exact, hand-checked paths for
   popular non-Steam titles, written with Windows placeholders so one entry
   serves both devices.
2. **Heuristic scan** - for anything not in the DB, walk the standard save roots
   looking for a directory whose name resembles the game, skipping caches, logs
   and crash dumps.

Whatever we guess, the user can always override the folder from the UI; the
override wins over both strategies.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, asdict
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .paths import expand_template, save_roots
from .util import slugify

#: Directory names that are never a save folder.
JUNK_DIR_NAMES = {
    "cache", "caches", "logs", "log", "crashes", "crashdumps", "crash reports",
    "temp", "tmp", "shadercache", "shader_cache", "gpucache", "gpu_cache",
    "webcache", "code cache", "blob_storage", "databases", "dawncache",
    "unity", "unity3d", "diagnostics", "telemetry", "analytics", "downloads",
    "screenshots", "video", "videos", "movies", "packages", "installer",
}

#: Extensions that suggest a directory really does hold save data.
SAVE_FILE_HINTS = {
    ".sav", ".save", ".dat", ".slot", ".profile", ".es3", ".db", ".sqlite",
    ".json", ".xml", ".cfg", ".ini", ".bin", ".sl2", ".ess", ".fos", ".rpgsave",
}

#: Roots searched by the heuristic, most likely first.
HEURISTIC_ROOTS = (
    "winAppData",
    "winLocalAppData",
    "winLocalAppDataLow",
    "winSavedGames",
    "winMyGames",
    "winDocuments",
)

#: Roots whose immediate children are usually a *publisher*, not the game.
NESTED_ROOTS = {"winMyGames", "winDocuments", "winSavedGames", "winLocalAppDataLow"}


@dataclass
class SaveCandidate:
    """A directory that may hold this game's saves."""

    path: str
    source: str  # "manual" | "db" | "heuristic"
    confidence: float
    label: str = ""
    exists: bool = False
    file_count: int = 0
    total_size: int = 0
    newest_mtime: float = 0.0

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


class GameDB:
    """The curated save-location database."""

    def __init__(self, data: Optional[Dict] = None):
        payload = data or {}
        self.version = int(payload.get("version", 1))
        raw_games = payload.get("games", {}) or {}
        self.games: Dict[str, Dict] = {}
        self._alias_index: Dict[str, str] = {}

        for key, entry in raw_games.items():
            normalised = slugify(key)
            self.games[normalised] = entry
            self._alias_index[normalised] = normalised
            for alias in entry.get("aliases", []) or []:
                self._alias_index[slugify(alias)] = normalised
            name = entry.get("name")
            if name:
                self._alias_index[slugify(name)] = normalised

    @classmethod
    def load(cls, path: Path) -> "GameDB":
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return cls(json.load(handle))
        except (OSError, json.JSONDecodeError):
            # A missing or corrupt DB degrades to heuristics only.
            return cls({})

    def __len__(self) -> int:
        return len(self.games)

    def lookup(self, game_key: str) -> Optional[Dict]:
        canonical = self._alias_index.get(game_key)
        return self.games.get(canonical) if canonical else None


def _dir_stats(path: Path, max_entries: int = 20000) -> Dict[str, float]:
    """Cheap summary of a directory: file count, size, newest mtime."""
    count = 0
    size = 0
    newest = 0.0
    try:
        for root, dirnames, filenames in os.walk(path):
            dirnames[:] = [d for d in dirnames if d.lower() not in JUNK_DIR_NAMES]
            for filename in filenames:
                full = Path(root) / filename
                try:
                    stat = full.stat()
                except OSError:
                    continue
                count += 1
                size += stat.st_size
                newest = max(newest, stat.st_mtime)
                if count >= max_entries:
                    return {"file_count": count, "total_size": size, "newest_mtime": newest}
    except OSError:
        pass
    return {"file_count": count, "total_size": size, "newest_mtime": newest}


def _annotate(candidate: SaveCandidate) -> SaveCandidate:
    path = Path(candidate.path)
    try:
        is_dir = path.is_dir()
    except OSError:
        is_dir = False  # macOS can deny access to Documents.
    if is_dir:
        stats = _dir_stats(path)
        candidate.exists = True
        candidate.file_count = int(stats["file_count"])
        candidate.total_size = int(stats["total_size"])
        candidate.newest_mtime = stats["newest_mtime"]
    return candidate


def _name_similarity(game_name: str, dir_name: str) -> float:
    game_slug = slugify(game_name)
    dir_slug = slugify(dir_name)
    if not game_slug or not dir_slug:
        return 0.0
    if game_slug == dir_slug:
        return 1.0
    # "Balatro" matching a "Balatro Demo" folder, or vice versa.
    if game_slug in dir_slug or dir_slug in game_slug:
        shorter, longer = sorted((game_slug, dir_slug), key=len)
        return 0.75 + 0.2 * (len(shorter) / len(longer))
    ratio = SequenceMatcher(None, game_slug, dir_slug).ratio()
    # Compare with separators removed too: "DeadCells" vs "dead-cells".
    compact = SequenceMatcher(
        None, game_slug.replace("-", ""), dir_slug.replace("-", "")
    ).ratio()
    return max(ratio, compact)


def _looks_like_saves(path: Path) -> bool:
    """Does this directory contain anything that resembles save data?"""
    try:
        for index, entry in enumerate(path.rglob("*")):
            if index > 400:
                break
            if entry.is_file() and entry.suffix.lower() in SAVE_FILE_HINTS:
                return True
    except OSError:
        return False
    return False


def heuristic_candidates(
    game_name: str,
    roots: Dict[str, Path],
    threshold: float = 0.62,
    limit: int = 8,
) -> List[SaveCandidate]:
    """Scan the standard save roots for a directory matching ``game_name``."""
    found: List[SaveCandidate] = []
    seen: set = set()

    for root_key in HEURISTIC_ROOTS:
        root = roots.get(root_key)
        if root is None or not root.is_dir():
            continue

        # Depth 1 = the game folder directly; depth 2 = publisher/game.
        depths = [1, 2] if root_key in NESTED_ROOTS else [1]
        for depth in depths:
            pattern = "/".join(["*"] * depth)
            try:
                children = list(root.glob(pattern))
            except OSError:
                continue

            for child in children:
                if not child.is_dir() or child.name.lower() in JUNK_DIR_NAMES:
                    continue
                # On a Mac, Steam itself lives among the games' folders.
                if any((folder / "steamapps").is_dir() for folder in (child, child.parent)):
                    continue
                resolved = str(child)
                if resolved in seen:
                    continue

                score = _name_similarity(game_name, child.name)
                if depth == 2 and score < threshold:
                    # A publisher folder may carry the studio name while the
                    # game folder inside matches; the depth-2 pass covers that.
                    continue
                if score < threshold:
                    continue

                seen.add(resolved)
                confidence = min(0.7, score * 0.7)
                if _looks_like_saves(child):
                    confidence = min(0.85, confidence + 0.15)

                found.append(
                    _annotate(
                        SaveCandidate(
                            path=resolved,
                            source="heuristic",
                            confidence=round(confidence, 3),
                            label=f"{root_key}/{child.name}",
                        )
                    )
                )

    found.sort(key=lambda c: (c.confidence, c.newest_mtime), reverse=True)
    return found[:limit]


def db_candidates(
    entry: Dict,
    roots: Dict[str, Path],
    install_dir: Optional[Path],
    source: str = "db",
    confidence: float = 0.98,
) -> List[SaveCandidate]:
    """Expand a DB entry's templates for this device.

    ``source`` distinguishes the curated database from an entry looked up on
    PCGamingWiki, which is trusted slightly less: it is machine-translated from
    a page that documents whichever build the editor happened to own.
    """
    candidates: List[SaveCandidate] = []
    for save in entry.get("saves", []) or []:
        template = save.get("path") if isinstance(save, dict) else save
        if not template:
            continue
        expanded = expand_template(str(template), roots, install_dir)
        if expanded is None:
            continue
        candidates.append(
            _annotate(
                SaveCandidate(
                    path=str(expanded),
                    source=source,
                    confidence=confidence,
                    label=str(template),
                )
            )
        )
    return candidates


def resolve_save_locations(
    game_name: str,
    game_key: str,
    db: GameDB,
    roots: Dict[str, Path],
    install_dir: Optional[Path] = None,
    manual_override: Optional[str] = None,
    wiki_db: Optional[GameDB] = None,
) -> List[SaveCandidate]:
    """Full resolution chain: manual override > curated DB > wiki cache > heuristics.

    ``wiki_db`` is the device's PCGamingWiki cache (see :mod:`savesync.wikidb`).
    It is consulted for games the curated database misses, and also *after* a
    curated entry that resolved to nothing on disk - that is exactly the case
    where our hand-written path has gone stale.
    """
    if manual_override:
        return [
            _annotate(
                SaveCandidate(
                    path=manual_override,
                    source="manual",
                    confidence=1.0,
                    label="user override",
                )
            )
        ]

    candidates: List[SaveCandidate] = []

    entry = db.lookup(game_key)
    if entry:
        candidates.extend(db_candidates(entry, roots, install_dir))

    if wiki_db is not None:
        wiki_entry = wiki_db.lookup(game_key)
        if wiki_entry:
            known = {c.path for c in candidates}
            candidates.extend(
                c
                for c in db_candidates(
                    wiki_entry, roots, install_dir, source="wiki", confidence=0.9
                )
                if c.path not in known
            )

    existing = [c for c in candidates if c.exists]
    if existing:
        return existing

    # Nothing on disk yet - still offer what we know, and fall back to the
    # heuristic in case this build stores its saves somewhere else entirely.
    return candidates + heuristic_candidates(game_name, roots)
