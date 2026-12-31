"""What files the past versions of each save were made of.

Versions are known by one hash of all their files. Leaving a file out changes
that hash, and without the files behind it no past version could be recognised:
every device would look as if it had a save of its own. With them, the hash is
worked out again.

Kept apart from ``state.json``, which is written far more often.
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Dict, Iterable

from .manifest import Manifest, digest_of
from .rules import Rules, is_left_out

#: Versions just looked at, until it is known whether one is worth keeping.
MAX_RECENT = 8
#: Files remembered per game, over all its versions.
MAX_FILES = 20000

Hashes = Dict[str, str]


class Versions:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._recent: Dict[str, Dict[str, Hashes]] = {}

    def _path(self, game_key: str) -> Path:
        return self.folder / f"{game_key}.json"

    def _read(self, game_key: str) -> Dict[str, Hashes]:
        try:
            data = json.loads(self._path(game_key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, game_key: str, kept: Dict[str, Hashes]) -> None:
        # Losing this costs a question to the user at worst, never a save.
        with contextlib.suppress(OSError):
            self.folder.mkdir(parents=True, exist_ok=True)
            draft = self._path(game_key).with_suffix(".tmp")
            draft.write_text(json.dumps(kept, separators=(",", ":")), encoding="utf-8")
            os.replace(draft, self._path(game_key))

    def saw(self, game_key: str, manifest: Manifest) -> None:
        recent = self._recent.setdefault(game_key, {})
        digest = manifest.digest
        recent.pop(digest, None)
        recent[digest] = manifest.hashes
        while len(recent) > MAX_RECENT:
            del recent[next(iter(recent))]

    def keep(self, game_key: str, held: Iterable[str]) -> None:
        """Remember the files of these versions, given oldest first, and no others."""
        known = self._read(game_key)
        available = {**known, **self._recent.get(game_key, {})}
        kept: Dict[str, Hashes] = {}
        room = MAX_FILES
        for digest in reversed(list(held)):
            if digest in available and len(available[digest]) <= room:
                kept[digest] = available[digest]
                room -= len(available[digest])
        if kept.keys() != known.keys():
            self._write(game_key, kept)

    def leave_out(self, game_key: str, rules: Rules) -> Dict[str, str]:
        """What each known version is called once these files no longer count."""
        renamed: Dict[str, str] = {}
        kept: Dict[str, Hashes] = {}
        for digest, hashes in {**self._read(game_key), **self._recent.pop(game_key, {})}.items():
            left = {path: value for path, value in hashes.items() if not is_left_out(path, rules)}
            renamed[digest] = digest_of(left)
            kept[renamed[digest]] = left
        self._write(game_key, kept)
        return renamed
