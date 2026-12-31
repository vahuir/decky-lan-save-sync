"""Client half of the sync: talks to a paired peer's :class:`SyncServer`.

Every request goes through :meth:`SyncClient._request`, which refuses to send
anything until the other end has proven to hold the expected certificate.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import secrets
import ssl
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Set, Tuple

import aiohttp

from . import pake, protocol
from .archive import apply_archive, backup_directory, pack_directory
from .identity import split_key
from .manifest import Manifest
from .pairing import is_device_id, party_id
from .protocol import AuthError, IdentityError, PeerUnavailable, ProtocolError
from .rules import Book, Rules, combine, read_book, to_header, write_book
from .tls import is_fingerprint, stranger_context
from .util import slugify
from .version import PROTOCOL_VERSION

DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=6, sock_read=120)
PROBE_TIMEOUT = aiohttp.ClientTimeout(total=6)
NONSENSE = "that device gave an answer that makes no sense"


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

    @contextlib.asynccontextmanager
    async def _request(
        self,
        method: str,
        address: str,
        port: int,
        path: str,
        fingerprint: Any,
        timeout: aiohttp.ClientTimeout = DEFAULT_TIMEOUT,
        **options: Any,
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """Ask the holder of that certificate, and nobody else.

        aiohttp compares it once connected, before it sends the request.
        """
        if not is_fingerprint(fingerprint):
            raise IdentityError("pair with that device again")
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.request(
                    method,
                    f"https://{address}:{port}{path}",
                    ssl=aiohttp.Fingerprint(bytes.fromhex(fingerprint)),
                    allow_redirects=False,
                    **options,
                ) as response:
                    yield response
        except aiohttp.ServerFingerprintMismatch as exc:
            raise IdentityError(
                f"the device at {address} is not the one you paired with. If you reinstalled "
                "it, unpair it and pair it again."
            ) from exc
        except aiohttp.ClientError as exc:
            raise PeerUnavailable(f"could not reach {address}:{port}: {exc}") from exc
        except asyncio.TimeoutError as exc:
            raise PeerUnavailable(f"{address}:{port} did not respond") from exc

    def _ask(self, peer: Dict[str, Any], method: str, path: str, headers=None, **options: Any):
        """The same, to a paired device and with its token."""
        address, port = self._endpoint(peer)
        headers = {**self._auth_headers(peer), **(headers or {})}
        return self._request(
            method, address, port, path, peer.get("fingerprint"), headers=headers, **options
        )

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

    # -- before pairing ----------------------------------------------------

    async def _info(self, address: str, port: int, fingerprint: Any) -> Dict[str, Any]:
        async with self._request(
            "GET", address, port, protocol.EP_INFO, fingerprint, PROBE_TIMEOUT
        ) as response:
            await self._raise_for_status(response)
            payload = await response.json()
        remote_protocol = int(payload.get("protocol", 0))
        if remote_protocol != PROTOCOL_VERSION:
            raise ProtocolError(
                f"peer speaks protocol v{remote_protocol}, this device speaks "
                f"v{PROTOCOL_VERSION}. Update both sides to the same release."
            )
        return payload

    async def probe(self, peer: Dict[str, Any]) -> Dict[str, Any]:
        """Whether a paired device is there, and it is really that one."""
        address, port = self._endpoint(peer)
        return await self._info(address, port, peer.get("fingerprint"))

    @staticmethod
    async def _certificate_at(address: str, port: int) -> str:
        """The fingerprint of whoever answers there, not to be trusted yet."""
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(address, port, ssl=stranger_context()),
                PROBE_TIMEOUT.total,
            )
        except ssl.SSLError as exc:
            raise ProtocolError(
                "that device does not encrypt its connections. Update LAN Save Sync on it."
            ) from exc
        except (OSError, asyncio.TimeoutError) as exc:
            raise PeerUnavailable(f"could not reach {address}:{port}: {exc}") from exc
        try:
            certificate = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        finally:
            writer.close()
        return hashlib.sha256(certificate).hexdigest()

    async def meet(self, address: str, port: int) -> Tuple[str, Dict[str, Any]]:
        """The certificate and description of a device that is not paired yet."""
        fingerprint = await self._certificate_at(address, port)
        info = await self._info(address, port, fingerprint)
        if not is_device_id(info.get("device_id")):
            raise ProtocolError(NONSENSE)
        return fingerprint, info

    async def post_to(
        self, address: str, port: int, fingerprint: str, path: str, body: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Send something to the device met there, as long as it is still the same."""
        async with self._request(
            "POST", address, port, path, fingerprint, PROBE_TIMEOUT, json=body
        ) as response:
            await self._raise_for_status(response)
            try:
                payload = await response.json()
            except ValueError as exc:
                raise ProtocolError(NONSENSE) from exc
        if not isinstance(payload, dict):
            raise ProtocolError(NONSENSE)
        return payload

    async def pair(self, address: str, port: int, code: str) -> Dict[str, Any]:
        """Pair using the code shown on the peer, which is never sent.

        The certificate seen here goes into the exchange. If it were not the
        peer's, but of someone in between, the proofs would not match.
        """
        fingerprint, info = await self.meet(address, port)
        device_id = info["device_id"]
        party = pake.Party(code.strip(), is_a=True)
        ours = self.store.identity.fingerprint
        answer = await self.post_to(
            address, port, fingerprint, protocol.EP_PAIR,
            {
                "device_id": self.store.device_id,
                "fingerprint": ours,
                "share": party.share.hex(),
            },
        )
        try:
            keys = party.finish(
                party_id(ours, self.store.device_id),
                party_id(fingerprint, device_id),
                bytes.fromhex(answer["share"]),
            )
            exchange = str(answer["exchange"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(NONSENSE) from exc
        answer = await self.post_to(
            address, port, fingerprint, protocol.EP_PAIR_CONFIRM,
            {
                "exchange": exchange,
                "proof": keys.confirm_a.hex(),
                "device_name": self.store.device_name,
                "platform": self.store.platform,
                "kind": self.store.kind,
                "port": int(self.store.get_setting("port")),
            },
        )
        try:
            proven = pake.matches(bytes.fromhex(answer["proof"]), keys.confirm_b)
        except (KeyError, TypeError, ValueError):
            proven = False
        if not proven:
            raise IdentityError("that device could not prove that it showed the code")

        peer = self.store.add_peer(
            device_id=device_id,
            name=str(info.get("device_name") or "Unknown"),
            token=pake.token_from(keys.shared),
            platform_name=str(info.get("platform") or ""),
            address=address,
            port=port,
            kind=str(info.get("kind") or ""),
            fingerprint=fingerprint,
        )
        self._log(f"paired with {peer['name']} at {address}:{port}")
        return peer

    # -- authenticated -----------------------------------------------------

    async def remote_games(self, peer: Dict[str, Any]) -> Dict[str, Any]:
        async with self._ask(peer, "GET", protocol.EP_GAMES) as response:
            await self._raise_for_status(response)
            return await response.json()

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
        """The games open on the peer."""
        async with self._ask(
            peer, "GET", protocol.EP_RUNNING, timeout=PROBE_TIMEOUT
        ) as response:
            await self._raise_for_status(response)
            payload = await response.json()
            return {str(game_key) for game_key in payload.get("running") or []}

    async def settle_rules(
        self, peer: Dict[str, Any], books: Dict[str, Book]
    ) -> Dict[str, Book]:
        """Tell a peer what each game leaves out, and get back what both say.

        Only about the games it has.
        """
        body = {"rules": {game_key: write_book(book) for game_key, book in books.items()}}
        async with self._ask(peer, "POST", protocol.EP_RULES, json=body) as response:
            await self._raise_for_status(response)
            payload = await response.json()
        try:
            return {
                game_key: read_book(book)
                for game_key, book in payload["rules"].items()
                if game_key in books
            }
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ProtocolError(NONSENSE) from exc

    async def remote_manifest_detail(
        self, peer: Dict[str, Any], game_key: str
    ) -> Optional[Tuple[Optional[Manifest], Dict[str, Any]]]:
        """The peer's manifest plus the envelope around it.

        The envelope carries where the peer keeps this game's saves, which is
        what lets each device show both folder locations side by side.

        The manifest is ``None`` when the peer has the game but its user turned
        sync off for it; the envelope then says ``disabled``.
        """
        async with self._ask(peer, "GET", f"/api/v1/games/{game_key}/manifest") as response:
            if response.status == 404:
                with contextlib.suppress(ValueError, aiohttp.ContentTypeError):
                    payload = await response.json()
                    if isinstance(payload, dict) and payload.get("disabled"):
                        return None, payload
                return None
            await self._raise_for_status(response)
            payload = await response.json()
            return Manifest.from_dict(payload), payload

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

        incoming = self.work_dir / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        bundle = incoming / f"{game_key}-{secrets.token_hex(8)}.tar.gz"

        try:
            async with self._ask(
                peer,
                "GET",
                f"/api/v1/games/{game_key}/archive",
                headers=self._rules_header(rules),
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
            self.store.saw_version(game_key, manifest)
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
            headers = self._rules_header(rules)
            headers["Content-Type"] = "application/gzip"
            headers[protocol.HEADER_NAMES] = json.dumps(
                {"game": entry.app_name, "user": entry.user_name}
            )

            with open(bundle, "rb") as handle:
                async with self._ask(
                    peer,
                    "POST",
                    f"/api/v1/games/{game_key}/archive",
                    headers=headers,
                    data=handle,
                ) as response:
                    await self._raise_for_status(response)
                    payload = await response.json()

            # Digest is read from disk, so no provider sweep is needed here;
            # this runs inside the sync-all loop.
            manifest = await asyncio.to_thread(self.provider.manifest, game_key, False, rules)
            self.store.saw_version(game_key, manifest)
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
        finally:
            with contextlib.suppress(OSError):
                bundle.unlink()

    async def unpair(self, peer: Dict[str, Any]) -> bool:
        """Tell the peer to forget us, then forget it. Best effort."""
        try:
            async with self._ask(
                peer, "POST", protocol.EP_UNPAIR, timeout=PROBE_TIMEOUT
            ) as response:
                await self._raise_for_status(response)
        except Exception as exc:
            # The peer may be offline; still drop it locally.
            self._log(f"remote unpair failed ({exc}); removing locally anyway")
        return self.store.remove_peer(peer["device_id"])
