"""The HTTP API each device exposes to its paired peer.

Both the Decky plugin and the Windows companion run this identical server, so
either side can pull from or push to the other.

Authentication: every endpoint except ``/info`` and ``/pair`` requires the
bearer token established during pairing. Tokens are compared in constant time
and are per-peer, so revoking one device does not affect the others.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import secrets
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

from aiohttp import web

from . import protocol, rules as sync_rules
from .archive import apply_archive, backup_directory, pack_directory
from .manifest import Manifest, build_manifest
from .pairing import PairingManager, generate_token
from .state import DEFAULT_PORT
from .state import SaveBusy
from .version import PROTOCOL_VERSION, VERSION

MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB ceiling on a single save

# Typed request keys landed in newer aiohttp; the version bundled with Decky
# predates them, so fall back to a plain string key there.
try:
    PEER_KEY = web.RequestKey("savesync_peer", dict)  # type: ignore[attr-defined]
except AttributeError:  # pragma: no cover - older aiohttp
    PEER_KEY = "savesync_peer"  # type: ignore[assignment]


def _exclusive(writing: bool):
    """Run an archive handler while nothing else is changing that save."""

    def wrap(handler):
        @functools.wraps(handler)
        async def guarded(self, request: web.Request) -> web.StreamResponse:
            if request.match_info["game_key"] in self.store.running_games:
                # Opened after the peer asked, or the peer is too old to ask.
                return web.json_response(
                    {"error": f"the game is open on {self.store.device_name}"}, status=409
                )
            try:
                with self.store.transferring(request.match_info["game_key"], writing):
                    return await handler(self, request)
            except SaveBusy as exc:
                return web.json_response({"error": str(exc)}, status=409)

        return guarded

    return wrap


class SyncServer:
    """Serves this device's saves to a paired peer."""

    def __init__(
        self,
        store,
        provider,
        pairing_manager: PairingManager,
        work_dir: Path,
        logger: Optional[Callable[[str], None]] = None,
        on_peer_paired: Optional[Callable[[dict], None]] = None,
        on_remote_change: Optional[Callable[[str, str], None]] = None,
    ):
        self.store = store
        self.provider = provider
        self.pairing = pairing_manager
        self.work_dir = Path(work_dir)
        self._logger = logger
        self._on_peer_paired = on_peer_paired
        self._on_remote_change = on_remote_change
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self.port: int = 0

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(f"[server] {message}")

    # -- lifecycle ---------------------------------------------------------

    def build_app(self) -> web.Application:
        app = web.Application(
            middlewares=[self._auth_middleware],
            client_max_size=MAX_UPLOAD_BYTES,
        )
        app.router.add_get(protocol.EP_INFO, self.handle_info)
        app.router.add_post(protocol.EP_PAIR, self.handle_pair)
        app.router.add_post(protocol.EP_UNPAIR, self.handle_unpair)
        app.router.add_get(protocol.EP_GAMES, self.handle_games)
        app.router.add_get(protocol.EP_RUNNING, self.handle_running)
        app.router.add_get("/api/v1/games/{game_key}/manifest", self.handle_manifest)
        app.router.add_get("/api/v1/games/{game_key}/archive", self.handle_archive_get)
        app.router.add_post("/api/v1/games/{game_key}/archive", self.handle_archive_post)
        return app

    async def start(self, port: int, host: str = "0.0.0.0") -> int:
        await self.stop()
        app = self.build_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()

        # Fall back to an ephemeral port if the configured one is taken, so a
        # stale process never leaves the plugin permanently unreachable.
        try:
            self._site = web.TCPSite(self._runner, host, port, reuse_address=True)
            await self._site.start()
        except OSError as exc:
            self._log(f"port {port} unavailable ({exc}); falling back to an ephemeral port")
            self._site = web.TCPSite(self._runner, host, 0, reuse_address=True)
            await self._site.start()

        # Always read the port back from the socket rather than trusting the
        # requested value: port 0 means "pick one for me", and the number we
        # advertise over discovery has to be the one we actually bound.
        self.port = self._bound_port() or port
        self._log(f"listening on {host}:{self.port}")
        return self.port

    def _bound_port(self) -> int:
        server = getattr(self._site, "_server", None)
        sockets = getattr(server, "sockets", None) or ()
        for sock in sockets:
            with contextlib.suppress(OSError):
                return int(sock.getsockname()[1])
        return 0

    async def stop(self) -> None:
        if self._runner is not None:
            with contextlib.suppress(Exception):
                await self._runner.cleanup()
        self._runner = None
        self._site = None

    # -- auth --------------------------------------------------------------

    @web.middleware
    async def _auth_middleware(self, request: web.Request, handler):
        if request.path in (protocol.EP_INFO, protocol.EP_PAIR):
            return await handler(request)

        header = request.headers.get(protocol.HEADER_TOKEN, "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        peer = self.store.find_peer_by_token(token)
        if peer is None:
            self._log(f"rejected unauthenticated {request.method} {request.path}")
            return web.json_response({"error": "unauthorized"}, status=401)

        request[PEER_KEY] = peer
        self.store.touch_peer(peer["device_id"], address=request.remote or "")
        return await handler(request)

    # -- handlers ----------------------------------------------------------

    async def handle_info(self, request: web.Request) -> web.Response:
        games = await asyncio.to_thread(self.provider.list_games)
        payload = protocol.info_payload(self.store, game_count=len(games))
        payload["pairing_open"] = self.pairing.session is not None
        return web.json_response(payload)

    async def handle_pair(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)

        device_id = str(body.get("device_id") or "").strip()
        device_name = str(body.get("device_name") or "Unknown device").strip()
        platform_name = str(body.get("platform") or "").strip()
        code = str(body.get("code") or "").strip()

        if not device_id:
            return web.json_response({"error": "device_id is required"}, status=400)

        if not self.pairing.verify(code):
            self._log(f"pairing rejected for {device_name!r} from {request.remote}")
            # Deliberately vague, and slowed down, to blunt code guessing.
            await asyncio.sleep(1.0)
            return web.json_response({"error": "invalid or expired pairing code"}, status=403)

        token = generate_token()
        peer = self.store.add_peer(
            device_id=device_id,
            name=device_name,
            token=token,
            platform_name=platform_name,
            address=request.remote or "",
            port=int(body.get("port") or DEFAULT_PORT),
            kind=str(body.get("kind") or "").strip(),
        )
        self._log(f"paired with {device_name!r} ({device_id[:8]})")
        if self._on_peer_paired:
            with contextlib.suppress(Exception):
                self._on_peer_paired(peer)

        return web.json_response(
            {
                "token": token,
                "device_id": self.store.device_id,
                "device_name": self.store.device_name,
                "platform": self.store.platform,
                "kind": self.store.kind,
                "version": VERSION,
                "protocol": PROTOCOL_VERSION,
            }
        )

    async def handle_unpair(self, request: web.Request) -> web.Response:
        peer = request[PEER_KEY]
        self.store.remove_peer(peer["device_id"])
        self._log(f"unpaired by {peer.get('name')}")
        return web.json_response({"ok": True})

    async def handle_games(self, request: web.Request) -> web.Response:
        refresh = request.query.get("refresh") == "1"
        games = await asyncio.to_thread(self.provider.list_games, refresh)
        return web.json_response(
            {
                "device_id": self.store.device_id,
                "device_name": self.store.device_name,
                "platform": self.store.platform,
                "games": [
                    game.to_dict() for game in games if game.enabled and game.is_resolved
                ],
            }
        )

    async def handle_running(self, request: web.Request) -> web.Response:
        """The games open here, which nobody should sync until they close."""
        return web.json_response({"running": sorted(self.store.running_games)})

    async def handle_manifest(self, request: web.Request) -> web.Response:
        game_key = request.match_info["game_key"]
        entry = await asyncio.to_thread(self.provider.get, game_key)
        if entry is None or not entry.save_path:
            return web.json_response(
                {"error": "game not found on this device", "game_key": game_key}, status=404
            )
        if not entry.enabled:
            return self._turned_off(game_key)
        manifest = await asyncio.to_thread(self.provider.manifest, game_key)
        payload = manifest.to_dict()
        payload["game_key"] = game_key
        payload["app_name"] = entry.app_name
        payload["save_path"] = entry.save_path
        payload["save_source"] = entry.save_source
        payload["prefix"] = entry.prefix
        payload["prefix_source"] = entry.prefix_source
        payload["platform"] = self.store.platform
        # Also tells the peer that this version understands rules at all.
        payload["excludes"] = list(self.provider.rules_for(game_key))
        payload["held"] = self.store.held_versions(game_key)
        # Whether to leave this game out of automatic syncs, and of any for now.
        payload["auto_sync"] = entry.auto_sync
        payload["running"] = game_key in self.store.running_games
        payload["forgotten"] = self.store.history_forgotten(
            game_key, request[PEER_KEY]["device_id"]
        )
        payload["agreed"] = self.store.last_sync_digest(game_key, request[PEER_KEY]["device_id"])
        return web.json_response(payload)

    @staticmethod
    def _turned_off(game_key: str) -> web.Response:
        # A 404 so that older peers, which ignore the flag, skip the game too.
        return web.json_response(
            {
                "error": "sync is turned off for this game on that device",
                "game_key": game_key,
                "disabled": True,
            },
            status=404,
        )

    def _rules_for(self, request: web.Request, game_key: str) -> sync_rules.Rules:
        """Our rules plus the ones the peer sent along."""
        try:
            sent = sync_rules.from_header(request.headers.get(protocol.HEADER_RULES, ""))
        except ValueError as exc:
            raise web.HTTPBadRequest(
                text=json.dumps({"error": f"invalid sync rules: {exc}"}),
                content_type="application/json",
            ) from exc
        return sync_rules.combine(self.provider.rules_for(game_key), sent)

    def _learn_names(self, request: web.Request, game_key: str) -> None:
        with contextlib.suppress(ValueError, AttributeError):
            names = json.loads(request.headers.get(protocol.HEADER_NAMES, ""))
            self.provider.learn_names(
                game_key, str(names.get("game") or "")[:200], str(names.get("user") or "")[:200]
            )

    @_exclusive(writing=False)
    async def handle_archive_get(self, request: web.Request) -> web.StreamResponse:
        """Send this device's save folder to the peer."""
        game_key = request.match_info["game_key"]
        entry = await asyncio.to_thread(self.provider.get, game_key)
        if entry is None or not entry.save_path:
            return web.json_response({"error": "game not found"}, status=404)
        if not entry.enabled:
            return self._turned_off(game_key)

        rules = self._rules_for(request, game_key)
        staging = self.work_dir / "outgoing"
        staging.mkdir(parents=True, exist_ok=True)
        bundle = staging / f"{game_key}-{secrets.token_hex(8)}.tar.gz"

        try:
            await asyncio.to_thread(
                pack_directory,
                Path(entry.save_path),
                bundle,
                rules=rules,
            )
            manifest = await asyncio.to_thread(self.provider.manifest, game_key, False, rules)
            self.store.note_held(game_key, manifest.digest)
            size = bundle.stat().st_size
            self._log(f"sending {game_key} ({size} bytes)")

            # Streamed by hand rather than with FileResponse: the archive is a
            # temp file we delete as soon as it is sent, and FileResponse would
            # try to open it again after the handler returns.
            response = web.StreamResponse(
                headers={
                    "Content-Type": "application/gzip",
                    "Content-Length": str(size),
                    "X-SaveSync-Game": game_key,
                }
            )
            await response.prepare(request)
            with open(bundle, "rb") as handle:
                while True:
                    chunk = await asyncio.to_thread(handle.read, 1 << 16)
                    if not chunk:
                        break
                    await response.write(chunk)
            await response.write_eof()
            return response
        finally:
            with contextlib.suppress(OSError):
                bundle.unlink()

    @_exclusive(writing=True)
    async def handle_archive_post(self, request: web.Request) -> web.Response:
        """Receive the peer's save folder and apply it here."""
        game_key = request.match_info["game_key"]
        peer = request[PEER_KEY]
        entry = await asyncio.to_thread(self.provider.get, game_key)
        if entry is None or not entry.save_path:
            return web.json_response({"error": "game not found"}, status=404)
        if not entry.enabled:
            return self._turned_off(game_key)

        rules = self._rules_for(request, game_key)
        incoming = self.work_dir / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            dir=str(incoming), prefix=f"{game_key}-", suffix=".tar.gz", delete=False
        )
        bundle = Path(handle.name)
        received = 0
        try:
            with handle:
                async for chunk in request.content.iter_chunked(1 << 16):
                    received += len(chunk)
                    handle.write(chunk)

            replaced = await asyncio.to_thread(self.provider.manifest, game_key, False, rules)
            backup_root = self.work_dir / "backups"
            backup_path = await asyncio.to_thread(
                backup_directory,
                Path(entry.save_path),
                backup_root,
                game_key,
                int(self.store.get_setting("backup_keep", 10)),
                rules,
            )

            result = await asyncio.to_thread(
                apply_archive,
                bundle,
                Path(entry.save_path),
                bool(self.store.get_setting("delete_extraneous", True)),
                rules=rules,
            )

            # Digest is read from disk, so no provider sweep is needed here;
            # this runs inside the sync-all loop.
            manifest = await asyncio.to_thread(self.provider.manifest, game_key, False, rules)
            if not replaced.is_empty:
                self.store.note_held(game_key, replaced.digest)
            self.store.record_sync(
                game_key,
                peer["device_id"],
                manifest.digest,
                protocol.DIRECTION_DOWNLOAD,
                files=manifest.file_count,
                size=manifest.total_size,
            )
            self._log(
                f"applied {game_key} from {peer.get('name')}: "
                f"{result.written} written, {result.deleted} removed"
            )
            self._learn_names(request, game_key)
            if self._on_remote_change:
                with contextlib.suppress(Exception):
                    self._on_remote_change(game_key, peer.get("name", ""))

            return web.json_response(
                {
                    "ok": True,
                    "written": result.written,
                    "deleted": result.deleted,
                    "received_bytes": received,
                    "backup": backup_path,
                    "digest": manifest.digest,
                }
            )
        except Exception as exc:
            self._log(f"failed to apply {game_key}: {exc}")
            return web.json_response({"error": str(exc)}, status=400)
        finally:
            with contextlib.suppress(OSError):
                bundle.unlink()
