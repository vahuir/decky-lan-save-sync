"""Code-based device pairing.

The flow mirrors what people already expect from pairing a phone or a console:

1. One device opens a pairing window and shows a 6-digit code.
2. The other device connects, and both prove to each other that they know it
   without sending it (:mod:`savesync.pake`).
3. Both sides store the token that comes out, and each other's certificate.

The code is short-lived and rate-limited, because it is the only thing standing
between a LAN neighbour and someone's saves.
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from . import pake

CODE_LENGTH = 6
DEFAULT_TTL = 180.0  # seconds a pairing window stays open
MAX_ATTEMPTS = 5


def generate_code() -> str:
    """A 6-digit code, uniformly random (no modulo bias)."""
    return "".join(str(secrets.randbelow(10)) for _ in range(CODE_LENGTH))


def is_device_id(value: object) -> bool:
    """Whether a stranger gave something that can go into the exchange, and into logs."""
    return isinstance(value, str) and bool(re.fullmatch(r"[\w-]{1,100}", value, re.ASCII))


def party_id(fingerprint: str, device_id: str) -> bytes:
    """How each side is named in the exchange. The fingerprint has a fixed size."""
    return f"{fingerprint}:{device_id}".encode()


@dataclass
class PairingSession:
    """An open pairing window on the device that is *displaying* the code."""

    code: str
    expires_at: float
    attempts: int = 0
    #: Exchanges waiting for the other side's proof.
    pending: Dict[str, pake.Keys] = field(default_factory=dict)

    @classmethod
    def open(cls, ttl: float = DEFAULT_TTL) -> "PairingSession":
        return cls(code=generate_code(), expires_at=time.time() + ttl)

    @property
    def expired(self) -> bool:
        return time.time() >= self.expires_at

    @property
    def seconds_remaining(self) -> int:
        return max(0, int(self.expires_at - time.time()))

    @property
    def exhausted(self) -> bool:
        return self.attempts >= MAX_ATTEMPTS and not self.pending

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "expires_at": self.expires_at,
            "seconds_remaining": self.seconds_remaining,
            "attempts_remaining": max(0, MAX_ATTEMPTS - self.attempts),
            "expired": self.expired,
        }


class PairingManager:
    """Holds at most one open pairing window at a time."""

    def __init__(self) -> None:
        self._session: Optional[PairingSession] = None

    @property
    def session(self) -> Optional[PairingSession]:
        if self._session and (self._session.expired or self._session.exhausted):
            self._session = None
        return self._session

    def start(self, ttl: float = DEFAULT_TTL) -> PairingSession:
        self._session = PairingSession.open(ttl)
        return self._session

    def cancel(self) -> None:
        self._session = None

    def begin(self, theirs: bytes, ours: bytes, share: bytes) -> Optional[Tuple[str, bytes]]:
        """Answer the other side's share: an id for the exchange, and our share.

        Counts as an attempt already, since starting is what allows a guess.
        """
        session = self.session
        if session is None or session.attempts >= MAX_ATTEMPTS:
            return None
        session.attempts += 1
        party = pake.Party(session.code, is_a=False)
        try:
            keys = party.finish(theirs, ours, share)
        except ValueError:
            return None
        exchange = secrets.token_hex(16)
        session.pending[exchange] = keys
        return exchange, party.share

    def is_pending(self, exchange: str) -> bool:
        return self._session is not None and exchange in self._session.pending

    def confirm(self, exchange: str, proof: bytes) -> Optional[Tuple[str, bytes]]:
        """The token and our own proof, if the other side did know the code."""
        session = self.session
        keys = session.pending.pop(exchange, None) if session else None
        if keys is None or not pake.matches(proof, keys.confirm_a):
            return None
        # Single-use: close the window as soon as it is claimed.
        self._session = None
        return pake.token_from(keys.shared), keys.confirm_b
