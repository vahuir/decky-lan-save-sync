"""Decky backend for LAN Save Sync.

Runs on the SteamOS/Linux side. Owns the long-lived services (discovery and the
HTTP server) and exposes the plugin API the frontend calls through
``@decky/api``'s ``callable``.

All the real work lives in ``py_modules/savesync``, which the Windows companion
imports unchanged, so the two devices can never drift apart on protocol.
"""

import asyncio
import shutil
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

import decky

# Decky puts py_modules on the path, but be explicit so the plugin also runs
# under a plain interpreter during development.
PLUGIN_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PLUGIN_DIR / "py_modules"))

from savesync import protocol  # noqa: E402
from savesync.archive import list_backups, restore_backup  # noqa: E402
from savesync.autosync import AutoSync  # noqa: E402
from savesync.client import SyncClient  # noqa: E402
from savesync.discovery import DiscoveryService  # noqa: E402
from savesync.gamedb import GameDB  # noqa: E402
from savesync.pairing import PairingManager  # noqa: E402
from savesync.protocol import PeerUnavailable, ProtocolError  # noqa: E402
from savesync.provider import ORIGIN_STEAM, GameProvider  # noqa: E402
from savesync.server import SyncServer  # noqa: E402
from savesync.state import DEFAULT_PORT, KIND_HANDHELD, Store  # noqa: E402
from savesync.syncengine import SyncEngine  # noqa: E402
from savesync.identity import account_id  # noqa: E402
from savesync.version import VERSION  # noqa: E402
from savesync.wikidb import WikiCache  # noqa: E402

# Frontend event names.
EVT_PEERS = "savesync_peers_changed"
EVT_SYNC = "savesync_sync_event"
EVT_CONFLICT = "savesync_conflict"

#: The plugin's name up to 0.6.0. Decky names a plugin's folders after it.
OLD_NAME = "Local Saves Sync"
RENAMED = f"This plugin used to be called {OLD_NAME}. Uninstall that one to start this one."


#: How long a device gets to answer when somebody is waiting to play.
LAUNCH_PROBE_TIMEOUT = 2.0


def _settings_dir() -> Path:
    return Path(getattr(decky, "DECKY_PLUGIN_SETTINGS_DIR", "/tmp/savesync"))


def _runtime_dir() -> Path:
    return Path(getattr(decky, "DECKY_PLUGIN_RUNTIME_DIR", "/tmp/savesync-runtime"))


def _old_plugin_installed() -> bool:
    return PLUGIN_DIR.name != OLD_NAME and (PLUGIN_DIR.parent / OLD_NAME).is_dir()


def _adopt_old_data(settings: Path, runtime: Path) -> None:
    """Take over the pairings, history and backups kept under the old name."""
    old_settings = settings.parent / OLD_NAME
    if (settings / "state.json").exists() or not (old_settings / "state.json").is_file():
        return
    # The state goes last: until it is here, a failed move is tried again.
    for source, target in (
        (runtime.parent / OLD_NAME / "backups", runtime / "backups"),
        (old_settings / "wikicache.json", settings / "wikicache.json"),
        (old_settings / "state.json", settings / "state.json"),
    ):
        if source.exists() and not target.exists():
            shutil.move(str(source), str(target))
    decky.logger.info("took over the data of %s", OLD_NAME)


