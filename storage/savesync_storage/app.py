"""The storage: takes any save, keeps it, and brings the other devices up to date."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from aiohttp import web

from savesync.archive import list_backups, restore_backup
from savesync.autosync import AutoSync
from savesync.client import SyncClient
from savesync.discovery import DiscoveryService
from savesync.pairing import PairingManager
from savesync.paths import platform_name
from savesync.protocol import PeerUnavailable, ProtocolError
from savesync.server import SyncServer
from savesync.state import DEFAULT_PORT, KIND_STORAGE, SaveBusy, Store
from savesync.syncengine import SyncEngine
from savesync.util import slugify
from savesync.version import VERSION

from .provider import StorageProvider

LOG = logging.getLogger("storage")

#: Not the other apps' port, so it can share a computer with one of them.
STORAGE_PORT = 42140
BACKUPS_KEPT = 30
#: Lets the device that sent a save finish with the others by itself.
PASS_ON_DELAY = 10.0
PASS_ON_TRIES = 3
CONTROL_FILE = "control.json"


class StorageApp:
    def __init__(self, data: Path, name: str = "", port: int = 0):
        self.data = Path(data)
        self.data.mkdir(parents=True, exist_ok=True)
        state = self.data / "state.json"
        first_run = not state.exists()
        self.store = Store(state, platform_name=platform_name(), kind=KIND_STORAGE)
        if first_run:
            self.store.device_name = f"{self.store.device_name} storage"
            self.store.update_settings({"backup_keep": BACKUPS_KEPT, "port": STORAGE_PORT})
        if name:
            self.store.device_name = name
        if port:
            self.store.set_setting("port", port)

        self.provider = StorageProvider(self.store, self.data / "saves")
        self.pairing = PairingManager()
        self.server = SyncServer(
            self.store, self.provider, self.pairing, self.data, logger=LOG.info,
            on_peer_paired=lambda _peer: self.auto.peers_changed(),
            on_remote_change=lambda game_key, _peer: self.pass_on(game_key),
        )
        self.client = SyncClient(self.store, self.provider, self.data, logger=LOG.info)
        self.engine = SyncEngine(self.store, self.provider, self.client, logger=LOG.info)
        self.discovery: Optional[DiscoveryService] = None
        self.auto = AutoSync(
            self.store, self.engine, online=self._online, peers=self._peers,
            report=self._report, logger=LOG.info,
        )
        self._due: Dict[str, float] = {}
        self._passing: Dict[str, asyncio.Task] = {}
        self._control: Optional[web.AppRunner] = None

    # -- lifecycle ---------------------------------------------------------

    async def start(self, discover: bool = True) -> None:
        wanted = int(self.store.get_setting("port", STORAGE_PORT))
        port = await self.server.start(wanted)
        if discover:
            self.discovery = DiscoveryService(
                device_id=self.store.device_id,
                device_name=self.store.device_name,
                platform=self.store.platform,
                api_port=port,
                version=VERSION,
                on_change=self.auto.peers_changed,
                kind=self.store.kind,
                on_seen=self.store.meet_peer,
                logger=LOG.info,
            )
            await self.discovery.start()
        await self._start_control()
        LOG.info("storage %s ready on port %d, saves in %s", VERSION, port, self.provider.saves)

    async def stop(self) -> None:
        await self.auto.stop()
        tasks = list(self._passing.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.discovery:
            await self.discovery.stop()
        await self.server.stop()
        if self._control:
            await self._control.cleanup()
            (self.data / CONTROL_FILE).unlink(missing_ok=True)

    # -- devices -----------------------------------------------------------

    def _online(self):
        return {peer.device_id for peer in self.discovery.peers()} if self.discovery else set()

    def _peers(self) -> List[Dict[str, Any]]:
        """Every paired device, at the address it was last seen on."""
        peers = []
        for device_id, peer in self.store.peers.items():
            peer = dict(peer)
            seen = self.discovery.get(device_id) if self.discovery else None
            if seen:
                peer["address"], peer["port"] = seen.address, seen.port
            peers.append(peer)
        return peers

    async def _report(self, summary: Dict[str, Any]) -> None:
        for conflict in summary["conflicts"]:
            LOG.warning(
                "%s differs on %s: choose a version on that device",
                conflict["app_name"], conflict["peer_name"],
            )

    # -- passing saves on --------------------------------------------------

    def pass_on(self, game_key: str) -> None:
        """Send a save that just changed here to every other device around."""
        self._due[game_key] = time.monotonic() + PASS_ON_DELAY
        task = self._passing.get(game_key)
        if task is None or task.done():
            self._passing[game_key] = asyncio.create_task(self._pass_on(game_key))

    async def _pass_on(self, game_key: str) -> None:
        tries = 0
        while game_key in self._due:
            wait = self._due[game_key] - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            del self._due[game_key]
            online = self._online()
            peers = [peer for peer in self._peers() if peer["device_id"] in online]
            if not peers:
                return
            tries += 1
            try:
                outcomes = await self.engine.sync_everywhere(peers, game_key, automatic=True)
                failed = any(outcome["state"] == "error" for outcome in outcomes)
            except Exception as exc:
                LOG.warning("could not pass %s on: %s", game_key, exc)
                failed = True
            # Most often the save was busy syncing between two other devices.
            if failed and tries < PASS_ON_TRIES:
                self._due.setdefault(game_key, time.monotonic() + PASS_ON_DELAY)

    # -- control, for the commands ------------------------------------------

    async def _start_control(self) -> None:
        """Serve this computer's own commands. The key keeps web pages and other users out."""
        key = secrets.token_hex(16)

        @web.middleware
        async def guard(request: web.Request, handler):
            if not secrets.compare_digest(request.headers.get("X-Control-Key", ""), key):
                return web.json_response({"error": "unauthorized"}, status=401)
            try:
                return await handler(request)
            except (LookupError, SaveBusy) as exc:
                return web.json_response({"error": str(exc.args[0])}, status=400)

        app = web.Application(middlewares=[guard])
        app.router.add_get("/status", self._status)
        app.router.add_get("/games", self._games)
        app.router.add_post("/versions", self._versions)
        app.router.add_post("/pair", self._pair)
        app.router.add_post("/restore", self._restore)
        app.router.add_post("/forget", self._forget)
        self._control = web.AppRunner(app, access_log=None)
        await self._control.setup()
        site = web.TCPSite(self._control, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        path = self.data / CONTROL_FILE
        path.unlink(missing_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            json.dump({"port": port, "key": key}, handle)

    def _device_list(self) -> List[Dict[str, Any]]:
        online = self._online()
        return [
            {"name": peer["name"], "online": device_id in online, "last_seen": peer["last_seen"]}
            for device_id, peer in self.store.peers.items()
        ]

    async def _status(self, _request: web.Request) -> web.Response:
        return web.json_response(
            {
                "name": self.store.device_name,
                "version": VERSION,
                "port": self.server.port,
                "saves": str(self.provider.saves),
                "devices": self._device_list(),
            }
        )

    def _describe(self) -> List[Dict[str, Any]]:
        games = []
        for entry in self.provider.list_games():
            manifest = self.provider.manifest(entry.game_key)
            games.append(
                {
                    "key": entry.game_key,
                    "name": entry.app_name,
                    "user": entry.user_name or entry.user_id,
                    "files": manifest.file_count,
                    "size": manifest.total_size,
                    "changed": manifest.newest_mtime,
                    "versions": len(list_backups(self.data / "backups", entry.game_key)),
                }
            )
        return games

    async def _games(self, _request: web.Request) -> web.Response:
        return web.json_response({"games": await asyncio.to_thread(self._describe)})

    async def _showing_a_code(self) -> List[tuple]:
        """Where the devices around are that are waiting for a storage."""

        async def ask(address: str, port: int):
            try:
                _, info = await self.client.meet(address, port)
            except (PeerUnavailable, ProtocolError):
                return None
            return (address, port, str(info.get("device_name"))) if info.get("pairing_open") else None

        seen = self.discovery.peers() if self.discovery else []
        found = await asyncio.gather(*(ask(device.address, device.port) for device in seen))
        return [device for device in found if device]

    async def _pair(self, request: web.Request) -> web.Response:
        """Add the device that is showing this code."""
        body = await request.json()
        address = str(body.get("address") or "")
        if address:
            host, _, port = address.partition(":")
            if port and not port.isdigit():
                raise LookupError(f"{address!r} is not an address")
            target = (host, int(port or DEFAULT_PORT))
        else:
            waiting = await self._showing_a_code()
            if not waiting:
                raise LookupError(
                    "no device around is showing a code. Choose this storage on the device first, "
                    "or say where it is with --address"
                )
            if len(waiting) > 1:
                where = ", ".join(f"{name} ({host}:{port})" for host, port, name in waiting)
                raise LookupError(f"several devices are showing a code, pick one with --address: {where}")
            target = waiting[0][:2]
        try:
            peer = await self.client.pair(*target, str(body["code"]))
        except (PeerUnavailable, ProtocolError) as exc:
            raise LookupError(str(exc)) from exc
        self.auto.peers_changed()
        return web.json_response({"name": peer["name"]})

    def _find(self, wanted: str):
        """A game by its key or its name. The name has to be enough to tell."""
        games = self.provider.list_games()
        matches = [game for game in games if game.game_key == wanted] or [
            game for game in games if slugify(game.app_name) == slugify(wanted)
        ]
        if len(matches) > 1:
            keys = ", ".join(game.game_key for game in matches)
            raise LookupError(f"several games match, use one of these instead: {keys}")
        if matches:
            return matches[0]
        # A game whose files were all deleted still has its older versions.
        entry = self.provider.get(wanted)
        if entry and list_backups(self.data / "backups", wanted):
            return entry
        raise LookupError(f"there is no game called {wanted!r} here")

    async def _versions(self, request: web.Request) -> web.Response:
        entry = await asyncio.to_thread(self._find, str((await request.json())["game"]))
        versions = list_backups(self.data / "backups", entry.game_key)
        return web.json_response(
            {"name": entry.app_name, "key": entry.game_key,
             "versions": [{**v, "name": v["name"][: -len(".tar.gz")]} for v in versions]}
        )

    async def _restore(self, request: web.Request) -> web.Response:
        """Bring an older version back, here and then on every device."""
        body = await request.json()
        entry = await asyncio.to_thread(self._find, str(body["game"]))
        key = entry.game_key
        backups = {
            v["name"][: -len(".tar.gz")]: v["path"]
            for v in list_backups(self.data / "backups", key)
        }
        archive = backups.get(str(body["version"]))
        if archive is None:
            raise LookupError("there is no such version of that game")
        with self.store.transferring(key, writing=True):
            replaced = await asyncio.to_thread(self.provider.manifest, key)
            await asyncio.to_thread(
                restore_backup, Path(archive), Path(entry.save_path), self.data / "backups",
                key, int(self.store.get_setting("backup_keep", BACKUPS_KEPT)),
            )
            self.store.saw_version(key, replaced)
            self.store.note_held(key, "" if replaced.is_empty else replaced.digest)
        # It may be from before some files were left out.
        await asyncio.to_thread(self.provider.drop_left_out, key)
        self.pass_on(key)
        return web.json_response({"name": entry.app_name})

    async def _forget(self, request: web.Request) -> web.Response:
        name = str((await request.json())["device"])
        matches = [p for p in self._peers() if name in (p["name"], p["device_id"])]
        if len(matches) != 1:
            raise LookupError(f"there is no single paired device called {name!r}")
        try:
            await self.client.unpair(matches[0])
        except PeerUnavailable:
            pass
        return web.json_response({"name": matches[0]["name"]})
