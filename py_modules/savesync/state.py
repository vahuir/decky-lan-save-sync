"""Persistent configuration and sync state.

Stored as a single JSON document, written atomically so a crash mid-write
cannot leave the plugin with an unreadable config (which would strand every
pairing and every sync record).
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set

from . import rules as sync_rules
from .manifest import Manifest
from .tls import Identity, is_fingerprint
from .versions import Versions

DEFAULT_PORT = 42137

# How many past versions of each save are remembered, by digest.
MAX_HELD = 40

DEFAULT_SETTINGS: Dict[str, Any] = {
    "port": DEFAULT_PORT,
    "auto_sync_on_game_close": True,
    # Only the handheld can hold a game back until its save is here.
    "auto_sync_on_game_launch": True,
    "auto_sync_on_connect": True,
    "discovery_enabled": True,
    "wiki_lookup_enabled": True,
    "steam_games_enabled": True,
    "backup_keep": 10,
    "delete_extraneous": True,
    "notify_on_sync": True,
}


def default_device_name() -> str:
    try:
        hostname = socket.gethostname().split(".")[0]
    except OSError:
        hostname = ""
    return hostname or "Unknown device"


#: What a device is, for the others to show. The platform does not tell: the
#: storage runs on all of them.
KIND_COMPUTER = "computer"
KIND_HANDHELD = "handheld"
KIND_STORAGE = "storage"


class SaveBusy(Exception):
    """Another transfer is using this save."""


class Store:
    """Thread-safe JSON-backed state."""

    def __init__(self, path: Path, platform_name: str, kind: str = KIND_COMPUTER):
        self.path = Path(path)
        self.platform = platform_name
        self.kind = kind
        self._lock = threading.RLock()
        self._data: Dict[str, Any] = {}
        #: Games open on this device right now. Not saved.
        self.running_games: Set[str] = set()
        #: Saves being transferred: how many readers, or -1 while written.
        self._transfers: Dict[str, int] = {}
        self._versions = Versions(self.path.parent / "versions")
        self._identity: Optional[Identity] = None
        self.load()

    # -- persistence -------------------------------------------------------

    def load(self) -> None:
        with self._lock:
            data: Dict[str, Any] = {}
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, json.JSONDecodeError):
                data = {}

            data.setdefault("device_id", uuid.uuid4().hex)
            data.setdefault("device_name", default_device_name())
            data.setdefault("platform", self.platform)
            data.setdefault("peers", {})
            data.setdefault("games", {})
            #: Whose save is in each game's folder here: the last user to play.
            data.setdefault("players", {})
            #: Games the user matched by hand with one from another source.
            data.setdefault("links", {})
            settings = dict(DEFAULT_SETTINGS)
            settings.update(data.get("settings") or {})
            data["settings"] = settings

            # Without its certificate there is no telling who a device is.
            data["peers"] = {
                device_id: peer
                for device_id, peer in data["peers"].items()
                if is_fingerprint(peer.get("fingerprint"))
            }

            self._data = data
            self.save()

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=str(self.path.parent),
                prefix=".savesync-",
                suffix=".tmp",
                delete=False,
            )
            try:
                with handle:
                    json.dump(self._data, handle, indent=2, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(handle.name, self.path)
            except OSError:
                try:
                    os.unlink(handle.name)
                except OSError:
                    pass
                raise

    # -- identity ----------------------------------------------------------

    @property
    def device_id(self) -> str:
        return self._data["device_id"]

    @property
    def identity(self) -> Identity:
        """The certificate that proves to the paired devices that this is it."""
        with self._lock:
            if self._identity is None:
                self._identity = Identity(self.path.with_name("device.pem"))
            return self._identity

    @property
    def device_name(self) -> str:
        return self._data["device_name"]

    @device_name.setter
    def device_name(self, value: str) -> None:
        with self._lock:
            self._data["device_name"] = value.strip() or default_device_name()
            self.save()

    # -- settings ----------------------------------------------------------

    @property
    def settings(self) -> Dict[str, Any]:
        return dict(self._data["settings"])

    def get_setting(self, key: str, fallback: Any = None) -> Any:
        return self._data["settings"].get(key, DEFAULT_SETTINGS.get(key, fallback))

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock:
            self._data["settings"][key] = value
            self.save()

    def update_settings(self, values: Dict[str, Any]) -> None:
        with self._lock:
            self._data["settings"].update(values)
            self.save()

    # -- peers -------------------------------------------------------------

    @property
    def peers(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._data["peers"])

    def get_peer(self, device_id: str) -> Optional[Dict[str, Any]]:
        peer = self._data["peers"].get(device_id)
        return dict(peer) if peer else None

    def add_peer(
        self,
        device_id: str,
        name: str,
        token: str,
        platform_name: str = "",
        address: str = "",
        port: int = DEFAULT_PORT,
        kind: str = "",
        fingerprint: str = "",
    ) -> Dict[str, Any]:
        with self._lock:
            peer = {
                "device_id": device_id,
                "name": name,
                "token": token,
                "fingerprint": fingerprint,
                "platform": platform_name,
                "kind": kind,
                "address": address,
                "port": port,
                "paired_at": time.time(),
                "last_seen": time.time(),
            }
            self._data["peers"][device_id] = peer
            self.save()
            return dict(peer)

    def meet_peer(self, seen) -> None:
        """Keep what a paired device calls itself up to date with its announcements."""
        with self._lock:
            peer = self._data["peers"].get(seen.device_id)
            if not peer:
                return
            now = {"name": seen.device_name, "platform": seen.platform, "kind": seen.kind}
            if any(value and peer.get(field) != value for field, value in now.items()):
                peer.update({field: value for field, value in now.items() if value})
                self.save()

    def touch_peer(self, device_id: str, address: str = "", port: int = 0) -> None:
        with self._lock:
            peer = self._data["peers"].get(device_id)
            if not peer:
                return
            peer["last_seen"] = time.time()
            if address:
                peer["address"] = address
            if port:
                peer["port"] = port
            self.save()

    def remove_peer(self, device_id: str) -> bool:
        with self._lock:
            if device_id not in self._data["peers"]:
                return False
            del self._data["peers"][device_id]
            # Drop that peer's sync history so a re-pair starts clean.
            for game in self._data["games"].values():
                game.get("last_sync", {}).pop(device_id, None)
            self.save()
            return True

    def peer_token(self, device_id: str) -> Optional[str]:
        peer = self._data["peers"].get(device_id)
        return peer.get("token") if peer else None

    def find_peer_by_token(self, token: str) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        for peer in self._data["peers"].values():
            if secrets.compare_digest(str(peer.get("token", "")), token):
                return dict(peer)
        return None

    @contextmanager
    def transferring(self, game_key: str, writing: bool) -> Iterator[None]:
        """Keep a save from being written while anything else is using it.

        Refuses instead of waiting: two devices that sent each other the same
        save at once would otherwise wait forever.
        """
        with self._lock:
            users = self._transfers.get(game_key, 0)
            if users < 0 or (writing and users):
                raise SaveBusy(
                    f"{game_key} is syncing with another device right now. Try again in a moment."
                )
            self._transfers[game_key] = -1 if writing else users + 1
        try:
            yield
        finally:
            with self._lock:
                self._transfers[game_key] = 0 if writing else self._transfers[game_key] - 1

    # -- per-game state ----------------------------------------------------

    def game(self, game_key: str) -> Dict[str, Any]:
        with self._lock:
            entry = self._data["games"].setdefault(
                game_key,
                {
                    "manual_path": "",
                    "enabled": True,
                    "auto_sync": True,
                    "last_sync": {},
                },
            )
            entry.setdefault("last_sync", {})
            if "rules" not in entry:
                # Up to 0.6 each device had its own list.
                with suppress(ValueError):
                    old = sync_rules.normalise(entry.get("excludes") or [])
                    entry["rules"] = sync_rules.write_book(sync_rules.edited({}, old))
                entry.setdefault("rules", [])
                entry.pop("excludes", None)
            if "held" not in entry:
                synced = sorted(entry["last_sync"].values(), key=lambda r: r.get("timestamp", 0))
                entry["held"] = list(dict.fromkeys(r["digest"] for r in synced if r.get("digest")))
            entry.setdefault("enabled", True)
            entry.setdefault("auto_sync", True)
            entry.setdefault("manual_path", "")
            return entry

    def set_manual_path(self, game_key: str, path: str) -> None:
        with self._lock:
            game = self.game(game_key)
            if game["manual_path"] != (path or ""):
                # What the devices last agreed on described another folder.
                # Keeping it could pass this one off as a newer version.
                self._forget(game)
            game["manual_path"] = path or ""
            self.save()

    @staticmethod
    def _forget(game: Dict[str, Any]) -> None:
        game["last_sync"] = {}
        game["held"] = []
        game["ahead"] = {}
        # The peers still remember, so they have to be told not to go by it.
        game["forgotten"] = True

    def history_forgotten(self, game_key: str, peer_id: str) -> bool:
        """Whether what was once agreed with a peer says nothing about this save."""
        game = self.game(game_key)
        return bool(game.get("forgotten")) and peer_id not in game["last_sync"]

    def set_player(self, game: str, user: str, at: float, game_key: str) -> bool:
        """Note who played a game here last. True if it used to be someone else.

        Users of one device usually share the save folder. What is in it then
        does not continue the versions this user had synced before.
        """
        with self._lock:
            before = self._data["players"].get(game)
            if before == {"user": user, "at": at}:
                return False
            changed = before is not None and before["user"] != user
            if changed:
                self._forget(self.game(game_key))
            self._data["players"][game] = {"user": user, "at": at}
            self.save()
            return changed

    def player(self, game: str) -> Dict[str, Any]:
        return dict(self._data["players"].get(game) or {})

    def link(self, game: str) -> str:
        """The game this one was matched with by hand, or ""."""
        return str(self._data["links"].get(game) or "")

    def set_link(self, game: str, target: str) -> None:
        with self._lock:
            if target:
                self._data["links"][game] = target
            else:
                self._data["links"].pop(game, None)
            self.save()

    def forget_history(self, game_key: str) -> None:
        with self._lock:
            self._forget(self.game(game_key))
            self.save()

    def set_names(self, game_key: str, name: str, user_name: str) -> None:
        """What the storage calls a game, as told by the devices that have it."""
        with self._lock:
            game = self.game(game_key)
            names = {k: v for k, v in (("name", name), ("user_name", user_name)) if v}
            if any(game.get(k) != v for k, v in names.items()):
                game.update(names)
                self.save()

    def copy_choices(self, source: Dict[str, Any], game_key: str) -> None:
        """Give a game the choices of another, but none of its history."""
        with self._lock:
            game = self.game(game_key)
            for field in ("manual_path", "enabled", "auto_sync", "rules"):
                if field in source:
                    game[field] = source[field]
            self.save()

    def set_game_enabled(self, game_key: str, enabled: bool) -> None:
        with self._lock:
            self.game(game_key)["enabled"] = bool(enabled)
            self.save()

    def set_game_auto_sync(self, game_key: str, auto_sync: bool) -> None:
        with self._lock:
            self.game(game_key)["auto_sync"] = bool(auto_sync)
            self.save()

    # Which files a game leaves out. Change them through ``exclusions``.

    def rule_book(self, game_key: str) -> sync_rules.Book:
        with self._lock:
            return sync_rules.read_book(self.game(game_key)["rules"])

    def rules(self, game_key: str) -> sync_rules.Rules:
        return sync_rules.in_force(self.rule_book(game_key))

    def set_rule_book(self, game_key: str, book: sync_rules.Book, uncovered: bool) -> None:
        """Change what is left out, and the names of the past versions with it.

        ``uncovered`` says that files here that did not count now do. No past
        version knows of them, so none can tell whose are the good ones.
        """
        with self._lock:
            before = self.rules(game_key)
            game = self.game(game_key)
            game["rules"] = sync_rules.write_book(book)
            after = sync_rules.in_force(book)
            if before != after:
                notes = [*game["last_sync"].values(), *game.get("ahead", {}).values()]
                if uncovered:
                    game["held"] = []
                    for note in notes:
                        note["digest"] = ""
                else:
                    names = self._versions.leave_out(game_key, after)
                    held = [names.get(digest, digest) for digest in game["held"]]
                    # Versions that only differed in those files are now one.
                    game["held"] = list(dict.fromkeys(reversed(held)))[::-1]
                    for note in notes:
                        note["digest"] = names.get(note["digest"], note["digest"])
            self.save()

    def saw_version(self, game_key: str, manifest: Manifest) -> None:
        """Note the files of a version, in case it becomes part of the history."""
        with self._lock:
            self._versions.saw(game_key, manifest)

    def last_sync_digest(self, game_key: str, peer_id: str) -> Optional[str]:
        record = self.game(game_key)["last_sync"].get(peer_id)
        return (record.get("digest") or None) if record else None

    def record_sync(
        self,
        game_key: str,
        peer_id: str,
        digest: str,
        direction: str,
        files: int = 0,
        size: int = 0,
    ) -> None:
        """Remember the common ancestor after a successful sync."""
        with self._lock:
            self._hold(game_key, digest)
            self.game(game_key)["last_sync"][peer_id] = {
                "digest": digest,
                "direction": direction,
                "timestamp": time.time(),
                "files": files,
                "size": size,
            }
            self.game(game_key).get("ahead", {}).pop(peer_id, None)
            self.save()

    def _hold(self, game_key: str, digest: str) -> None:
        held = self.game(game_key)["held"]
        if digest in held:
            held.remove(digest)
        held.append(digest)
        del held[:-MAX_HELD]
        self._versions.keep(game_key, held)

    def note_held(self, game_key: str, *digests: str) -> None:
        """Remember versions this device has had, or that its user turned down.

        With three or more devices, two of them can get the same version from a
        third without ever comparing notes. Finding a peer still on one of these
        is what shows that it is behind, rather than in conflict.
        """
        with self._lock:
            for digest in filter(None, digests):
                self._hold(game_key, digest)
            self.save()

    def note_ahead(self, game_key: str, peer_id: str, digest: str, newest: float = 0) -> None:
        """Remember that a peer has a version this device lacks, or "" that it has none.

        It outlives the peer's visit, so that the player can be warned of it.
        """
        with self._lock:
            ahead = self.game(game_key).setdefault("ahead", {})
            note = {"digest": digest, "newest": newest} if digest else None
            if ahead.get(peer_id) == note:
                return
            if note:
                ahead[peer_id] = note
            else:
                del ahead[peer_id]
            self.save()

    def ahead(self, game_key: str) -> Dict[str, Dict[str, Any]]:
        """The paired devices known to have a version this one never had."""
        with self._lock:
            game = self.game(game_key)
            return {
                peer_id: dict(note)
                for peer_id, note in game.get("ahead", {}).items()
                if peer_id in self._data["peers"]
                and note["digest"]
                and note["digest"] not in game["held"]
            }

    def held_versions(self, game_key: str) -> List[str]:
        """Versions this device has had, oldest first."""
        with self._lock:
            return list(self.game(game_key)["held"])

    def sync_history(self, game_key: str) -> Dict[str, Any]:
        return dict(self.game(game_key)["last_sync"])

    def all_games(self) -> Dict[str, Any]:
        return dict(self._data["games"])

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "platform": self._data.get("platform", self.platform),
            "settings": self.settings,
            "peers": [
                {k: v for k, v in peer.items() if k != "token"}
                for peer in self._data["peers"].values()
            ],
        }
