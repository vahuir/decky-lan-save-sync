"""The storage's list of games: whatever its folder holds.

``saves/<Steam account>/<game>/`` has the files exactly as the devices do. Any
valid key is accepted, so a game shows up here the first time it is sent.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from savesync import rules as sync_rules
from savesync.archive import backup_directory
from savesync.identity import is_game, make_key, split_key
from savesync.manifest import Manifest, build_manifest
from savesync.provider import GameEntry
from savesync.rules import is_left_out
from savesync.state import SaveBusy


class StorageProvider:
    def __init__(self, store, saves: Path):
        self.store = store
        self.saves = Path(saves)

    def _entry(self, user: str, game: str) -> GameEntry:
        folder = self.saves / user / game
        game_key = make_key(user, game)
        known = self.store.all_games().get(game_key, {})
        return GameEntry(
            game_key=game_key,
            app_name=known.get("name") or game,
            origin="steam" if game.startswith("steam-") else "shortcut",
            game_id=game,
            user_id=user,
            user_name=known.get("user_name", ""),
            save_path=str(folder),
            save_source="storage",
            confidence=1.0,
            exists=any(files for _, _, files in os.walk(folder)),
        )

    def list_games(self, refresh: bool = False) -> List[GameEntry]:
        entries = []
        for user in sorted(self.saves.iterdir()) if self.saves.is_dir() else []:
            if not user.name.isdigit() or not user.is_dir():
                continue
            for folder in sorted(user.iterdir()):
                # Anything else is not ours: a sync being unpacked, a stray file.
                if folder.is_dir() and is_game(folder.name):
                    entries.append(self._entry(user.name, folder.name))
        found = [entry for entry in entries if entry.exists]
        return sorted(found, key=lambda entry: (entry.user_id, entry.app_name.lower()))

    def get(self, game_key: str, refresh: bool = False) -> Optional[GameEntry]:
        # The key comes from the network and becomes a folder: check it first.
        parts = split_key(game_key)
        return self._entry(*parts) if parts else None

    def rules_for(self, game_key: str) -> sync_rules.Rules:
        return self.store.rules(game_key)

    def drop_left_out(self, game_key: str) -> None:
        """Delete the files that the devices no longer share, after a backup."""
        parts, rules = split_key(game_key), self.rules_for(game_key)
        folder = self.saves.joinpath(*parts) if parts else None
        if not rules or folder is None or not folder.is_dir():
            return
        found = [path for path in build_manifest(folder).files if is_left_out(path, rules)]
        if not found:
            return
        try:
            with self.store.transferring(game_key, writing=True):
                backup_directory(
                    folder, self.saves.parent / "backups", game_key,
                    int(self.store.get_setting("backup_keep")),
                )
                for path in found:
                    (folder / path).unlink(missing_ok=True)
        except SaveBusy:
            pass  # The next sync tries again.

    def manifest(
        self, game_key: str, refresh: bool = False, rules: sync_rules.Rules = ()
    ) -> Manifest:
        parts = split_key(game_key)
        if not parts:
            return Manifest()
        rules = sync_rules.combine(self.rules_for(game_key), rules)
        return build_manifest(self.saves.joinpath(*parts), rules=rules)

    def learn_names(self, game_key: str, game: str, user: str) -> None:
        self.store.set_names(game_key, game, user)

    def invalidate(self) -> None:
        """Nothing is cached."""
