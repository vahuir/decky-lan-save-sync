"""Code-based device pairing.

The flow mirrors what people already expect from pairing a phone or a console:

1. One device opens a pairing window and shows a 6-digit code.
2. The other device connects and submits that code.
3. Both sides store a shared random token; every later request carries it.

The code is short-lived and rate-limited, because it is the only thing standing
between a LAN neighbour and someone's saves.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Optional

CODE_LENGTH = 6
DEFAULT_TTL = 180.0  # seconds a pairing window stays open
MAX_ATTEMPTS = 5


def generate_code() -> str:
    """A 6-digit code, uniformly random (no modulo bias)."""
    return "".join(str(secrets.randbelow(10)) for _ in range(CODE_LENGTH))


def generate_token() -> str:
    return secrets.token_hex(32)


@dataclass
class PairingSession:
    """An open pairing window on the device that is *displaying* the code."""

    code: str
    expires_at: float
    attempts: int = 0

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
        return self.attempts >= MAX_ATTEMPTS

    def verify(self, submitted: str) -> bool:
        """Check a submitted code in constant time, counting failed attempts."""
        if self.expired or self.exhausted:
            return False
        self.attempts += 1
        submitted = (submitted or "").strip()
        # compare_digest on equal-length ASCII avoids leaking the code by timing.
        if len(submitted) != len(self.code):
            return False
        return secrets.compare_digest(submitted, self.code)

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

    def verify(self, submitted: str) -> bool:
        session = self.session
        if session is None:
            return False
        ok = session.verify(submitted)
        if ok:
            # Single-use: close the window as soon as it is claimed.
            self._session = None
        return ok
