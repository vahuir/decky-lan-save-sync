"""The HTTP API each device exposes to its paired peer.

Both the Decky plugin and the Windows companion run this identical server, so
either side can pull from or push to the other.

Everything goes over TLS, with a certificate the peers got when they paired.

Authentication: every endpoint but those used to pair requires the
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
from typing import Callable, Dict, Optional, Tuple

from aiohttp import web

from . import exclusions, protocol, rules as sync_rules
from .archive import apply_archive, backup_directory, pack_directory
from .manifest import Manifest, build_manifest
from .matching import Matcher
from .pairing import PairingManager, is_device_id, party_id
from .state import DEFAULT_PORT
from .state import SaveBusy
from .tls import is_fingerprint

MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB ceiling on a single save

MAX_PAIRING_BYTES = 16 * 1024

# Typed request keys landed in newer aiohttp; the version bundled with Decky
# predates them, so fall back to a plain string key there.
try:
    PEER_KEY = web.RequestKey("savesync_peer", dict)  # type: ignore[attr-defined]
except AttributeError:  # pragma: no cover - older aiohttp
    PEER_KEY = "savesync_peer"  # type: ignore[assignment]


async def _small_json(request: web.Request) -> dict:
    """A JSON object from someone who has not proven anything yet."""
    data = b""
    async for chunk in request.content.iter_chunked(4096):
        data += chunk
        if len(data) > MAX_PAIRING_BYTES:
            raise ValueError("too long")
    return dict(json.loads(data))


def _is_device(device_id: object, fingerprint: object) -> bool:
    return is_device_id(device_id) and is_fingerprint(fingerprint)


def _unhex(value: object) -> bytes:
    try:
        return bytes.fromhex(value) if isinstance(value, str) else b""
    except ValueError:
        return b""


def _exclusive(writing: bool):
    """Run an archive handler while nothing else is changing that save."""

    def wrap(handler):
        @functools.wraps(handler)
        async def guarded(self, request: web.Request) -> web.StreamResponse:
            if request.match_info["game_key"] in self.store.running_games:
                # Opened after the peer asked.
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
        matcher: Optional[Matcher] = None,
    ):
        self.store = store
        self.provider = provider
        self.pairing = pairing_manager
        #: None on the storage, which has no screen to compare numbers on.
        self.matcher = matcher
        self.work_dir = Path(work_dir)
        self._logger = logger
        self._on_peer_paired = on_peer_paired
        self._on_remote_change = on_remote_change
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self.port: int = 0
        #: Who is behind each pairing exchange that is half done.
        self._pairing_devices: Dict[str, Tuple[str, str]] = {}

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
        app.router.add_post(protocol.EP_PAIR_CONFIRM, self.handle_pair_confirm)
        app.router.add_post(protocol.EP_MATCH, self.handle_match)
        app.router.add_post(protocol.EP_MATCH_REVEAL, self.handle_match)
        app.router.add_post(protocol.EP_MATCH_ANSWER, self.handle_match)
        app.router.add_post(protocol.EP_UNPAIR, self.handle_unpair)
        app.router.add_get(protocol.EP_GAMES, self.handle_games)
        app.router.add_get(protocol.EP_RUNNING, self.handle_running)
        app.router.add_post(protocol.EP_RULES, self.handle_rules)
        app.router.add_get("/api/v1/games/{game_key}/manifest", self.handle_manifest)
        app.router.add_get("/api/v1/games/{game_key}/archive", self.handle_archive_get)
        app.router.add_post("/api/v1/games/{game_key}/archive", self.handle_archive_post)
        return app

    async def start(self, port: int, host: str = "0.0.0.0") -> int:
        await self.stop()
        app = self.build_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        # There is no unencrypted way in, so nobody can be talked into using it.
        secure = self.store.identity.server_context

        # Fall back to an ephemeral port if the configured one is taken, so a
        # stale process never leaves the plugin permanently unreachable.
        try:
            # No reuse_address: on Windows it lets two programs share one port.
            self._site = web.TCPSite(self._runner, host, port, ssl_context=secure)
            await self._site.start()
        except OSError as exc:
            self._log(f"port {port} unavailable ({exc}); falling back to an ephemeral port")
            self._site = web.TCPSite(self._runner, host, 0, ssl_context=secure)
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
        if request.path in protocol.OPEN_ENDPOINTS:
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
        """First step: trade shares. Nothing here tells a right code from a wrong one."""
        try:
            body = await _small_json(request)
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)

        device_id, fingerprint = body.get("device_id"), body.get("fingerprint")
        if not _is_device(device_id, fingerprint):
            return web.json_response({"error": "device_id is required"}, status=400)

        begun = self.pairing.begin(
            party_id(fingerprint, device_id),
            party_id(self.store.identity.fingerprint, self.store.device_id),
            _unhex(body.get("share")),
        )
        if begun is None:
            return await self._refuse_pairing(request)
        exchange, share = begun
        self._pairing_devices = {
            **{k: v for k, v in self._pairing_devices.items() if self.pairing.is_pending(k)},
            exchange: (device_id, fingerprint),
        }
        return web.json_response({"exchange": exchange, "share": share.hex()})

    async def _refuse_pairing(self, request: web.Request) -> web.Response:
        self._log(f"pairing rejected for {request.remote}")
        # Deliberately vague, and slowed down, to blunt code guessing.
        await asyncio.sleep(1.0)
        return web.json_response({"error": "invalid or expired pairing code"}, status=403)

    async def handle_pair_confirm(self, request: web.Request) -> web.Response:
        """Second step: the other side proves it knew the code, and so do we."""
        try:
            body = await _small_json(request)
            port = int(body.get("port") or DEFAULT_PORT)
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)

        exchange = str(body.get("exchange") or "")
        device = self._pairing_devices.pop(exchange, None)
        confirmed = self.pairing.confirm(exchange, _unhex(body.get("proof")))
        if device is None or confirmed is None:
            return await self._refuse_pairing(request)

        device_id, fingerprint = device
        token, proof = confirmed
        device_name = str(body.get("device_name") or "Unknown device").strip()
        peer = self.store.add_peer(
            device_id=device_id,
            name=device_name,
            token=token,
            platform_name=str(body.get("platform") or "").strip(),
            address=request.remote or "",
            port=port,
            kind=str(body.get("kind") or "").strip(),
            fingerprint=fingerprint,
        )
        self._log(f"paired with {device_name!r} ({device_id[:8]})")
        if self._on_peer_paired:
            with contextlib.suppress(Exception):
                self._on_peer_paired(peer)
        return web.json_response({"proof": proof.hex()})

    async def handle_match(self, request: web.Request) -> web.Response:
        """The three steps of pairing by accepting the same number, see ``matching``."""
        if self.matcher is None:
            return web.json_response(
                {"error": "a storage is paired from the storage itself, with a code"}, status=403
            )
        try:
            body = await _small_json(request)
            exchange = str(body.get("exchange") or "")
            if request.path == protocol.EP_MATCH:
                if not _is_device(body.get("device_id"), body.get("fingerprint")):
                    raise ValueError("device_id is required")
                body["commitment"] = _unhex(body.get("commitment"))
                return web.json_response(self.matcher.receive(body, request.remote or ""))
            if request.path == protocol.EP_MATCH_REVEAL:
                self.matcher.reveal(exchange, _unhex(body.get("nonce")))
                return web.json_response({})
            return web.json_response({"accept": self.matcher.heard(exchange, body.get("accept"))})
        except protocol.ProtocolError as exc:
            return web.json_response({"error": str(exc)}, status=409)
        except (ValueError, TypeError):
            return web.json_response({"error": "invalid request"}, status=400)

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

    async def handle_rules(self, request: web.Request) -> web.Response:
        """Settle with the peer which files each game leaves out."""
        try:
            sent = {
                str(game_key): sync_rules.read_book(book)
                for game_key, book in (await request.json())["rules"].items()
            }
        except (ValueError, KeyError, TypeError, AttributeError):
            return web.json_response({"error": "invalid sync rules"}, status=400)

        def settle() -> dict:
            settled = {}
            for game_key, book in sent.items():
                if self.provider.get(game_key) is not None:
                    with contextlib.suppress(ValueError):
                        merged = exclusions.learn(self.store, self.provider, game_key, book)
                        settled[game_key] = sync_rules.write_book(merged)
            return settled

        return web.json_response({"rules": await asyncio.to_thread(settle)})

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
        return web.json_response(
            {
                "error": "sync is turned off for this game on that device",
                "game_key": game_key,
                "disabled": True,
            },
            status=404,
        )

    def _rules_for(self, request: web.Request, game_key: str) -> sync_rules.Rules:
        """The rules, plus any that the peer has and did not get to tell us."""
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
            self.store.saw_version(game_key, manifest)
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
            self.store.saw_version(game_key, replaced)
            self.store.saw_version(game_key, manifest)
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
