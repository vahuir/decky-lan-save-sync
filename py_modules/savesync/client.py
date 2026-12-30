"""Client half of the sync: talks to a paired peer's :class:`SyncServer`."""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import aiohttp

from . import protocol
from .archive import apply_archive, backup_directory, pack_directory
from .identity import split_key
from .manifest import Manifest
from .protocol import AuthError, PeerUnavailable, ProtocolError
from .rules import Rules, combine, to_header
from .util import slugify
from .version import PROTOCOL_VERSION, VERSION

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=6, sock_read=120)
PROBE_TIMEOUT = aiohttp.ClientTimeout(total=6)


class SyncClient:
    """Outbound half of the protocol."""

    def __init__(self, store, provider, work_dir: Path, logger: Optional[Callable[[str], None]] = None):
        self.store = store
        self.provider = provider
        self.work_dir = Path(work_dir)
        self._logger = logger

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(f"[client] {message}")

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _base(address: str, port: int) -> str:
        return f"http://{address}:{port}"

    def _auth_headers(self, peer: Dict[str, Any]) -> Dict[str, str]:
        return {
            protocol.HEADER_TOKEN: f"Bearer {peer.get('token', '')}",
            protocol.HEADER_DEVICE: self.store.device_id,
            protocol.HEADER_PROTOCOL: str(PROTOCOL_VERSION),
        }

    @staticmethod
    def _endpoint(peer: Dict[str, Any]) -> tuple:
        address = peer.get("address") or ""
        port = int(peer.get("port") or 0)
        if not address or not port:
            raise PeerUnavailable("peer address is unknown; wait for it to be discovered")
        return address, port

    async def _raise_for_status(self, response: aiohttp.ClientResponse) -> None:
        if response.status == 401:
            raise AuthError("this device is no longer paired with that peer")
        if response.status >= 400:
            detail = ""
            with contextlib.suppress(Exception):
                body = await response.json()
                detail = str(body.get("error", ""))
            raise ProtocolError(detail or f"peer returned HTTP {response.status}")

    # -- unauthenticated ---------------------------------------------------

    async def probe(self, address: str, port: int) -> Dict[str, Any]:
        """Fetch ``/info`` from a device we may not be paired with yet."""
        url = self._base(address, port) + protocol.EP_INFO
        try:
            async with aiohttp.ClientSession(timeout=PROBE_TIMEOUT) as session:
                async with session.get(url) as response:
                    await self._raise_for_status(response)
                    payload = await response.json()
        except aiohttp.ClientError as exc:
            raise PeerUnavailable(f"could not reach {address}:{port}: {exc}") from exc
        except asyncio.TimeoutError as exc:
            raise PeerUnavailable(f"{address}:{port} did not respond") from exc

        remote_protocol = int(payload.get("protocol", 0))
        if remote_protocol != PROTOCOL_VERSION:
            raise ProtocolError(
                f"peer speaks protocol v{remote_protocol}, this device speaks "
                f"v{PROTOCOL_VERSION}. Update both sides to the same release."
            )
        return payload

    async def pair(self, address: str, port: int, code: str) -> Dict[str, Any]:
        """Submit a pairing code shown on the peer, and store the token."""
        info = await self.probe(address, port)
        url = self._base(address, port) + protocol.EP_PAIR
        body = {
            "code": code,
            "device_id": self.store.device_id,
            "device_name": self.store.device_name,
            "platform": self.store.platform,
            "kind": self.store.kind,
            "port": int(self.store.get_setting("port")),
            "version": VERSION,
        }
        try:
            async with aiohttp.ClientSession(timeout=PROBE_TIMEOUT) as session:
                async with session.post(url, json=body) as response:
                    await self._raise_for_status(response)
                    payload = await response.json()
        except aiohttp.ClientError as exc:
            raise PeerUnavailable(str(exc)) from exc

        peer = self.store.add_peer(
            device_id=payload["device_id"],
            name=payload.get("device_name") or info.get("device_name") or "Unknown",
            token=payload["token"],
            platform_name=payload.get("platform", ""),
            address=address,
            port=port,
            kind=str(payload.get("kind") or ""),
        )
        self._log(f"paired with {peer['name']} at {address}:{port}")
        return peer

    # -- authenticated -----------------------------------------------------

    async def remote_games(self, peer: Dict[str, Any]) -> Dict[str, Any]:
        address, port = self._endpoint(peer)
        url = self._base(address, port) + protocol.EP_GAMES
        try:
            async with aiohttp.ClientSession(timeout=DEFAULT_TIMEOUT) as session:
                async with session.get(url, headers=self._auth_headers(peer)) as response:
                    await self._raise_for_status(response)
                    return await response.json()
        except aiohttp.ClientError as exc:
            raise PeerUnavailable(str(exc)) from exc

    async def link_options(self, peers: List[Dict[str, Any]], game_key: str) -> List[Dict[str, Any]]:
        """Games on other devices that this one could be, the likeliest first.

        Needed when a game comes from Steam on one device and was added by hand
        on another: nothing in their ids says they are the same.
        """
        games = await asyncio.to_thread(self.provider.list_games)
        entry = next((game for game in games if game.game_key == game_key), None)
        if entry is None:
            return []
        here = {game.game_key for game in games}

        async def ask(peer: Dict[str, Any]):
            try:
                return peer, (await self.remote_games(peer)).get("games") or []
            except (PeerUnavailable, ProtocolError, AuthError):
                return peer, []

        options: Dict[str, Dict[str, Any]] = {}
        for peer, theirs in await asyncio.gather(*(ask(peer) for peer in peers)):
            for game in theirs:
                key = str(game.get("game_key") or "")
                parts = split_key(key)
                if parts is None or parts[0] != entry.user_id or key in here:
                    continue
                name = str(game.get("app_name") or parts[1])
                option = options.setdefault(
                    parts[1], {"game": parts[1], "app_name": name, "devices": []}
                )
                option["devices"].append(peer.get("name", ""))
        return sorted(
            options.values(),
            key=lambda o: (slugify(o["app_name"]) != entry.name_key, o["app_name"].lower()),
        )

    async def running_games(self, peer: Dict[str, Any]) -> Set[str]:
        """The games open on the peer. Versions before 0.5.1 cannot tell."""
        address, port = self._endpoint(peer)
        url = self._base(address, port) + protocol.EP_RUNNING
        try:
            async with aiohttp.ClientSession(timeout=PROBE_TIMEOUT) as session:
                async with session.get(url, headers=self._auth_headers(peer)) as response:
                    if response.status == 404:
                        return set()
                    await self._raise_for_status(response)
                    payload = await response.json()
                    return {str(game_key) for game_key in payload.get("running") or []}
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise PeerUnavailable(str(exc) or "no answer") from exc

    async def remote_manifest_detail(
        self, peer: Dict[str, Any], game_key: str
    ) -> Optional[Tuple[Optional[Manifest], Dict[str, Any]]]:
        """The peer's manifest plus the envelope around it.

        The envelope carries where the peer keeps this game's saves, which is
        what lets each device show both folder locations side by side.

        The manifest is ``None`` when the peer has the game but its user turned
        sync off for it; the envelope then says ``disabled``.
        """
        address, port = self._endpoint(peer)
        url = self._base(address, port) + f"/api/v1/games/{game_key}/manifest"
        try:
            async with aiohttp.ClientSession(timeout=DEFAULT_TIMEOUT) as session:
                async with session.get(url, headers=self._auth_headers(peer)) as response:
                    if response.status == 404:
                        with contextlib.suppress(ValueError, aiohttp.ContentTypeError):
                            payload = await response.json()
                            if isinstance(payload, dict) and payload.get("disabled"):
                                return None, payload
                        return None
                    await self._raise_for_status(response)
                    payload = await response.json()
                    return Manifest.from_dict(payload), payload
        except aiohttp.ClientError as exc:
            raise PeerUnavailable(str(exc)) from exc

    async def remote_manifest(self, peer: Dict[str, Any], game_key: str) -> Optional[Manifest]:
        """The peer's manifest, or ``None`` if it does not have that game."""
        detail = await self.remote_manifest_detail(peer, game_key)
        return detail[0] if detail else None

    @staticmethod
    def _rules_header(rules: Rules) -> Dict[str, str]:
        return {protocol.HEADER_RULES: to_header(rules)} if rules else {}

    async def download(self, peer: Dict[str, Any], game_key: str, peer_rules: Rules = ()
    ) -> Dict[str, Any]:
        """Pull the peer's save and apply it here, after backing ours up."""
        rules = combine(self.provider.rules_for(game_key), peer_rules)
        entry = await asyncio.to_thread(self.provider.get, game_key)
        if entry is None or not entry.save_path:
            raise ProtocolError(f"{game_key} has no resolved save folder on this device")

        address, port = self._endpoint(peer)
        url = self._base(address, port) + f"/api/v1/games/{game_key}/archive"
        incoming = self.work_dir / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        bundle = incoming / f"{game_key}-{secrets.token_hex(8)}.tar.gz"

        try:
            async with aiohttp.ClientSession(timeout=DEFAULT_TIMEOUT) as session:
                async with session.get(
                    url, headers={**self._auth_headers(peer), **self._rules_header(rules)}
                ) as response:
                    await self._raise_for_status(response)
                    with open(bundle, "wb") as handle:
                        async for chunk in response.content.iter_chunked(1 << 16):
                            handle.write(chunk)

            if game_key in self.store.running_games:
                # The player did not wait for it.
                raise ProtocolError("the game was opened here while its save was arriving")

            backup_path = await asyncio.to_thread(
                backup_directory,
                Path(entry.save_path),
                self.work_dir / "backups",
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
            self.store.record_sync(
                game_key,
                peer["device_id"],
                manifest.digest,
                protocol.DIRECTION_DOWNLOAD,
                files=manifest.file_count,
                size=manifest.total_size,
            )
            self._log(f"downloaded {game_key}: {result.written} file(s) applied")
            return {
                "direction": protocol.DIRECTION_DOWNLOAD,
                "written": result.written,
                "deleted": result.deleted,
                "backup": backup_path,
                "digest": manifest.digest,
            }
        except aiohttp.ClientError as exc:
            raise PeerUnavailable(str(exc)) from exc
        finally:
            with contextlib.suppress(OSError):
                bundle.unlink()

    async def upload(self, peer: Dict[str, Any], game_key: str, peer_rules: Rules = ()
    ) -> Dict[str, Any]:
        """Push our save to the peer."""
        rules = combine(self.provider.rules_for(game_key), peer_rules)
        entry = await asyncio.to_thread(self.provider.get, game_key)
        if entry is None or not entry.save_path:
            raise ProtocolError(f"{game_key} has no resolved save folder on this device")

        address, port = self._endpoint(peer)
        url = self._base(address, port) + f"/api/v1/games/{game_key}/archive"
        outgoing = self.work_dir / "outgoing"
        outgoing.mkdir(parents=True, exist_ok=True)
        bundle = outgoing / f"{game_key}-{secrets.token_hex(8)}.tar.gz"

        try:
            await asyncio.to_thread(
                pack_directory,
                Path(entry.save_path),
                bundle,
                rules=rules,
            )
            headers = {**self._auth_headers(peer), **self._rules_header(rules)}
            headers["Content-Type"] = "application/gzip"
            headers[protocol.HEADER_NAMES] = json.dumps(
                {"game": entry.app_name, "user": entry.user_name}
            )

            async with aiohttp.ClientSession(timeout=DEFAULT_TIMEOUT) as session:
                with open(bundle, "rb") as handle:
                    async with session.post(url, data=handle, headers=headers) as response:
                        await self._raise_for_status(response)
                        payload = await response.json()

            # Digest is read from disk, so no provider sweep is needed here;
            # this runs inside the sync-all loop.
            manifest = await asyncio.to_thread(self.provider.manifest, game_key, False, rules)
            self.store.record_sync(
                game_key,
                peer["device_id"],
                manifest.digest,
                protocol.DIRECTION_UPLOAD,
                files=manifest.file_count,
                size=manifest.total_size,
            )
            self._log(f"uploaded {game_key}: {payload.get('written', 0)} file(s) applied remotely")
            return {
                "direction": protocol.DIRECTION_UPLOAD,
                "written": int(payload.get("written", 0)),
                "deleted": int(payload.get("deleted", 0)),
                "backup": payload.get("backup", ""),
                "digest": manifest.digest,
            }
        except aiohttp.ClientError as exc:
            raise PeerUnavailable(str(exc)) from exc
        finally:
            with contextlib.suppress(OSError):
                bundle.unlink()

    async def unpair(self, peer: Dict[str, Any]) -> bool:
        """Tell the peer to forget us, then forget it. Best effort."""
        try:
            address, port = self._endpoint(peer)
            url = self._base(address, port) + protocol.EP_UNPAIR
            async with aiohttp.ClientSession(timeout=PROBE_TIMEOUT) as session:
                async with session.post(url, headers=self._auth_headers(peer)) as response:
                    await self._raise_for_status(response)
        except Exception as exc:
            # The peer may be offline; still drop it locally.
            self._log(f"remote unpair failed ({exc}); removing locally anyway")
        return self.store.remove_peer(peer["device_id"])
