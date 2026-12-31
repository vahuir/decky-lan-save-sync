"""Just enough P-256 arithmetic to make a certificate and to pair.

Decky's Python has OpenSSL for TLS, but nothing that creates keys, and a plugin
cannot install packages. None of this touches the traffic: OpenSSL encrypts it.

Python integers do not run in constant time. That is fine here, where every
secret multiplied by a point is used once, except the pairing code's, which
:mod:`savesync.pake` works out before anyone else is waiting for an answer.
"""

from __future__ import annotations

import secrets
from typing import Optional, Tuple

Point = Tuple[int, int]

P = 2**256 - 2**224 + 2**192 + 2**96 - 1
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
#: How many multiples the base point has.
ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
BASE: Point = (
    0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
)


def is_on_curve(point: Point) -> bool:
    x, y = point
    return 0 <= x < P and 0 <= y < P and (y * y - x * x * x + 3 * x - B) % P == 0


def add(one: Optional[Point], other: Optional[Point]) -> Optional[Point]:
    """``None`` is the point at infinity."""
    if one is None:
        return other
    if other is None:
        return one
    if one[0] == other[0]:
        if (one[1] + other[1]) % P == 0:
            return None
        slope = 3 * (one[0] * one[0] - 1) * pow(2 * one[1], -1, P)
    else:
        slope = (other[1] - one[1]) * pow(other[0] - one[0], -1, P)
    x = (slope * slope - one[0] - other[0]) % P
    return x, (slope * (one[0] - x) - one[1]) % P


def negate(point: Optional[Point]) -> Optional[Point]:
    return None if point is None else (point[0], -point[1] % P)


def multiply(times: int, point: Optional[Point]) -> Optional[Point]:
    result = None
    while times:
        if times & 1:
            result = add(result, point)
        point = add(point, point)
        times >>= 1
    return result


def random_scalar() -> int:
    return 1 + secrets.randbelow(ORDER - 1)


def encode(point: Point) -> bytes:
    return b"\x04" + point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")


def decode(data: bytes) -> Point:
    """The point in ``data``, which may come from anyone."""
    if len(data) != 65 or data[0] != 4:
        raise ValueError("not an uncompressed P-256 point")
    point = int.from_bytes(data[1:33], "big"), int.from_bytes(data[33:], "big")
    if not is_on_curve(point):
        raise ValueError("that point is not on the curve")
    return point


def decompress(data: bytes) -> Point:
    x = int.from_bytes(data[1:], "big")
    y = pow(x * x * x - 3 * x + B, (P + 1) // 4, P)
    if y % 2 != data[0] % 2:
        y = P - y
    if not is_on_curve((x, y)):
        raise ValueError("that point is not on the curve")
    return x, y