class Plugin:
    #: Why the plugin is not running, for the panel.
    blocked = ""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _main(self):
        decky.logger.info("LAN Save Sync %s starting", VERSION)

        self.settings_dir = _settings_dir()
        self.runtime_dir = _runtime_dir()
        self.settings_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)

        # Both would act as the same device, and overwrite each other's work.
        while _old_plugin_installed():
            self.blocked = RENAMED
            await asyncio.sleep(3)
        await asyncio.to_thread(_adopt_old_data, self.settings_dir, self.runtime_dir)
        self.blocked = ""

        self.store = Store(self.settings_dir / "state.json", platform_name="linux", kind=KIND_HANDHELD)
        self.db = GameDB.load(PLUGIN_DIR / "data" / "gamedb.json")
        decky.logger.info("loaded %d game(s) from the save database", len(self.db))

        self.wiki = WikiCache(self.settings_dir / "wikicache.json", logger=decky.logger.info)
        self.provider = GameProvider(
            self.store, self.db, logger=decky.logger.info, wiki=self.wiki
        )
        self.pairing = PairingManager()
        self.server = SyncServer(
            self.store,
            self.provider,
            self.pairing,
            self.runtime_dir,
            logger=decky.logger.info,
            on_peer_paired=self._on_peer_paired,
            on_remote_change=self._on_remote_change,
        )
        self.client = SyncClient(self.store, self.provider, self.runtime_dir, logger=decky.logger.info)
        self.engine = SyncEngine(self.store, self.provider, self.client, logger=decky.logger.info)
        self.discovery: Optional[DiscoveryService] = None
        self.auto = AutoSync(
            self.store,
            self.engine,
            online=self._online,
            peers=self._live_peers,
            report=self._report_auto_sync,
            logger=decky.logger.info,
        )
        self._reported_conflicts = set()

        port = await self.server.start(int(self.store.get_setting("port", DEFAULT_PORT)))
        if port != int(self.store.get_setting("port", DEFAULT_PORT)):
            self.store.set_setting("port", port)

        if self.store.get_setting("discovery_enabled", True):
            await self._start_discovery()

        decky.logger.info("LAN Save Sync ready on port %d", port)

        # Fill in the games the shipped database misses, off the critical path:
        # resolution itself only ever reads the cache, so nothing waits on this.
        if self.store.get_setting("wiki_lookup_enabled", True):
            asyncio.create_task(self._wiki_sweep())

        # Keep the plugin task alive; Decky cancels it on unload.
        while True:
            await asyncio.sleep(3600)

    async def _unload(self):
        decky.logger.info("LAN Save Sync unloading")
        if getattr(self, "auto", None):
            await self.auto.stop()
        if getattr(self, "discovery", None):
            await self.discovery.stop()
        if getattr(self, "server", None):
            await self.server.stop()

    async def _uninstall(self):
        decky.logger.info("LAN Save Sync uninstalled")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _start_discovery(self):
        self.discovery = DiscoveryService(
            device_id=self.store.device_id,
            device_name=self.store.device_name,
            platform="linux",
            api_port=self.server.port,
            version=VERSION,
            on_change=self._on_peers_changed,
            kind=self.store.kind,
            on_seen=self.store.meet_peer,
            logger=decky.logger.info,
        )
        await self.discovery.start()

    async def _wiki_sweep(self) -> None:
        """Look up unresolved games on PCGamingWiki, quietly and in the background."""
        try:
            resolved = await asyncio.to_thread(self.provider.lookup_missing_online)
            if resolved:
                decky.logger.info("found %d game(s) via PCGamingWiki", len(resolved))
        except Exception:
            decky.logger.error("wiki sweep failed: %s", traceback.format_exc())

    def _online(self):
        return {peer.device_id for peer in self.discovery.peers()} if self.discovery else set()

    async def _report_auto_sync(self, summary: Dict[str, Any]) -> None:
        synced = summary["synced"]
        names = ", ".join(sorted({outcome["peer_name"] for outcome in synced}))
        games = {outcome["game_key"] for outcome in synced}
        await decky.emit(EVT_SYNC, "automatic", names, str(len(games)))
        for conflict in summary["conflicts"]:
            # Once per conflict, not every time the device comes back.
            seen = (conflict["game_key"], conflict["local_digest"], conflict["remote_digest"])
            if seen not in self._reported_conflicts:
                self._reported_conflicts.add(seen)
                await decky.emit(EVT_CONFLICT, conflict["game_key"], conflict["app_name"])

    def _on_peers_changed(self):
        self.auto.peers_changed()
        asyncio.create_task(decky.emit(EVT_PEERS))

    def _on_peer_paired(self, peer: Dict[str, Any]):
        self._on_peers_changed()
        asyncio.create_task(
            decky.emit(EVT_SYNC, "paired", peer.get("name", ""), "")
        )

    def _on_remote_change(self, game_key: str, peer_name: str):
        async def tell():
            entry = await asyncio.to_thread(self.provider.get, game_key)
            name = entry.app_name if entry else game_key
            await decky.emit(EVT_SYNC, "received", peer_name, name)

        asyncio.create_task(tell())

    def _live_peer(self, device_id: str) -> Dict[str, Any]:
        """A stored peer, with its address refreshed from discovery.

        The stored address goes stale whenever DHCP hands the PC a new lease, so
        a live sighting always wins.
        """
        peer = self.store.get_peer(device_id)
        if peer is None:
            raise ProtocolError("that device is not paired with this one")
        if self.discovery:
            seen = self.discovery.get(device_id)
            if seen is not None:
                peer["address"] = seen.address
                peer["port"] = seen.port
        if not peer.get("address"):
            raise PeerUnavailable(f"{peer.get('name', 'That device')} is not on the network")
        return peer

    def _live_peers(self) -> List[Dict[str, Any]]:
        """Every paired device, at the address it was last seen on."""
        peers = []
        for device_id, peer in self.store.peers.items():
            try:
                peers.append(self._live_peer(device_id))
            except PeerUnavailable:
                peers.append(dict(peer))  # Reported as offline.
        return peers

    @staticmethod
    def _error(exc: Exception) -> Dict[str, Any]:
        return {"ok": False, "error": str(exc), "error_type": type(exc).__name__}

    # ------------------------------------------------------------------
    # Status and settings
    # ------------------------------------------------------------------

    async def get_status(self) -> Dict[str, Any]:
        if self.blocked:
            return {"ok": False, "error": self.blocked}
        discovered = []
        if self.discovery:
            paired_ids = set(self.store.peers)
            for peer in self.discovery.peers():
                payload = peer.to_dict()
                payload["is_paired"] = peer.device_id in paired_ids
                discovered.append(payload)

        session = self.pairing.session
        return {
            "ok": True,
            "version": VERSION,
            "device_id": self.store.device_id,
            "device_name": self.store.device_name,
            "platform": "linux",
            "port": self.server.port,
            "settings": self.store.settings,
            "peers": [
                {k: v for k, v in peer.items() if k != "token"}
                for peer in self.store.peers.values()
            ],
            "discovered": discovered,
            "pairing": session.to_dict() if session else None,
            "database_size": len(self.db),
            "wiki_cache_size": len(self.wiki),
        }

    async def set_device_name(self, name: str) -> Dict[str, Any]:
        self.store.device_name = name
        if self.discovery:
            self.discovery.device_name = self.store.device_name
            self.discovery.send()
        return {"ok": True, "device_name": self.store.device_name}

    async def update_settings(self, values: Dict[str, Any]) -> Dict[str, Any]:
        self.store.update_settings(values)

        if "discovery_enabled" in values:
            enabled = bool(values["discovery_enabled"])
            if enabled and not self.discovery:
                await self._start_discovery()
            elif not enabled and self.discovery:
                await self.discovery.stop()
                self.discovery = None

        if "steam_games_enabled" in values:
            self.provider.invalidate()

        return {"ok": True, "settings": self.store.settings}

    # ------------------------------------------------------------------
    # Games
    # ------------------------------------------------------------------

    async def get_games(self, refresh: bool = False) -> Dict[str, Any]:
        try:
            games = await asyncio.to_thread(self.provider.list_games, refresh)
            return {"ok": True, "games": [game.to_dict() for game in games]}
        except Exception as exc:
            decky.logger.error("get_games failed: %s", traceback.format_exc())
            return self._error(exc)

    async def set_manual_path(self, game_key: str, path: str) -> Dict[str, Any]:
        try:
            chosen = await asyncio.to_thread(self.provider.set_manual_path, game_key, path)
            return {"ok": True, "game_key": game_key, "path": chosen}
        except (ValueError, OSError) as exc:
            return self._error(exc)

    async def browse_save(self, game_key: str, folder: str = "") -> Dict[str, Any]:
        """List one level of a save folder, for choosing what to sync."""
        try:
            listing = await asyncio.to_thread(self.provider.browse_save, game_key, folder)
            return {"ok": True, **listing}
        except (ValueError, OSError) as exc:
            return self._error(exc)

    async def set_sync_rules(self, game_key: str, rules: List[str]) -> Dict[str, Any]:
        """Choose which files of a game are left out of every sync."""
        try:
            return {"ok": True, "rules": list(self.provider.set_rules(game_key, rules))}
        except ValueError as exc:
            return self._error(exc)

    async def set_game_enabled(self, game_key: str, enabled: bool) -> Dict[str, Any]:
        self.store.set_game_enabled(game_key, enabled)
        self.provider.invalidate()
        return {"ok": True, "game_key": game_key, "enabled": enabled}

    async def set_game_auto_sync(self, game_key: str, auto_sync: bool) -> Dict[str, Any]:
        self.store.set_game_auto_sync(game_key, auto_sync)
        self.provider.invalidate()
        return {"ok": True, "game_key": game_key, "auto_sync": auto_sync}

    async def get_link_options(self, game_key: str) -> Dict[str, Any]:
        """Games on other devices this one can be matched with by hand."""
        options = await self.client.link_options(self._live_peers(), game_key)
        return {"ok": True, "options": options}

    async def set_game_link(self, game_key: str, target: str) -> Dict[str, Any]:
        try:
            await asyncio.to_thread(self.provider.set_link, game_key, target)
            return {"ok": True}
        except ValueError as exc:
            return self._error(exc)

    async def lookup_online(self, game_key: str = "") -> Dict[str, Any]:
        """Ask PCGamingWiki where a game keeps its saves.

        With no ``game_key`` this sweeps every game nothing else resolved.
        """
        try:
            if game_key:
                found = await asyncio.to_thread(self.provider.lookup_online, game_key)
                return {"ok": True, "resolved": [game_key] if found else []}
            resolved = await asyncio.to_thread(self.provider.lookup_missing_online)
            return {"ok": True, "resolved": resolved}
        except Exception as exc:
            decky.logger.error("lookup_online failed: %s", traceback.format_exc())
            return self._error(exc)

    # ------------------------------------------------------------------
    # Pairing
    # ------------------------------------------------------------------

    async def start_pairing(self) -> Dict[str, Any]:
        session = self.pairing.start()
        decky.logger.info("pairing window open for %d seconds", session.seconds_remaining)
        return {"ok": True, "pairing": session.to_dict(), "port": self.server.port}

    async def cancel_pairing(self) -> Dict[str, Any]:
        self.pairing.cancel()
        return {"ok": True}

    async def pair_with(self, address: str, port: int, code: str) -> Dict[str, Any]:
        """Pair with a device that is showing a code (the Windows app)."""
        try:
            peer = await self.client.pair(address, int(port), code)
            self._on_peers_changed()
            return {"ok": True, "peer": {k: v for k, v in peer.items() if k != "token"}}
        except (PeerUnavailable, ProtocolError) as exc:
            return self._error(exc)
        except Exception as exc:
            decky.logger.error("pair_with failed: %s", traceback.format_exc())
            return self._error(exc)

    async def unpair(self, device_id: str) -> Dict[str, Any]:
        try:
            peer = self.store.get_peer(device_id)
            if peer is None:
                return {"ok": False, "error": "not paired with that device"}
            if self.discovery:
                seen = self.discovery.get(device_id)
                if seen:
                    peer["address"], peer["port"] = seen.address, seen.port
            await self.client.unpair(peer)
            asyncio.create_task(decky.emit(EVT_PEERS))
            return {"ok": True}
        except Exception as exc:
            return self._error(exc)

    async def refresh_peers(self) -> Dict[str, Any]:
        if self.discovery:
            self.discovery.refresh()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Syncing
    # ------------------------------------------------------------------

    async def get_sync_status(self, device_id: str, game_key: str) -> Dict[str, Any]:
        try:
            peer = self._live_peer(device_id)
            return {"ok": True, "status": await self.engine.status(peer, game_key)}
        except (PeerUnavailable, ProtocolError) as exc:
            return self._error(exc)

    async def get_all_sync_status(self) -> Dict[str, Any]:
        """Every game compared with every paired device."""
        return {"ok": True, **await self.engine.status_all(self._live_peers())}

    async def _announce(self, outcomes: List[Dict[str, Any]], game_key: str, app_name: str):
        if any(o.get("needs_user_choice") and not o.get("ok") for o in outcomes):
            await decky.emit(EVT_CONFLICT, game_key, app_name)
        for outcome in outcomes:
            if outcome.get("action") in (
                protocol.DIRECTION_UPLOAD,
                protocol.DIRECTION_DOWNLOAD,
            ):
                await decky.emit(EVT_SYNC, outcome["action"], outcome["peer_name"], app_name)

    async def sync_game(
        self, game_key: str, resolution: str = "", device_id: str = ""
    ) -> Dict[str, Any]:
        """Sync a game with every paired device.

        ``resolution`` answers a conflict: keep the version here, or ``device_id``'s.
        """
        try:
            peers = self._live_peers()
            if not peers:
                raise ProtocolError("pair a device first")
            results = await self.engine.sync_everywhere(
                peers, game_key, resolution or None, device_id
            )
            await self._announce(results, game_key, results[0].get("app_name", ""))
            return {"ok": True, "results": results}
        except (PeerUnavailable, ProtocolError) as exc:
            return self._error(exc)
        except Exception as exc:
            decky.logger.error("sync_game failed: %s", traceback.format_exc())
            return self._error(exc)

    async def sync_all(self) -> Dict[str, Any]:
        """Sync every game with every paired device."""
        try:
            summary = await self.engine.sync_all(self._live_peers())
            await decky.emit(EVT_SYNC, "sync_all", "", str(len(summary["synced"])))
            return {"ok": True, "summary": summary}
        except Exception as exc:
            decky.logger.error("sync_all failed: %s", traceback.format_exc())
            return self._error(exc)

    async def _opened(self, app_name: str, steam_app_id: int):
        """The game Steam says was opened, now noted as the signed-in user's.

        ``None`` if Steam Cloud covers it or it is not one we know.
        """
        entry = await asyncio.to_thread(self.provider.find, app_name, steam_app_id)
        if entry is None:
            return None
        changed = await asyncio.to_thread(self.provider.note_opened, entry)
        if changed or entry.other_user:
            entry = await asyncio.to_thread(self.provider.find, app_name, steam_app_id, True)
        return entry

    async def set_steam_user(self, steam_id: str) -> Dict[str, Any]:
        """Who Steam's own interface says is signed in."""
        self.provider.users.reported = account_id(steam_id)
        return {"ok": True}

    async def set_running_games(self, games: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The games Steam says are open right now.

        Corrects what the start and stop events left: one missed stop would
        otherwise keep that game from ever syncing.
        """
        keys = set()
        for game in games:
            entry = await self._opened(str(game["name"]), int(game.get("steam_app_id") or 0))
            if entry:
                keys.add(entry.game_key)
        self.store.running_games = keys
        return {"ok": True}

    async def get_launch_games(self) -> Dict[str, Any]:
        """The games to hold back until their save is up to date.

        The interface has to know beforehand: Steam only lets a launch be
        stopped at the very moment it is announced.
        """
        if not self.store.peers or not self.store.get_setting("auto_sync_on_game_launch", True):
            return {"ok": True, "games": []}
        entries = await asyncio.to_thread(self.provider.list_games)
        return {
            "ok": True,
            "games": [
                {
                    "name": entry.app_name,
                    "steam_app_id": entry.app_id if entry.origin == ORIGIN_STEAM else 0,
                }
                for entry in entries
                if entry.enabled and entry.auto_sync and entry.is_resolved
            ],
        }

    async def prepare_launch(self, app_name: str, steam_app_id: int = 0) -> Dict[str, Any]:
        """Get the newest save of a game whose launch is being held back.

        ``state`` is ``ready``, or why playing now may not be a good idea:
        ``conflict``, ``open`` on another device, or ``behind`` when a device is
        known to have a version that could not be fetched. Any other trouble is
        an ``error``, which is no reason to keep the player from playing.
        """
        entry = await asyncio.to_thread(self.provider.find, app_name, steam_app_id)
        if entry is None:
            return {"ok": True, "state": "ready", "reason": ""}
        # Steam says it is not open here, so a stop must have been missed.
        self.store.running_games.discard(entry.game_key)

        async def answers(peer: Dict[str, Any]) -> bool:
            try:
                await asyncio.wait_for(
                    self.client.probe(peer["address"], int(peer["port"])), LAUNCH_PROBE_TIMEOUT
                )
                return True
            except (asyncio.TimeoutError, PeerUnavailable, ProtocolError, KeyError, ValueError):
                return False

        peers = self._live_peers()
        up = await asyncio.gather(*(answers(peer) for peer in peers))
        peers = [peer for peer, ok in zip(peers, up) if ok]
        results = []
        if peers:
            results = await self.engine.sync_everywhere(peers, entry.game_key, automatic=True)

        def report(state: str, found: List[Dict[str, Any]], **more: Any) -> Dict[str, Any]:
            names = sorted({r.get("peer_name") or "another device" for r in found})
            reason = next((r["reason"] for r in found if r.get("reason")), "")
            return {
                "ok": True, "state": state, "reason": reason, "devices": ", ".join(names), **more
            }

        conflicts = [r for r in results if r.get("needs_user_choice") and not r["ok"]]
        if conflicts:
            return report("conflict", conflicts)
        opened = [r for r in results if r.get("state") == "open"]
        if opened:
            return report("open", opened)
        errors = [r for r in results if r.get("state") == "error"]
        ahead = self.store.ahead(entry.game_key)
        if ahead:
            troubles = {r.get("peer_id"): r.get("reason", "") for r in errors}
            reached = {peer["device_id"] for peer in peers}
            missing = [
                {
                    "peer_name": self.store.peers[peer_id].get("name"),
                    "reason": troubles.get(peer_id)
                    or ("" if peer_id in reached else "It is not on the network right now."),
                }
                for peer_id in ahead
            ]
            newest = max(note["newest"] for note in ahead.values())
            return report("behind", missing, newest=newest)
        return report("error", errors) if errors else report("ready", [])

    async def on_game_event(
        self, app_name: str, running: bool, steam_app_id: int = 0
    ) -> Dict[str, Any]:
        """Called by the frontend when a game starts or stops.

        ``steam_app_id`` is 0 for a non-Steam shortcut. For a Steam game it is
        what identifies it; most turn out to have Steam Cloud and are skipped.

        Only a stop syncs. By the time we hear of a start the game is already
        loading, and a save that arrived then could be missed and overwritten:
        that is what ``prepare_launch`` is for.
        """
        # Whatever the settings: other devices need to know what is open here.
        if running:
            entry = await self._opened(app_name, steam_app_id)
            if entry:
                self.store.running_games.add(entry.game_key)
            return {"ok": True, "skipped": "syncs once it is closed"}
        entry = await asyncio.to_thread(self.provider.find, app_name, steam_app_id)
        if entry:
            self.store.running_games.discard(entry.game_key)

        if not self.store.get_setting("auto_sync_on_game_close", True):
            return {"ok": True, "skipped": "disabled"}

        entry = await asyncio.to_thread(self.provider.find, app_name, steam_app_id, True)
        if entry is None:
            return {"ok": True, "skipped": "not a game this plugin syncs"}
        game_key = entry.game_key

        if not entry.auto_sync:
            return {"ok": True, "skipped": "automatic sync is off for this game"}

        if (
            entry is not None
            and entry.enabled
            and not entry.is_resolved
            and not entry.other_user
            and self.store.get_setting("wiki_lookup_enabled", True)
        ):
            # The game we are about to sync is not in the shipped database.
            # Spend one lookup on it now rather than silently skipping it.
            if await asyncio.to_thread(self.provider.lookup_online, game_key):
                entry = await asyncio.to_thread(self.provider.get, game_key, True)

        if entry is None or not entry.is_resolved or not entry.enabled:
            return {"ok": True, "skipped": "no save folder for this game"}

        # Devices that are simply not around right now come back as "offline".
        results = await self.engine.sync_everywhere(
            self._live_peers(), game_key, automatic=True
        )
        await self._announce(results, game_key, entry.app_name)
        return {"ok": True, "game_key": game_key, "results": results}

    # ------------------------------------------------------------------
    # Backups
    # ------------------------------------------------------------------

    def _backups(self, game_key: str) -> List[Dict[str, Any]]:
        root = self.runtime_dir / "backups"
        entry = self.provider.get(game_key)
        # Before version 0.6 they were filed under the game's name.
        older = list_backups(root, entry.name_key) if entry and entry.name_key else []
        return list_backups(root, game_key) + older

    async def get_backups(self, game_key: str) -> Dict[str, Any]:
        return {
            "ok": True,
            "backups": await asyncio.to_thread(self._backups, game_key),
        }

    async def restore_backup(self, game_key: str, backup_path: str) -> Dict[str, Any]:
        """Roll a game's saves back to one of our own snapshots."""
        try:
            entry = await asyncio.to_thread(self.provider.get, game_key)
            if entry is None or not entry.save_path:
                return {"ok": False, "error": "no save folder resolved for this game"}

            archive = Path(backup_path)
            backup_root = (self.runtime_dir / "backups").resolve()
            # Only ever restore from our own backup directory.
            if not archive.resolve().is_relative_to(backup_root) or not archive.is_file():
                return {"ok": False, "error": "unknown backup"}

            result = await asyncio.to_thread(
                restore_backup,
                archive,
                Path(entry.save_path),
                backup_root,
                game_key,
                int(self.store.get_setting("backup_keep", 10)),
                self.provider.rules_for(game_key),
            )
            self.provider.invalidate()
            return {"ok": True, "written": result.written, "deleted": result.deleted}
        except Exception as exc:
            decky.logger.error("restore_backup failed: %s", traceback.format_exc())
            return self._error(exc)
