"""SPAKE2 (RFC 9382) over P-256: agree on a key from a short code.

A six digit code is far too weak to send, even hashed: whoever saw it go by
could try all million. Here neither side reveals anything to test guesses on,
so an attacker in the middle gets a single try per exchange, and has to make it
live. Both identities go into the result, so it only works out when each side
is really talking to the certificate it thinks it is.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import NamedTuple, Optional

from . import p256

# Points whose relation to the base point nobody knows, from the RFC.
M = p256.decompress(
    bytes.fromhex("02886e2f97ace46e55ba9dd7242579f2993b64e16ef3dcab95afd497333d8fa12f")
)
N = p256.decompress(
    bytes.fromhex("03d8bbd6c639c62937b04d997f38c3770719c629d7014d49a24b4f98baa1292b49")
)
CONTEXT = b"LAN Save Sync pairing 3"


class Keys(NamedTuple):
    shared: bytes
    #: What the side that typed the code sends to prove it, and then the other.
    confirm_a: bytes
    confirm_b: bytes


def _expand(key: bytes, info: bytes, size: int) -> bytes:
    """HKDF-SHA256 without salt, for up to one block."""
    extracted = hmac.digest(bytes(32), key, "sha256")
    return hmac.digest(extracted, info + b"\x01", "sha256")[:size]


def scalar_from_code(code: str) -> int:
    # Slowing this down would not help: there is nothing to try guesses on.
    return int.from_bytes(hashlib.sha512(CONTEXT + code.encode()).digest(), "big") % p256.ORDER


def derive(a: bytes, b: bytes, share_a: bytes, share_b: bytes, point: p256.Point, w: int,
           context: bytes) -> Keys:
    """The key schedule of RFC 9382, section 4."""
    parts = (a, b, share_a, share_b, p256.encode(point), w.to_bytes(32, "big"))
    transcript = b"".join(len(part).to_bytes(8, "little") + part for part in parts)
    digest = hashlib.sha256(transcript).digest()
    confirmation = _expand(digest[16:], b"ConfirmationKeys" + context, 32)
    return Keys(
        digest[:16],
        hmac.digest(confirmation[:16], transcript, "sha256"),
        hmac.digest(confirmation[16:], transcript, "sha256"),
    )


def token_from(shared: bytes) -> str:
    """The key both devices use from then on. It never crosses the network."""
    return _expand(shared, CONTEXT + b" token", 32).hex()


def matches(one: bytes, other: bytes) -> bool:
    return secrets.compare_digest(one, other)


class Party:
    """One side of an exchange: A typed the code, B is showing it."""

    def __init__(self, code: str, is_a: bool, secret: Optional[int] = None):
        self._is_a = is_a
        self._w = scalar_from_code(code)
        self._secret = secret or p256.random_scalar()
        mine, theirs = (M, N) if is_a else (N, M)
        self._unmask = p256.negate(p256.multiply(self._w, theirs))
        self.share = p256.encode(
            p256.add(
                p256.multiply(self._w, mine), p256.multiply(self._secret, p256.BASE)
            )
        )

    def finish(self, a: bytes, b: bytes, share: bytes) -> Keys:
        """Raises ``ValueError`` if the other side's share is not a valid one."""
        blinded = p256.add(p256.decode(share), self._unmask)
        point = p256.multiply(self._secret, blinded)
        if point is None:
            raise ValueError("that share gives the key away")
        shares = (self.share, share) if self._is_a else (share, self.share)
        return derive(a, b, *shares, point, self._w, CONTEXT)
