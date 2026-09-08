"""Minimal binary-VDF reader/writer for Steam's ``shortcuts.vdf``.

Steam stores non-Steam shortcuts in a small tagged binary format. We parse it
by hand so the plugin has no third-party dependency on the Deck, where pip
installs are awkward.

Wire format
-----------
Each entry inside a map is ``<type byte><key NUL-terminated><value>``:

===== ================================================
0x00  nested map, terminated by 0x08
0x01  string, NUL-terminated UTF-8
0x02  signed 32-bit little-endian integer
0x08  end of the current map
===== ================================================

Steam also emits 0x07 (uint64) in some files; we read it so parsing never
aborts on a shortcut written by a newer client.
"""

from __future__ import annotations

import struct
from typing import Any, BinaryIO, Dict

TYPE_MAP = 0x00
TYPE_STRING = 0x01
TYPE_INT32 = 0x02
TYPE_UINT64 = 0x07
TYPE_END = 0x08


class VdfError(ValueError):
    """Raised when a binary VDF blob is malformed."""


def _read_cstring(stream: BinaryIO) -> str:
    out = bytearray()
    while True:
        byte = stream.read(1)
        if not byte:
            raise VdfError("unexpected end of file while reading a string")
        if byte == b"\x00":
            break
        out += byte
    # Steam writes UTF-8 but older entries can carry stray bytes; never hard-fail
    # on a single bad shortcut name.
    return out.decode("utf-8", errors="replace")


def _read_map(stream: BinaryIO) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    while True:
        marker = stream.read(1)
        if not marker:
            # Tolerate a truncated trailing map rather than losing every shortcut.
            break
        kind = marker[0]
        if kind == TYPE_END:
            break
        key = _read_cstring(stream)
        if kind == TYPE_MAP:
            result[key] = _read_map(stream)
        elif kind == TYPE_STRING:
            result[key] = _read_cstring(stream)
        elif kind == TYPE_INT32:
            raw = stream.read(4)
            if len(raw) != 4:
                raise VdfError("truncated int32 value")
            result[key] = struct.unpack("<i", raw)[0]
        elif kind == TYPE_UINT64:
            raw = stream.read(8)
            if len(raw) != 8:
                raise VdfError("truncated uint64 value")
            result[key] = struct.unpack("<Q", raw)[0]
        else:
            raise VdfError(f"unsupported VDF type byte 0x{kind:02x} for key {key!r}")
    return result


def load_binary(path) -> Dict[str, Any]:
    """Parse a binary VDF file into nested dicts."""
    with open(path, "rb") as handle:
        return _read_map(handle)


def loads_binary(data: bytes) -> Dict[str, Any]:
    import io

    return _read_map(io.BytesIO(data))


def load_text(path) -> Dict[str, Any]:
    """Parse a text-format VDF (``libraryfolders.vdf``, ``loginusers.vdf``).

    Only the subset Steam actually writes is supported: quoted keys, quoted
    values, ``{}`` blocks and ``//`` comments.
    """
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return loads_text(handle.read())


def loads_text(text: str) -> Dict[str, Any]:
    root: Dict[str, Any] = {}
    stack = [root]
    pending_key = None

    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index)
            index = length if newline == -1 else newline + 1
            continue
        if char == "{":
            if pending_key is None:
                raise VdfError("'{' without a preceding key")
            child: Dict[str, Any] = {}
            stack[-1][pending_key] = child
            stack.append(child)
            pending_key = None
            index += 1
            continue
        if char == "}":
            if len(stack) == 1:
                raise VdfError("unbalanced '}'")
            stack.pop()
            index += 1
            continue
        if char == '"':
            end = index + 1
            token = []
            while end < length:
                if text[end] == "\\" and end + 1 < length:
                    token.append(text[end + 1])
                    end += 2
                    continue
                if text[end] == '"':
                    break
                token.append(text[end])
                end += 1
            value = "".join(token)
            index = end + 1
            if pending_key is None:
                pending_key = value
            else:
                stack[-1][pending_key] = value
                pending_key = None
            continue
        # Unquoted bare token.
        end = index
        while end < length and text[end] not in ' \t\r\n"{}':
            end += 1
        value = text[index:end]
        index = end
        if pending_key is None:
            pending_key = value
        else:
            stack[-1][pending_key] = value
            pending_key = None

    return root
