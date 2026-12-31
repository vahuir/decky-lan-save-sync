"""Pairing two devices by accepting the same number on both screens.

Like Bluetooth's numeric comparison. The number comes out of both certificates
and a random value from each side, so with someone in between the screens show
different ones. The side that starts commits to its value before it sees the
other's: otherwise whoever is in between could keep trying values until both
numbers agreed.

One person usually has both devices in front of them, but both have to accept.
If only one did, an impostor could tell the other that it had been accepted.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import itertools
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from . import protocol
from .client import NONSENSE
from .pairing import party_id
from .protocol import PeerUnavailable, ProtocolError
from .state import DEFAULT_PORT, KIND_STORAGE

CONTEXT = b"LAN Save Sync matching 3"
TTL = 120.0
#: A device that started and never went on must not keep others from pairing.
REVEAL_TTL = 10.0
#: How long a device that was turned down has to wait before it asks again.
COOL_DOWN = 30.0
POLL = 1.0

WAITING, ACCEPTED, DECLINED, EXPIRED = "waiting", "accepted", "declined", "expired"


def _digest(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(len(p).to_bytes(4, "big") + p for p in parts)).digest()


def commitment(starter: bytes, nonce: bytes) -> bytes:
    return _digest(CONTEXT, b"commitment", starter, nonce)


def number(starter: bytes, other: bytes, nonce: bytes, other_nonce: bytes) -> str:
    """What both screens show."""
    value = _digest(CONTEXT, b"number", starter, other, nonce, other_nonce)
    return f"{int.from_bytes(value, 'big') % 1_000_000:06}"


def token(starter: bytes, other: bytes, nonce: bytes, other_nonce: bytes) -> str:
    """The key both devices use from then on. The values it needs only travel encrypted."""
    return hmac.digest(
        nonce + other_nonce, _digest(CONTEXT, b"token", starter, other), "sha256"
    ).hex()


_ids = itertools.count(1)


@dataclass
class Match:
    """One attempt to pair, as seen from either side."""

    outgoing: bool
    #: What to store about the other device once both have accepted.
    peer: Dict[str, Any]
    exchange: str
    number: str = ""
    #: The answers given on this screen and on the other.
    here: Optional[bool] = None
    there: Optional[bool] = None
    expires_at: float = field(default_factory=lambda: time.time() + TTL)
    id: int = field(default_factory=lambda: next(_ids))
    answered: asyncio.Event = field(default_factory=asyncio.Event)
    #: Only while the other side has not revealed its value.
    nonce: bytes = b""
    commitment: bytes = b""
    finished: bool = False

    @property
    def state(self) -> str:
        if self.here is False or self.there is False:
            return DECLINED
        if self.here and self.there:
            return ACCEPTED
        return EXPIRED if time.time() >= self.expires_at else WAITING

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "number": self.number,
            "device_name": self.peer["name"],
            "platform": self.peer["platform_name"],
            "kind": self.peer["kind"],
            "outgoing": self.outgoing,
            "accepted_here": bool(self.here),
            "state": self.state if self.finished or self.state == EXPIRED else WAITING,
            "seconds_remaining": max(0, int(self.expires_at - time.time())),
        }


def _text(value: object, limit: int = 60) -> str:
    """A name from a stranger, fit to be shown."""
    text = "".join(c for c in str(value or "") if c.isprintable())
    return " ".join(text.split())[:limit]


class Matcher:
    """Pairs this device with others, one at a time."""

    def __init__(
        self,
        store,
        client,
        on_change: Optional[Callable[[Match], None]] = None,
        on_paired: Optional[Callable[[Dict[str, Any]], None]] = None,
        logger: Optional[Callable[[str], None]] = None,
    ):
        self.store = store
        self.client = client
        self._on_change = on_change or (lambda _match: None)
        self._on_paired = on_paired or (lambda _peer: None)
        self._log = logger or (lambda _message: None)
        #: The last attempt, kept once over so that the screen can say how it went.
        self.current: Optional[Match] = None
        self._starting = False
        self._task: Optional[asyncio.Task] = None
        self._turned_down: Dict[str, float] = {}

    # -- on this device ----------------------------------------------------

    @property
    def busy(self) -> bool:
        match = self.current
        return self._starting or (
            match is not None and not match.finished and time.time() < match.expires_at
        )

    def to_dict(self) -> Optional[Dict[str, Any]]:
        match = self.current
        return match.to_dict() if match and match.number else None

    def _our_id(self) -> bytes:
        return party_id(self.store.identity.fingerprint, self.store.device_id)

    async def start(self, address: str, port: int) -> Match:
        """Ask the device there to pair, and get the number to show."""
        if self.busy:
            raise ProtocolError("another device is being paired right now")
        self._starting = True
        try:
            match = await self._introduce(address, port)
        finally:
            self._starting = False
        self.current = match
        self._task = asyncio.create_task(self._follow(match, address, port))
        self._on_change(match)
        return match

    async def _introduce(self, address: str, port: int) -> Match:
        fingerprint, info = await self.client.meet(address, port)
        if info.get("kind") == KIND_STORAGE:
            raise ProtocolError("a storage is paired from the storage itself, with a code")
        ours = self._our_id()
        theirs = party_id(fingerprint, info["device_id"])
        nonce = secrets.token_bytes(32)
        answer = await self.client.post_to(
            address, port, fingerprint, protocol.EP_MATCH,
            {
                "device_id": self.store.device_id,
                "fingerprint": self.store.identity.fingerprint,
                "device_name": self.store.device_name,
                "platform": self.store.platform,
                "kind": self.store.kind,
                "port": int(self.store.get_setting("port")),
                "commitment": commitment(ours, nonce).hex(),
            },
        )
        try:
            exchange, other_nonce = str(answer["exchange"]), bytes.fromhex(answer["nonce"])
            if len(other_nonce) != 32:
                raise ValueError("wrong size")
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolError(NONSENSE) from exc
        # Only now, with the other value already fixed, is ours told.
        await self.client.post_to(
            address, port, fingerprint, protocol.EP_MATCH_REVEAL,
            {"exchange": exchange, "nonce": nonce.hex()},
        )
        values = (ours, theirs, nonce, other_nonce)
        return Match(
            outgoing=True,
            exchange=exchange,
            number=number(*values),
            peer={
                "device_id": info["device_id"],
                "name": _text(info.get("device_name")) or "Unknown device",
                "token": token(*values),
                "platform_name": _text(info.get("platform")),
                "kind": _text(info.get("kind")),
                "address": address,
                "port": port,
                "fingerprint": fingerprint,
            },
        )

    async def _follow(self, match: Match, address: str, port: int) -> None:
        """Tell the other side what was answered here, and learn what was there."""
        while time.time() < match.expires_at:
            match.answered.clear()
            told = match.here
            try:
                reply = await self.client.post_to(
                    address, port, match.peer["fingerprint"], protocol.EP_MATCH_ANSWER,
                    {"exchange": match.exchange, "accept": told},
                )
                there = reply.get("accept")
                match.there = there if isinstance(there, bool) else None
            except PeerUnavailable:
                pass  # It may come back before this expires.
            except ProtocolError as exc:
                self._log(f"[pairing] {match.peer['name']} ended it: {exc}")
                match.there = False
            else:
                # Paired only once the other side knows that it was accepted here.
                if told and match.there:
                    break
            if match.there is False or told is False:
                break
            try:
                await asyncio.wait_for(match.answered.wait(), POLL)
            except asyncio.TimeoutError:
                pass
        else:
            match.there = None
        self._finish(match)

    def answer(self, accept: bool) -> None:
        """What the user said about the number on this screen."""
        match = self.current
        if match is None or not match.number or match.here is not None or not self.busy:
            raise ProtocolError("that pairing is over. Start again.")
        match.here = bool(accept)
        match.answered.set()
        if match.outgoing or match.state == WAITING:
            self._on_change(match)  # If this side started, _follow does the rest.
        else:
            self._finish(match)

    def _finish(self, match: Match) -> None:
        match.finished = True
        if match.state == ACCEPTED:
            peer = self.store.add_peer(**match.peer)
            self._log(f"[pairing] paired with {peer['name']!r}")
            self._on_change(match)
            self._on_paired(peer)
        else:
            self._log(f"[pairing] not paired with {match.peer['name']!r}: {match.state}")
            if match.here is False and not match.outgoing:
                self._turned_down[match.peer["address"]] = time.time() + COOL_DOWN
            self._on_change(match)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    # -- asked by another device -------------------------------------------

    def receive(self, body: Dict[str, Any], address: str) -> Dict[str, Any]:
        """Another device wants to pair. Raises ``ProtocolError`` to refuse."""
        now = time.time()
        self._turned_down = {k: v for k, v in self._turned_down.items() if v > now}
        if address in self._turned_down:
            raise ProtocolError("it was declined there. Wait half a minute to try again")
        if self.busy:
            raise ProtocolError("that device is pairing with another one right now")
        committed = body["commitment"]
        if len(committed) != 32:
            raise ValueError("commitment is required")
        self.current = Match(
            outgoing=False,
            exchange=secrets.token_hex(16),
            nonce=secrets.token_bytes(32),
            commitment=committed,
            expires_at=now + REVEAL_TTL,
            peer={
                "device_id": body["device_id"],
                "name": _text(body.get("device_name")) or "Unknown device",
                "token": "",
                "platform_name": _text(body.get("platform")),
                "kind": _text(body.get("kind")),
                "address": address,
                "port": int(body.get("port") or DEFAULT_PORT),
                "fingerprint": body["fingerprint"],
            },
        )
        return {"exchange": self.current.exchange, "nonce": self.current.nonce.hex()}

    def _asked(self, exchange: str) -> Match:
        match = self.current
        if match is None or match.outgoing or not hmac.compare_digest(
            match.exchange.encode(), exchange.encode()
        ):
            raise ProtocolError("that pairing is over")
        return match

    def reveal(self, exchange: str, nonce: bytes) -> None:
        """The other device's value, which has to be the one it committed to."""
        match = self._asked(exchange)
        starter = party_id(match.peer["fingerprint"], match.peer["device_id"])
        if match.number or match.state != WAITING or not hmac.compare_digest(
            commitment(starter, nonce), match.commitment
        ):
            self.current = None
            raise ProtocolError("that is not what was announced")
        values = (starter, self._our_id(), nonce, match.nonce)
        match.number, match.peer["token"] = number(*values), token(*values)
        match.expires_at = time.time() + TTL
        self._log(f"[pairing] {match.peer['name']!r} at {match.peer['address']} wants to pair")
        self._on_change(match)

    def heard(self, exchange: str, accept: Any) -> Optional[bool]:
        """What was answered on the other screen. Returns what was answered here."""
        match = self._asked(exchange)
        if not match.number:
            raise ProtocolError("that pairing is over")
        if match.state == WAITING and isinstance(accept, bool) and match.there is not accept:
            match.there = accept
            if match.state != WAITING:
                self._finish(match)
        return False if match.state in (DECLINED, EXPIRED) else match.here
