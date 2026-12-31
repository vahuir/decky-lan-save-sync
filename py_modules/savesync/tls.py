"""Who a device is on the network, and encrypted connections between devices.

Each device makes itself a key and a certificate that nobody else vouches for.
Pairing exchanges their fingerprints, and from then on a device only talks to
the holder of that exact certificate: being found at an address proves nothing.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import ssl
from pathlib import Path
from typing import Tuple

from . import p256

_FINGERPRINT = re.compile(r"[0-9a-f]{64}", re.ASCII)

# Object identifiers, already encoded.
_ECDSA_SHA256 = "2a8648ce3d040302"
_EC_KEY = "2a8648ce3d0201"
_P256 = "2a8648ce3d030107"
_COMMON_NAME = "550403"


def is_fingerprint(value: object) -> bool:
    return isinstance(value, str) and bool(_FINGERPRINT.fullmatch(value))


# -- making a certificate --------------------------------------------------


def _der(tag: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    size = len(body)
    if size < 128:
        return bytes([tag, size]) + body
    length = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([tag, 128 + len(length)]) + length + body


def _sequence(*parts: bytes) -> bytes:
    return _der(0x30, *parts)


def _integer(value: int) -> bytes:
    return _der(0x02, value.to_bytes(value.bit_length() // 8 + 1, "big"))


def _oid(encoded: str) -> bytes:
    return _der(0x06, bytes.fromhex(encoded))


def _bits(data: bytes) -> bytes:
    return _der(0x03, b"\x00", data)


def _pem(label: str, der: bytes) -> str:
    return f"-----BEGIN {label}-----\n{base64.encodebytes(der).decode()}-----END {label}-----\n"


def _sign(message: bytes, key: int) -> bytes:
    digest = int.from_bytes(hashlib.sha256(message).digest(), "big")
    while True:
        nonce = p256.random_scalar()
        r = p256.multiply(nonce, p256.BASE)[0] % p256.ORDER
        s = pow(nonce, -1, p256.ORDER) * (digest + r * key) % p256.ORDER
        if r and s:
            return _sequence(_integer(r), _integer(s))


def make_certificate() -> str:
    """A new key and its self-signed certificate, as PEM."""
    key = p256.random_scalar()
    public = p256.encode(p256.multiply(key, p256.BASE))
    algorithm = _sequence(_oid(_ECDSA_SHA256))
    # Certificates are public: this one says nothing about its owner.
    name = _sequence(_der(0x31, _sequence(_oid(_COMMON_NAME), _der(0x0C, b"LAN Save Sync"))))
    body = _sequence(
        _der(0xA0, _integer(2)),
        _integer(secrets.randbits(127) | 1),
        algorithm,
        name,
        # Never looked at, since handheld clocks can be off. Pairing decides.
        _sequence(_der(0x17, b"200101000000Z"), _der(0x18, b"99991231235959Z")),
        name,
        _sequence(_sequence(_oid(_EC_KEY), _oid(_P256)), _bits(public)),
    )
    certificate = _sequence(body, algorithm, _bits(_sign(body, key)))
    private = _sequence(
        _integer(1),
        _der(0x04, key.to_bytes(32, "big")),
        _der(0xA0, _oid(_P256)),
        _der(0xA1, _bits(public)),
    )
    return _pem("CERTIFICATE", certificate) + _pem("EC PRIVATE KEY", private)


# -- this device -----------------------------------------------------------


def _read(path: Path) -> Tuple[str, ssl.SSLContext]:
    pem = path.read_text(encoding="ascii")
    end = "-----END CERTIFICATE-----"
    certificate = ssl.PEM_cert_to_DER_cert(pem[: pem.index(end) + len(end)])
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(str(path))
    return hashlib.sha256(certificate).hexdigest(), context


class Identity:
    """This device's certificate, made the first time it is needed.

    Losing the file makes this another device for the rest, which then have to
    be paired again.
    """

    def __init__(self, path: Path):
        try:
            self.fingerprint, self.server_context = _read(path)
        except (FileNotFoundError, ValueError, ssl.SSLError):
            self._write(path)
            self.fingerprint, self.server_context = _read(path)

    @staticmethod
    def _write(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        draft = path.with_name(f".{path.name}-{secrets.token_hex(4)}.tmp")
        try:
            # Only the owner may read the key, from the moment it exists.
            handle = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(handle, "w", encoding="ascii", newline="\n") as file:
                file.write(make_certificate())
                file.flush()
                os.fsync(file.fileno())
            os.replace(draft, path)
        finally:
            draft.unlink(missing_ok=True)


# -- the others ------------------------------------------------------------


def stranger_context() -> ssl.SSLContext:
    """To look at the certificate of a device nobody has paired with yet."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context
