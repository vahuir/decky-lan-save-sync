"""Ties shortcuts, prefixes and the save database into a list of syncable games.

This is the one place that knows how the two platforms differ:

* **Linux/SteamOS** - each game has its own Proton prefix under
  ``compatdata``; save roots live inside it.
* **Windows** - the game writes to the real user profile; there is no prefix.
* **macOS** - no prefix either, but the Windows locations are only a hint.

Everything downstream (server, client, sync engine) works with the resulting
:class:`GameEntry` list and never branches on platform again.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import paths, rules as sync_rules
from .appinfo import AppInfoReader
from .paths import find_library_folders
from .identity import is_game, make_key, shortcut_game, steam_game
from .gamedb import GameDB, SaveCandidate, resolve_save_locations
from .manifest import DEFAULT_EXCLUDES, Manifest, build_manifest, is_excluded
from .shortcuts import Shortcut, load_shortcuts, resolve_prefix_info
from .steamapps import SteamApp, load_cloudless_games
from .users import SteamUsers

CACHE_TTL = 30.0

#: Where a game came from.
ORIGIN_SHORTCUT = "shortcut"
ORIGIN_STEAM = "steam"


@dataclass
class GameEntry:
    """A game Steam Cloud does not cover, and where we believe it saves."""

    game_key: str
    app_name: str
    app_id: int = 0
    #: The name as looked up in the save databases.
    name_key: str = ""
    #: This device's own id for the game. ``game_key`` has the linked one.
    game_id: str = ""
    link: str = ""
    user_id: str = ""
    user_name: str = ""
    #: The save here is not the signed-in user's, so it is left alone.
    other_user: bool = False
    #: "shortcut" for a non-Steam game, "steam" for one without Steam Cloud.
    origin: str = ORIGIN_SHORTCUT
    save_path: str = ""
    save_source: str = ""
    confidence: float = 0.0
    prefix: str = ""
    #: How the prefix was located: "default", "launch_options" or "none".
    prefix_source: str = ""
    #: Why nothing resolved, phrased for the user.
    unresolved_reason: str = ""
    install_dir: str = ""
    enabled: bool = True
    #: Sync when the game starts and stops. Off still allows syncing by hand.
    auto_sync: bool = True
    candidates: List[SaveCandidate] = field(default_factory=list)
    exists: bool = False
    file_count: int = 0
    total_size: int = 0
    newest_mtime: float = 0.0
    last_play_time: int = 0

    @property
    def is_resolved(self) -> bool:
        return bool(self.save_path)

    def to_dict(self) -> Dict[str, object]:
        return {
            "game_key": self.game_key,
            "app_name": self.app_name,
            "app_id": self.app_id,
            "name_key": self.name_key,
            "game_id": self.game_id,
            "link": self.link,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "other_user": self.other_user,
            "origin": self.origin,
            "save_path": self.save_path,
            "save_source": self.save_source,
            "confidence": self.confidence,
            "prefix": self.prefix,
            "prefix_source": self.prefix_source,
            "unresolved_reason": self.unresolved_reason,
            "install_dir": self.install_dir,
            "enabled": self.enabled,
            "auto_sync": self.auto_sync,
            "exists": self.exists,
            "file_count": self.file_count,
            "total_size": self.total_size,
            "newest_mtime": self.newest_mtime,
            "last_play_time": self.last_play_time,
            "is_resolved": self.is_resolved,
            "candidates": [c.to_dict() for c in self.candidates],
        }


class GameProvider:
    """Enumerates syncable games for this device, with a short-lived cache."""

    def __init__(
        self,
        store,
        db: GameDB,
        logger: Optional[Callable[[str], None]] = None,
        wiki=None,
    ):
        self.store = store
        self.db = db
        #: Optional :class:`savesync.wikidb.WikiCache`. Read from during
        #: resolution, written to only by :meth:`lookup_online`, so a sweep
        #: never waits on the network.
        self.wiki = wiki
        self._wiki_db = None
        self._logger = logger
        self._appinfo = AppInfoReader(logger=self._log)
        self._cache: List[GameEntry] = []
        self._cache_time = 0.0
        self._cache_user = ""
        self.users = SteamUsers()
        self._steam_root: Optional[Path] = None
        self._libraries: Optional[List[Path]] = None

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(message)

    @property
    def steam_root(self) -> Optional[Path]:
        if self._steam_root is None:
            self._steam_root = paths.find_steam_root()
        return self._steam_root

    def invalidate(self) -> None:
        self._cache = []
        self._cache_time = 0.0
        self._steam_root = None
        self._libraries = None

    # -- enumeration -------------------------------------------------------

    def _owner(self, game: str, plays: Dict[str, int], candidates: List[str]) -> str:
        """Whose save is in a game's folder: the last user who played it here.

        Steam only writes play times down now and then, so what we saw
        ourselves counts too. "" when nobody can tell.
        """
        last = max(plays, key=lambda user: plays[user], default="")
        seen = self.store.player(game)
        if seen and (not last or seen["at"] >= plays[last]):
            return seen["user"]
        if not last and len(set(candidates)) == 1:
            last = candidates[0]
        if last:
            self.store.set_player(game, last, plays.get(last, 0), self._key(last, game))
        return last

    def _key(self, user: str, game: str) -> str:
        return make_key(user or "0", self.store.link(game) or game)

    def note_opened(self, entry: GameEntry) -> bool:
        """The signed-in user is playing this. True if it was another's until now."""
        user = self.users.current(self.steam_root)
        if not user:
            return False
        changed = self.store.set_player(
            entry.game_id, user, time.time(), self._key(user, entry.game_id)
        )
        if changed:
            self.invalidate()
        return changed

    def _not_ours(self, owner: str, current: str) -> str:
        """Why a save must be left alone, or "" if it is the signed-in user's."""
        if owner and owner == current:
            return ""
        if not owner:
            return (
                "Several Steam users share this device and none has played this game "
                "here yet, so it is not clear whose save this is. Play it once."
            )
        if not current:
            return "Could not tell which Steam user is signed in."
        name = self.users.name(self.steam_root, owner) or f"Steam user {owner}"
        return f"The save on this device is {name}'s. It syncs when they are signed in."

    def _build_entry(self, shortcut: Shortcut, game: str, owner: str) -> GameEntry:
        game_key = self._key(owner, game)
        self.store.adopt(game_key, shortcut.game_key)
        game_state = self.store.game(game_key)
        entry = GameEntry(
            game_key=game_key,
            name_key=shortcut.game_key,
            game_id=game,
            link=self.store.link(game),
            user_id=owner,
            user_name=self.users.name(self.steam_root, owner),
            app_name=shortcut.app_name,
            app_id=shortcut.app_id,
            origin=ORIGIN_STEAM if isinstance(shortcut, SteamApp) else ORIGIN_SHORTCUT,
            enabled=bool(game_state.get("enabled", True)),
            auto_sync=bool(game_state.get("auto_sync", True)),
            last_play_time=shortcut.last_play_time,
        )

        manual_path = game_state.get("manual_path") or None
        install_dir = shortcut.install_dir
        if install_dir:
            entry.install_dir = str(install_dir)

        if not paths.uses_prefixes():
            roots = paths.native_profile_roots()
        else:
            resolution = resolve_prefix_info(shortcut, self.steam_root, self._libraries)
            if resolution.prefix is None and manual_path:
                # The user picked the folder, so it needs no prefix to resolve.
                # This is the only way to sync a game that runs natively.
                roots = {}
            elif resolution.prefix is None:
                # No usable Proton prefix: either the game has never been
                # launched here, or its launch options point somewhere we could
                # not find. Either way there is nothing to sync from this device,
                # and guessing would be worse than saying so.
                entry.unresolved_reason = resolution.detail
                if getattr(shortcut, "has_linux_build", False) and not shortcut.compat_data_path:
                    entry.unresolved_reason = (
                        "No Proton prefix found. This game has a Linux version, which "
                        "saves outside Proton: pick its save folder yourself."
                    )
                self._log(f"no prefix for {shortcut.app_name!r}: {resolution.detail}")
                return entry
            else:
                entry.prefix = str(resolution.prefix)
                entry.prefix_source = resolution.source
                if resolution.source == "launch_options":
                    self._log(
                        f"{shortcut.app_name!r} uses a custom compatdata path: "
                        f"{resolution.prefix}"
                    )
                roots = paths.prefix_profile_roots(resolution.prefix)

        candidates = resolve_save_locations(
            game_name=shortcut.app_name,
            game_key=shortcut.game_key,
            db=self.db,
            roots=roots,
            install_dir=install_dir,
            manual_override=manual_path,
            wiki_db=self._wiki_db,
        )
        if paths.is_mac() and not manual_path:
            # A Mac port may save elsewhere, and a save put where the game
            # never looks would pass for a successful sync.
            candidates = [c for c in candidates if c.exists]
            if not candidates:
                entry.unresolved_reason = (
                    "Could not find this game's saves on this Mac. Play it once, "
                    "or choose its save folder yourself."
                )
        entry.candidates = candidates

        best = next((c for c in candidates if c.exists), None) or (
            candidates[0] if candidates else None
        )
        if best is not None:
            entry.save_path = best.path
            entry.save_source = best.source
            entry.confidence = best.confidence
            entry.exists = best.exists
            entry.file_count = best.file_count
            entry.total_size = best.total_size
            entry.newest_mtime = best.newest_mtime

        return entry

    def _steam_games(self, root: Optional[Path]) -> List[SteamApp]:
        """Installed Steam games without Steam Cloud, if the user wants them."""
        if root is None or not self.store.get_setting("steam_games_enabled", True):
            return []
        try:
            return load_cloudless_games(
                root, self._libraries or [], self._appinfo, logger=self._log
            )
        except Exception as exc:
            # Undocumented Steam files: never let them hide the shortcuts.
            self._log(f"could not enumerate Steam games: {exc}")
            return []

    def list_games(self, refresh: bool = False) -> List[GameEntry]:
        now = time.time()
        current = self.users.current(self.steam_root)
        if not refresh and self._cache and current == self._cache_user and (now - self._cache_time) < CACHE_TTL:
            return self._cache

        # Enumerate Steam libraries once for this whole sweep rather than
        # re-walking the filesystem for every shortcut.
        root = self.steam_root
        self._libraries = find_library_folders(root) if root else []
        # Snapshot the wiki cache once for the whole sweep rather than
        # rebuilding the index for every shortcut.
        self._wiki_db = self.wiki.as_db() if self.wiki is not None else None

        # The same shortcut can be there for several Steam users.
        shortcuts: Dict[str, List[Shortcut]] = {}
        for shortcut in load_shortcuts(root):
            shortcuts.setdefault(shortcut_game(shortcut.app_name), []).append(shortcut)
        for app in self._steam_games(root):
            shortcuts[steam_game(app.app_id)] = [app]

        played = self.users.apps(root)
        known = self.users.known(root)
        built: List[GameEntry] = []
        for game, copies in shortcuts.items():
            if isinstance(copies[0], SteamApp):
                app_id, candidates = copies[0].app_id, known
                plays = {u: apps[app_id].last_played for u, apps in played.items() if app_id in apps}
            else:
                candidates = [copy.steam_user_id for copy in copies]
                plays = {copy.steam_user_id: copy.last_play_time for copy in copies}
            owner = self._owner(game, {u: at for u, at in plays.items() if at > 0}, candidates)
            chosen = next((c for c in copies if c.steam_user_id == owner), copies[0])
            entry = self._build_entry(chosen, game, owner)
            reason = self._not_ours(owner, current)
            if reason:
                entry.save_path, entry.exists, entry.other_user = "", False, True
                entry.unresolved_reason = reason
            built.append(entry)

        # A game can be both a shortcut and a Steam install. Two entries for one
        # folder would overwrite each other's history; Steam's id is the surer one.
        seen: Dict[str, GameEntry] = {}
        folders = {
            os.path.normcase(entry.save_path)
            for entry in built
            if entry.save_path and entry.origin == ORIGIN_STEAM
        }
        for entry in built:
            if entry.origin == ORIGIN_SHORTCUT and os.path.normcase(entry.save_path) in folders:
                continue
            existing = seen.get(entry.game_key)
            if existing is None or (entry.exists and not existing.exists):
                seen[entry.game_key] = entry
        self._adopt_histories(list(seen.values()))

        self._cache = sorted(seen.values(), key=lambda e: e.app_name.lower())
        self._cache_time = now
        self._cache_user = current
        self._log(f"resolved {len(self._cache)} game(s) without Steam Cloud")
        return self._cache

    def _adopt_histories(self, entries: List[GameEntry]) -> None:
        """Hand the history kept by name before 0.6 to the game it was about."""
        by_name: Dict[str, List[GameEntry]] = {}
        for entry in entries:
            by_name.setdefault(entry.name_key, []).append(entry)
        old = self.store.all_games()
        for name, same in by_name.items():
            if (old.get(name) or {}).get("last_sync"):
                # Back then the first one with saves was the one that synced.
                winner = next((entry for entry in same if entry.exists), None)
                if winner:
                    self.store.adopt_history(winner.game_key, name)
                    for entry in same:
                        if entry is not winner:
                            self.store.forget_history(entry.game_key)

    def get(self, game_key: str, refresh: bool = False) -> Optional[GameEntry]:
        for entry in self.list_games(refresh=refresh):
            if entry.game_key == game_key:
                return entry
        return None

    def get_steam_app(self, app_id: int, refresh: bool = False) -> Optional[GameEntry]:
        """Find a Steam game by app id.

        By id rather than name, so that launching a Steam game *with* cloud
        saves never matches a shortcut that happens to share its name.
        """
        for entry in self.list_games(refresh=refresh):
            if entry.origin == ORIGIN_STEAM and entry.app_id == app_id:
                return entry
        return None

    def find(self, app_name: str, steam_app_id: int, refresh: bool = False) -> Optional[GameEntry]:
        """Find a game the way Steam's events name it; the id is 0 for a shortcut."""
        if steam_app_id:
            return self.get_steam_app(steam_app_id, refresh)
        game = shortcut_game(app_name)
        for entry in self.list_games(refresh=refresh):
            if entry.game_id == game:
                return entry
        return None

    def learn_names(self, game_key: str, game: str, user: str) -> None:
        """Names a peer sent with a save. Only the storage needs them."""

    # -- online lookup -----------------------------------------------------

    def lookup_online(self, game_key: str) -> bool:
        """Ask PCGamingWiki about one game. Blocking - call it in a thread."""
        if self.wiki is None:
            return False
        entry = self.get(game_key)
        if entry is None:
            return False
        if not self.wiki.fetch(entry.name_key, entry.app_name):
            return False
        self.invalidate()
        return True

    def lookup_missing_online(self, limit: int = 10) -> List[str]:
        """Look up the games nothing else could resolve.

        Returns the keys that gained a save location. Blocking, rate limited by
        the client, and capped per pass so a library full of obscure shortcuts
        cannot turn into a hundred requests in a row.
        """
        if self.wiki is None:
            return []

        pending = [
            entry
            for entry in self.list_games()
            if entry.enabled
            and not entry.is_resolved
            and not entry.other_user
            and self.wiki.should_try(entry.name_key)
        ]
        if not pending:
            return []

        self._log(f"looking up {min(len(pending), limit)} unresolved game(s) online")
        resolved: List[str] = []
        for entry in pending[:limit]:
            try:
                if self.wiki.fetch(entry.name_key, entry.app_name):
                    resolved.append(entry.game_key)
            except Exception as exc:  # a lookup must never break a sweep
                self._log(f"lookup of {entry.app_name!r} failed: {exc}")

        if resolved:
            self.invalidate()
        return resolved

    # -- manifests ---------------------------------------------------------

    def rules_for(self, game_key: str) -> sync_rules.Rules:
        """This device's own rules for which files to leave out."""
        return tuple(self.store.game(game_key).get("excludes") or ())

    def manifest(
        self, game_key: str, refresh: bool = False, rules: sync_rules.Rules = ()
    ) -> Manifest:
        """Hash a save folder, minus what our rules and any extra ones leave out."""
        entry = self.get(game_key, refresh=refresh)
        if entry is None or not entry.save_path:
            return Manifest()
        return build_manifest(
            Path(entry.save_path),
            rules=sync_rules.combine(self.rules_for(game_key), rules),
        )

    def set_link(self, game_key: str, target: str) -> None:
        """Treat a game as the same as another one, or as itself again with ``""``."""
        entry = self.get(game_key)
        if entry is None:
            raise ValueError("that game is not on this device")
        if target and (not is_game(target) or target == entry.game_id):
            raise ValueError("cannot link with that game")
        chosen = self.store.game(game_key)
        self.store.set_link(entry.game_id, target)
        key = self._key(entry.user_id, entry.game_id)
        self.store.copy_choices(chosen, key)
        self.store.forget_history(key)
        self.invalidate()

    # -- user choices ------------------------------------------------------

    def set_manual_path(self, game_key: str, path: str) -> str:
        """Point a game at a folder, or back at the detected one with ``""``."""
        chosen = os.path.expanduser(path.strip()) if path else ""
        if chosen:
            folder = Path(chosen)
            if not folder.is_absolute() or not folder.is_dir():
                raise ValueError(f"{chosen} is not a folder on this device")
            if not paths.uses_prefixes():
                roots = paths.native_profile_roots()
            else:
                entry = self.get(game_key)
                prefix = entry.prefix if entry else ""
                roots = paths.prefix_profile_roots(Path(prefix)) if prefix else {}
            if paths.is_too_broad(folder, roots.values()):
                raise ValueError(
                    f"{chosen} holds much more than one game's saves. Pick the game's own folder."
                )
        self.store.set_manual_path(game_key, chosen)
        self.invalidate()
        return chosen

    def set_rules(self, game_key: str, raw) -> sync_rules.Rules:
        cleaned = sync_rules.normalise(raw)
        self.store.set_game_rules(game_key, cleaned)
        return cleaned

    def browse_save(self, game_key: str, folder: str = "") -> Dict[str, object]:
        """One level of a save folder, with the rule that leaves each item out."""
        entry = self.get(game_key)
        if entry is None or not entry.save_path or not Path(entry.save_path).is_dir():
            raise ValueError("no save folder resolved for this game")
        root = Path(entry.save_path).resolve()
        target = (root / folder).resolve()
        if target != root and root not in target.parents:
            raise ValueError("that folder is outside the save folder")

        rules = self.rules_for(game_key)
        items: List[Dict[str, object]] = []
        with os.scandir(target) as children:
            for child in children:
                if child.is_symlink():
                    continue
                relpath = (target / child.name).relative_to(root).as_posix()
                is_folder = child.is_dir()
                files, size = 0, 0
                if is_folder:
                    for parent, _dirs, names in os.walk(child.path):
                        for name in names:
                            full = Path(parent) / name
                            if is_excluded(full.relative_to(root).as_posix(), DEFAULT_EXCLUDES):
                                continue
                            try:
                                size += full.lstat().st_size
                            except OSError:
                                continue
                            files += 1
                    if not files:
                        continue
                elif is_excluded(relpath, DEFAULT_EXCLUDES):
                    continue
                else:
                    files, size = 1, child.stat().st_size
                items.append(
                    {
                        "name": child.name,
                        "path": relpath,
                        "is_folder": is_folder,
                        "file_count": files,
                        "size": size,
                        "rule": sync_rules.matching_rule(relpath, rules, is_folder),
                    }
                )
        items.sort(key=lambda item: (not item["is_folder"], str(item["name"]).lower()))
        return {
            "folder": "" if target == root else target.relative_to(root).as_posix(),
            "items": items,
            "rules": list(rules),
        }
