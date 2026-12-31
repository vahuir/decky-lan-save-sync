"""The companion application for Windows and macOS.

Runs two servers:

* the **sync server** on all interfaces, speaking the same authenticated
  protocol as the Decky plugin, and
* a **local control UI** bound to 127.0.0.1 only, which the tray icon opens in
  the browser. Keeping them apart means the friendly, unauthenticated UI is
  never reachable from the network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from aiohttp import web

from savesync import rules as sync_rules
from savesync.archive import list_backups
from savesync.autosync import AutoSync
from savesync.client import SyncClient
from savesync.discovery import DiscoveryService
from savesync.gamedb import GameDB
from savesync.matching import WAITING, Match, Matcher
from savesync.pairing import PairingManager
from savesync.paths import platform_name
from savesync.protocol import PeerUnavailable, ProtocolError
from savesync.provider import GameProvider
from savesync.server import SyncServer
from savesync.state import DEFAULT_PORT, Store
from savesync.syncengine import SyncEngine
from savesync.version import VERSION
from savesync.wikidb import WikiCache

from . import running
from .paths_win import bundled, data_dir, log_file, runtime_dir, state_file

if sys.platform == "darwin":
    from . import startup_mac as startup
else:
    from . import startup

UI_PORT = 42139
LOG = logging.getLogger("savesync")

# How often to look at which games are open, and for new ones to look for.
WATCH_INTERVAL = 10
FOLDERS_INTERVAL = 600


def configure_logging(verbose: bool = False) -> None:
    handlers: List[logging.Handler] = [logging.FileHandler(log_file(), encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        handlers=handlers,
        force=True,
    )


def already_running() -> bool:
    """Whether this user's SaveSync is open. Two would overwrite each other's state."""
    try:
        ours = json.loads(state_file().read_text(encoding="utf-8"))["device_id"]
        # No proxies: this never leaves the computer.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{UI_PORT}/api/status", timeout=5) as response:
            return json.load(response)["device_id"] == ours
    except (OSError, ValueError, KeyError, TypeError):
        return False


@web.middleware
async def _only_our_page(request: web.Request, handler):
    """Any website open in the browser can send requests here. Refuse them.

    The host is checked too, since a site can point its own name at this computer.
    """
    origin = request.headers.get("Origin")
    if request.url.host not in ("127.0.0.1", "localhost") or (
        origin is not None and origin != f"http://{request.host}"
    ):
        return web.json_response({"ok": False, "error": "not allowed"}, status=403)
    return await handler(request)


class SaveSyncApp:
    def __init__(self) -> None:
        self.store = Store(state_file(), platform_name=platform_name())
        self.db = GameDB.load(bundled("data/gamedb.json"))
        self.wiki = WikiCache(data_dir() / "wikicache.json", logger=LOG.info)
        self.provider = GameProvider(self.store, self.db, logger=LOG.info, wiki=self.wiki)
        self.pairing = PairingManager()
        self.runtime = runtime_dir()

        self.client = SyncClient(self.store, self.provider, self.runtime, logger=LOG.info)
        self.matcher = Matcher(
            self.store, self.client, on_change=self._match_changed,
            on_paired=lambda _peer: self._peers_changed(), logger=LOG.info,
        )
        #: Shows a notification, once there is an icon to show it from.
        self.notify: Callable[[str], None] = lambda _text: None
        self.server = SyncServer(
            self.store, self.provider, self.pairing, self.runtime, logger=LOG.info,
            on_peer_paired=lambda _peer: self._peers_changed(),
            on_remote_change=lambda _game, _peer: self._saves_changed(),
            matcher=self.matcher,
        )
        self.engine = SyncEngine(self.store, self.provider, self.client, logger=LOG.info)
        self.discovery: Optional[DiscoveryService] = None
        self.auto = AutoSync(
            self.store,
            self.engine,
            online=self._online,
            peers=self._live_peers,
            report=self._auto_synced,
            logger=LOG.info,
        )
        self._watcher: Optional[asyncio.Task] = None
        #: Goes up when saves change without the page asking, so it reloads.
        self.revision = 0

        self._ui_runner: Optional[web.AppRunner] = None
        self.ui_port = UI_PORT
        self._stopping = asyncio.Event()

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        LOG.info("LAN Save Sync (%s) %s starting", platform_name(), VERSION)
        LOG.info("%d games in the save database", len(self.db))
        try:
            startup.follow_moved_exe()
        except OSError as exc:
            LOG.warning("could not update starting on sign-in: %s", exc)

        # Before anything can sync: games may be open already.
        self._watcher = asyncio.create_task(self._watch_games())

        port = await self.server.start(int(self.store.get_setting("port", DEFAULT_PORT)))
        if port != int(self.store.get_setting("port", DEFAULT_PORT)):
            self.store.set_setting("port", port)

        if self.store.get_setting("discovery_enabled", True):
            self.discovery = DiscoveryService(
                device_id=self.store.device_id,
                device_name=self.store.device_name,
                platform=platform_name(),
                api_port=self.server.port,
                version=VERSION,
                on_change=self._peers_changed,
                kind=self.store.kind,
                on_seen=self.store.meet_peer,
                logger=LOG.info,
            )
            await self.discovery.start()

        await self._start_ui()
        LOG.info("ready - sync on port %d, interface at http://127.0.0.1:%d",
                 self.server.port, self.ui_port)

        # Games the shipped database misses get looked up in the background;
        # resolution itself never waits on the network.
        if self.store.get_setting("wiki_lookup_enabled", True):
            asyncio.create_task(self._wiki_sweep())

    # -- syncing on its own ------------------------------------------------

    def _online(self):
        return {peer.device_id for peer in self.discovery.peers()} if self.discovery else set()

    def _peers_changed(self) -> None:
        self.auto.peers_changed()

    def _match_changed(self, match: Match) -> None:
        if not match.outgoing and match.state == WAITING and match.here is None:
            self.notify(f"{match.peer['name']} wants to pair. Click the icon to answer.")

    def _saves_changed(self) -> None:
        self.provider.invalidate()
        self.revision += 1

    async def _auto_synced(self, _summary: Dict[str, Any]) -> None:
        self._saves_changed()

    async def _watch_games(self) -> None:
        """Track which games are open, and sync each one when it closes."""
        folders: Dict[str, str] = {}
        listed = 0.0
        opened: Dict[str, str] = {}  # This PC's id of each open game, and its key.
        while True:
            try:
                if not listed or time.monotonic() - listed > FOLDERS_INTERVAL:
                    games = await asyncio.to_thread(self.provider.list_games, False)
                    folders = {game.game_id: game.install_dir for game in games}
                    listed = time.monotonic()
                programs = await asyncio.to_thread(running.program_paths)
                now = running.running_games(folders, programs)
                for game_id in now - set(opened):
                    opened[game_id] = await asyncio.to_thread(self._game_opened, game_id)
                closed = [opened.pop(game_id) for game_id in set(opened) - now]
                keys = set(filter(None, opened.values()))
                if keys != self.store.running_games:
                    self.store.running_games = keys
                    self.revision += 1
                for game_key in filter(None, closed):
                    await self._game_closed(game_key)
            except Exception as exc:
                LOG.warning("could not check which games are open: %s", exc)
            await asyncio.sleep(WATCH_INTERVAL)

    def _game_opened(self, game_id: str) -> str:
        """The key of a game that was just opened, now the signed-in user's."""

        def find():
            return next((g for g in self.provider.list_games() if g.game_id == game_id), None)

        entry = find()
        if entry and self.provider.note_opened(entry):
            entry = find()
        return entry.game_key if entry else ""

    async def _game_closed(self, game_key: str) -> None:
        if not self.store.get_setting("auto_sync_on_game_close", True):
            return
        entry = await asyncio.to_thread(self.provider.get, game_key, True)
        online = self._online()
        peers = [peer for peer in self._live_peers() if peer["device_id"] in online]
        if entry and entry.enabled and entry.auto_sync and entry.is_resolved and peers:
            LOG.info("%s closed, syncing it", game_key)
            await self.engine.sync_everywhere(peers, game_key, automatic=True)
            self._saves_changed()

    async def _wiki_sweep(self) -> None:
        try:
            resolved = await asyncio.to_thread(self.provider.lookup_missing_online)
            if resolved:
                LOG.info("found %d game(s) via PCGamingWiki", len(resolved))
        except Exception as exc:
            LOG.warning("wiki sweep failed: %s", exc)

    async def stop(self) -> None:
        LOG.info("shutting down")
        await self.auto.stop()
        await self.matcher.stop()
        if self._watcher:
            self._watcher.cancel()
        if self.discovery:
            await self.discovery.stop()
        await self.server.stop()
        if self._ui_runner:
            await self._ui_runner.cleanup()
        self._stopping.set()

    async def run_forever(self) -> None:
        await self.start()
        await self._stopping.wait()

    def open_ui(self) -> None:
        webbrowser.open(f"http://127.0.0.1:{self.ui_port}/")

    # -- local control UI --------------------------------------------------

    async def _start_ui(self) -> None:
        app = web.Application(middlewares=[_only_our_page])
        app.router.add_get("/", self._ui_index)
        app.router.add_get("/api/status", self._ui_status)
        app.router.add_get("/api/games", self._ui_games)
        app.router.add_post("/api/pair", self._ui_pair)
        app.router.add_get("/api/match", self._ui_match)
        app.router.add_post("/api/match", self._ui_answer_match)
        app.router.add_post("/api/pairing-code", self._ui_pairing_code)
        app.router.add_post("/api/unpair", self._ui_unpair)
        app.router.add_post("/api/sync", self._ui_sync)
        app.router.add_post("/api/sync-all", self._ui_sync_all)
        app.router.add_post("/api/settings", self._ui_settings)
        app.router.add_get("/api/sync-status", self._ui_sync_status)
        app.router.add_get("/api/backups", self._ui_backups)
        app.router.add_post("/api/lookup-online", self._ui_lookup_online)
        app.router.add_post("/api/manual-path", self._ui_manual_path)
        app.router.add_post("/api/save-files", self._ui_save_files)
        app.router.add_post("/api/sync-rules", self._ui_sync_rules)
        app.router.add_post("/api/game-enabled", self._ui_game_enabled)
        app.router.add_post("/api/game-auto-sync", self._ui_game_auto_sync)
        app.router.add_post("/api/link-options", self._ui_link_options)
        app.router.add_post("/api/game-link", self._ui_game_link)
        app.router.add_post("/api/startup", self._ui_startup)
        app.router.add_post("/api/quit", self._ui_quit)

        self._ui_runner = web.AppRunner(app, access_log=None)
        await self._ui_runner.setup()
        # Bound to loopback deliberately: this API has no authentication.
        # No reuse_address: on Windows it lets two programs share one port.
        site = web.TCPSite(self._ui_runner, "127.0.0.1", UI_PORT)
        try:
            await site.start()
        except OSError:
            site = web.TCPSite(self._ui_runner, "127.0.0.1", 0)
            await site.start()
            self.ui_port = site._server.sockets[0].getsockname()[1]

    async def _ui_index(self, request: web.Request) -> web.Response:
        html = bundled("windows/savesync_win/webui/index.html")
        return web.Response(text=html.read_text(encoding="utf-8"), content_type="text/html")

    async def _ui_lookup_online(self, request: web.Request) -> web.Response:
        """Look a game up on PCGamingWiki; no body means every unresolved one."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        game_key = (body or {}).get("game_key", "")
        if game_key:
            found = await asyncio.to_thread(self.provider.lookup_online, game_key)
            return web.json_response({"resolved": [game_key] if found else []})
        resolved = await asyncio.to_thread(self.provider.lookup_missing_online)
        return web.json_response({"resolved": resolved})

    @staticmethod
    async def _json_body(request: web.Request) -> Dict[str, Any]:
        """The request's JSON, refusing requests another web site could forge.

        Browsers only let another site send JSON after a CORS preflight, which
        we never answer, so checking the type keeps web pages out.
        """
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(
                text='{"ok": false, "error": "expected JSON"}', content_type="application/json"
            )
        return await request.json()

    async def _ui_save_files(self, request: web.Request) -> web.Response:
        """One level of a save folder, for choosing what to sync.

        ``peer_rules`` are the other device's, so its choices can be shown too.
        """
        body = await self._json_body(request)
        try:
            peer_rules = sync_rules.normalise(body.get("peer_rules") or [])
            listing = await asyncio.to_thread(
                self.provider.browse_save, str(body["game_key"]), str(body.get("folder") or "")
            )
            for item in listing["items"]:
                item["peer_rule"] = sync_rules.matching_rule(
                    item["path"], peer_rules, item["is_folder"]
                )
            return web.json_response({"ok": True, **listing})
        except (ValueError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def _ui_sync_rules(self, request: web.Request) -> web.Response:
        """Replace this PC's rules for which files of a game are left out."""
        body = await self._json_body(request)
        try:
            saved = self.provider.set_rules(str(body["game_key"]), body.get("rules"))
            return web.json_response({"ok": True, "rules": list(saved)})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def _ui_game_enabled(self, request: web.Request) -> web.Response:
        """Turn sync on or off for one game, whichever device starts it."""
        body = await self._json_body(request)
        enabled = bool(body["enabled"])
        self.store.set_game_enabled(str(body["game_key"]), enabled)
        self.provider.invalidate()
        return web.json_response({"ok": True, "enabled": enabled})

    async def _ui_game_auto_sync(self, request: web.Request) -> web.Response:
        """Leave one game out of automatic syncs, or back in."""
        body = await self._json_body(request)
        auto_sync = bool(body["auto_sync"])
        self.store.set_game_auto_sync(str(body["game_key"]), auto_sync)
        self.provider.invalidate()
        return web.json_response({"ok": True, "auto_sync": auto_sync})

    async def _ui_link_options(self, request: web.Request) -> web.Response:
        """Games on other devices this one can be matched with by hand."""
        body = await self._json_body(request)
        options = await self.client.link_options(self._live_peers(), str(body["game_key"]))
        return web.json_response({"ok": True, "options": options})

    async def _ui_game_link(self, request: web.Request) -> web.Response:
        body = await self._json_body(request)
        try:
            await asyncio.to_thread(
                self.provider.set_link, str(body["game_key"]), str(body.get("target") or "")
            )
            return web.json_response({"ok": True})
        except ValueError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    async def _ui_manual_path(self, request: web.Request) -> web.Response:
        """Point a game at a folder; an empty path goes back to the detected one."""
        body = await self._json_body(request)
        try:
            path = await asyncio.to_thread(
                self.provider.set_manual_path, str(body["game_key"]), str(body.get("path") or "")
            )
            return web.json_response({"ok": True, "path": path})
        except (ValueError, OSError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)

    def _live_peer(self, device_id: str) -> Dict[str, Any]:
        peer = self.store.get_peer(device_id)
        if peer is None:
            raise ProtocolError("that device is not paired")
        if self.discovery:
            seen = self.discovery.get(device_id)
            if seen:
                peer["address"], peer["port"] = seen.address, seen.port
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

    async def _ui_status(self, request: web.Request) -> web.Response:
        discovered = []
        if self.discovery:
            paired = set(self.store.peers)
            for peer in self.discovery.peers():
                payload = peer.to_dict()
                payload["is_paired"] = peer.device_id in paired
                discovered.append(payload)
        session = self.pairing.session
        return web.json_response(
            {
                "version": VERSION,
                "revision": self.revision,
                # Not a stored setting: the system can change it too.
                "startup": {
                    "available": bool(startup.command()),
                    "enabled": startup.is_enabled(),
                    "unavailable": startup.UNAVAILABLE,
                },
                "device_id": self.store.device_id,
                "device_name": self.store.device_name,
                "platform": platform_name(),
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
        )

    async def _ui_games(self, request: web.Request) -> web.Response:
        refresh = request.query.get("refresh") == "1"
        games = await asyncio.to_thread(self.provider.list_games, refresh)
        return web.json_response({"games": [g.to_dict() for g in games]})

    async def _ui_pairing_code(self, request: web.Request) -> web.Response:
        session = self.pairing.start()
        return web.json_response({"pairing": session.to_dict(), "port": self.server.port})

    async def _ui_pair(self, request: web.Request) -> web.Response:
        """Ask another device to pair. Both then show a number to accept."""
        body = await request.json()
        try:
            match = await self.matcher.start(str(body["address"]), int(body["port"]))
        except (PeerUnavailable, ProtocolError) as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        return web.json_response({"ok": True, "match": match.to_dict()})

    async def _ui_match(self, _request: web.Request) -> web.Response:
        return web.json_response({"match": self.matcher.to_dict()})

    async def _ui_answer_match(self, request: web.Request) -> web.Response:
        try:
            self.matcher.answer(bool((await request.json())["accept"]))
        except ProtocolError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        return web.json_response({"ok": True})

    async def _ui_unpair(self, request: web.Request) -> web.Response:
        body = await request.json()
        peer = self.store.get_peer(str(body["device_id"]))
        if peer is None:
            return web.json_response({"ok": False, "error": "not paired"}, status=404)
        if self.discovery:
            seen = self.discovery.get(peer["device_id"])
            if seen:
                peer["address"], peer["port"] = seen.address, seen.port
        await self.client.unpair(peer)
        return web.json_response({"ok": True})

    async def _ui_sync_status(self, request: web.Request) -> web.Response:
        return web.json_response(await self.engine.status_all(self._live_peers()))

    async def _ui_sync(self, request: web.Request) -> web.Response:
        """Sync a game with every device; ``device_id`` is whose version was chosen."""
        body = await request.json()
        peers = self._live_peers()
        if not peers:
            return web.json_response({"ok": False, "error": "Pair a device first."}, status=400)
        results = await self.engine.sync_everywhere(
            peers,
            str(body["game_key"]),
            str(body.get("resolution") or "") or None,
            str(body.get("device_id") or ""),
        )
        return web.json_response({"ok": True, "results": results})

    async def _ui_sync_all(self, request: web.Request) -> web.Response:
        summary = await self.engine.sync_all(self._live_peers())
        return web.json_response({"ok": True, "summary": summary})

    async def _ui_settings(self, request: web.Request) -> web.Response:
        body = await request.json()
        if "device_name" in body:
            self.store.device_name = str(body.pop("device_name"))
            if self.discovery:
                self.discovery.device_name = self.store.device_name
                self.discovery.send()
        if body:
            self.store.update_settings(body)
            if "steam_games_enabled" in body:
                self.provider.invalidate()
        return web.json_response({"ok": True, "settings": self.store.settings})

    async def _ui_startup(self, request: web.Request) -> web.Response:
        """Start when the user signs in, or stop doing so."""
        body = await self._json_body(request)
        if not startup.command():
            return web.json_response(
                {"ok": False, "error": startup.UNAVAILABLE}, status=400
            )
        try:
            startup.set_enabled(bool(body["enabled"]))
        except OSError as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        return web.json_response({"ok": True, "enabled": startup.is_enabled()})

    async def _ui_backups(self, request: web.Request) -> web.Response:
        entry = await asyncio.to_thread(self.provider.get, request.query.get("game_key", ""))
        backups = list_backups(self.runtime / "backups", entry.game_key) if entry else []
        return web.json_response({"backups": backups})

    async def _ui_quit(self, request: web.Request) -> web.Response:
        asyncio.create_task(self.stop())
        return web.json_response({"ok": True})
