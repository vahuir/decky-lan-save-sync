"""Read Steam's local app metadata, to learn which games have Steam Cloud.

The client caches everything it knows about an app under ``appcache``. Two
fields matter here:

* ``common/category/category_23`` - the store's "Steam Cloud" feature flag.
* ``ufs/quota`` and ``ufs/maxnumfiles`` - the cloud storage Valve allots the
  game. Without both, the client has nowhere to upload to.

Nothing here touches the network, and nothing is ever written.

On-disk formats
---------------
**Single file** (``appcache/appinfo.vdf``, magic ``0x07564427`` to ``29``)::

    u32 magic, u32 universe, [i64 string table offset, 0x29 only]
    repeated until app id 0:
      u32 app id, u32 size of everything after this field, <size bytes>:
        u32 state, u32 last updated, u64 token, 20s sha1, u32 change number,
        [20s sha1 of the data, 0x28 and later], binary KeyValues

**Sharded** (``appcache/appinfo/appinfo_00.vdf`` to ``ff``, magic
``0x0756442A``), used by clients from late 2026. Undocumented; worked out from
the files of a live install::

    11 x u32: magic, universe, shard, shard count, app count, index size,
              string count, string table size, data size, 2 x checksum
    index:    per app, 78 fixed bytes starting with
              u32 app id, u32 data offset, u32 data size, u32 state
              and ending with two NUL-terminated strings (normally empty)
    strings:  NUL-terminated key names
    data:     per app, 20s sha1 then binary KeyValues

From ``0x29`` on, KeyValues keys are u32 indices into the string table.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

MAGIC_V27 = 0x07564427
MAGIC_V28 = 0x07564428
MAGIC_V29 = 0x07564429
MAGIC_SHARDED = 0x0756442A

_SHA1_SIZE = 20
_SHARD_HEADER = struct.Struct("<11I")
_SHARD_RECORD = struct.Struct("<4I")
_SHARD_RECORD_FIXED = 78

#: Everything a truncated, half-written or unfamiliar file can raise.
_PARSE_ERRORS = (OSError, ValueError, IndexError, struct.error, RecursionError)


class AppInfoError(ValueError):
    """Raised when an appinfo file does not have the layout we know."""


@dataclass
class AppInfo:
    """The few facts about a Steam app that decide whether we sync it."""

    app_id: int
    name: str = ""
    #: Lower-cased: "game", "tool", "dlc", "application"...
    app_type: str = ""
    has_cloud: bool = True
    #: The developer ships a Linux build, which runs without a Proton prefix.
    has_linux_build: bool = False


# --------------------------------------------------------------------------
# Binary KeyValues
# --------------------------------------------------------------------------


def _cstring(data: bytes, pos: int) -> Tuple[str, int]:
    end = data.index(0, pos)
    return data[pos:end].decode("utf-8", errors="replace"), end + 1


def _read_keyvalues(
    data: bytes, pos: int, strings: Optional[List[str]]
) -> Tuple[Dict[str, Any], int]:
    result: Dict[str, Any] = {}
    while True:
        kind = data[pos]
        pos += 1
        if kind == 0x08:
            return result, pos

        if strings is None:
            key, pos = _cstring(data, pos)
        else:
            key = strings[struct.unpack_from("<I", data, pos)[0]]
            pos += 4

        value: Any
        if kind == 0x00:
            value, pos = _read_keyvalues(data, pos, strings)
        elif kind == 0x01:
            value, pos = _cstring(data, pos)
        elif kind == 0x02:
            value = struct.unpack_from("<i", data, pos)[0]
            pos += 4
        elif kind == 0x03:
            value = struct.unpack_from("<f", data, pos)[0]
            pos += 4
        elif kind == 0x07:
            value = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        else:
            raise AppInfoError(f"unsupported value type 0x{kind:02x} for {key!r}")
        result[key] = value


# --------------------------------------------------------------------------
# Interpretation
# --------------------------------------------------------------------------


def _block(parent: Dict[str, Any], key: str) -> Dict[str, Any]:
    value = parent.get(key)
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> int:
    # Quotas too big for an int32 are stored as strings.
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def supports_cloud(tree: Dict[str, Any]) -> bool:
    """Whether Steam Cloud may already be handling this game's files.

    Some games have cloud storage without advertising it on the store page, so
    a quota counts too. That errs towards leaving a game alone: two systems
    writing the same save is worse than one we failed to pick up.
    """
    if _number(_block(_block(tree, "common"), "category").get("category_23")):
        return True
    ufs = _block(tree, "ufs")
    return _number(ufs.get("quota")) > 0 and _number(ufs.get("maxnumfiles")) > 0


def _interpret(app_id: int, root: Dict[str, Any]) -> Optional[AppInfo]:
    tree = _block(root, "appinfo") or root
    if _number(tree.get("appid", app_id)) != app_id:
        raise AppInfoError(f"record for app {app_id} describes {tree.get('appid')}")
    common = _block(tree, "common")
    if not common:
        # A stub: Steam knows the id but not (or not yet) what it is, so we
        # cannot claim that it lacks cloud saves.
        return None
    return AppInfo(
        app_id=app_id,
        name=str(common.get("name") or "").strip(),
        app_type=str(common.get("type") or "").strip().lower(),
        has_cloud=supports_cloud(tree),
        has_linux_build="linux" in str(common.get("oslist") or "").lower().split(","),
    )


# --------------------------------------------------------------------------
# Containers
# --------------------------------------------------------------------------


def _read_strings(data: bytes, pos: int, count: int) -> List[str]:
    strings: List[str] = []
    for _ in range(count):
        value, pos = _cstring(data, pos)
        strings.append(value)
    return strings


def parse_single(data: bytes, wanted: Set[int]) -> Dict[int, AppInfo]:
    """Parse the pre-sharding ``appinfo.vdf``."""
    magic = struct.unpack_from("<I", data, 0)[0]
    if magic not in (MAGIC_V27, MAGIC_V28, MAGIC_V29):
        raise AppInfoError(f"unknown appinfo format 0x{magic:08x}")

    pos = 8
    strings: Optional[List[str]] = None
    if magic == MAGIC_V29:
        table = struct.unpack_from("<q", data, pos)[0]
        pos += 8
        count = struct.unpack_from("<I", data, table)[0]
        strings = _read_strings(data, table + 4, count)

    # state, last updated, token, sha1, change number
    preamble = 4 + 4 + 8 + _SHA1_SIZE + 4
    if magic != MAGIC_V27:
        preamble += _SHA1_SIZE

    found: Dict[int, AppInfo] = {}
    while True:
        app_id = struct.unpack_from("<I", data, pos)[0]
        if app_id == 0:
            return found
        size = struct.unpack_from("<I", data, pos + 4)[0]
        pos += 8
        if app_id in wanted:
            tree, _ = _read_keyvalues(data, pos + preamble, strings)
            info = _interpret(app_id, tree)
            if info is not None:
                found[app_id] = info
        pos += size


def parse_shard(data: bytes, wanted: Set[int]) -> Dict[int, AppInfo]:
    """Parse one ``appinfo_XX.vdf`` shard."""
    header = _SHARD_HEADER.unpack_from(data, 0)
    magic, app_count, index_size = header[0], header[4], header[5]
    string_count, strings_size, data_size = header[6], header[7], header[8]
    if magic != MAGIC_SHARDED:
        raise AppInfoError(f"unknown appinfo format 0x{magic:08x}")

    index_end = _SHARD_HEADER.size + index_size
    data_start = index_end + strings_size
    if data_start + data_size != len(data):
        raise AppInfoError("shard sections do not add up to the file size")

    records: List[Tuple[int, int]] = []
    pos = _SHARD_HEADER.size
    for _ in range(app_count):
        app_id, offset, size, _state = _SHARD_RECORD.unpack_from(data, pos)
        if offset + size > data_size:
            raise AppInfoError(f"record for app {app_id} points outside the shard")
        if app_id in wanted:
            records.append((app_id, data_start + offset + _SHA1_SIZE))
        pos += _SHARD_RECORD_FIXED
        for _ in range(2):
            pos = data.index(0, pos) + 1
    if pos != index_end:
        raise AppInfoError("shard index has an unexpected layout")

    if not records:
        return {}

    strings = _read_strings(data, index_end, string_count)
    found: Dict[int, AppInfo] = {}
    for app_id, start in records:
        tree, _ = _read_keyvalues(data, start, strings)
        info = _interpret(app_id, tree)
        if info is not None:
            found[app_id] = info
    return found


class AppInfoReader:
    """Looks apps up in Steam's cache, re-reading it only when it changes.

    An app missing from the result is one we know nothing about. Callers must
    treat that as "unknown", never as "has no cloud saves".
    """

    def __init__(self, logger: Optional[Callable[[str], None]] = None):
        self._logger = logger
        self._signature: Optional[tuple] = None
        self._asked: Set[int] = set()
        self._found: Dict[int, AppInfo] = {}

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(message)

    @staticmethod
    def _sources(steam_root: Path) -> Tuple[List[Path], Path]:
        appcache = Path(steam_root) / "appcache"
        return sorted((appcache / "appinfo").glob("appinfo_*.vdf")), appcache / "appinfo.vdf"

    def lookup(self, steam_root: Path, app_ids: Iterable[int]) -> Dict[int, AppInfo]:
        wanted = set(app_ids)
        if not wanted:
            return {}

        shards, single = self._sources(steam_root)
        stats = []
        for path in [*shards, single]:
            try:
                stat = path.stat()
            except OSError:
                continue
            stats.append((str(path), stat.st_mtime_ns, stat.st_size))
        signature = tuple(stats)

        if signature != self._signature or not wanted <= self._asked:
            self._found = self._read(shards, single, wanted)
            self._asked = wanted
            self._signature = signature
        return {app_id: self._found[app_id] for app_id in wanted if app_id in self._found}

    def _read(self, shards: List[Path], single: Path, wanted: Set[int]) -> Dict[int, AppInfo]:
        found: Dict[int, AppInfo] = {}
        for path in shards:
            try:
                found.update(parse_shard(path.read_bytes(), wanted - found.keys()))
            except _PARSE_ERRORS as exc:
                # Costs us the games in this shard, not the rest of them.
                self._log(f"could not read {path.name}: {exc}")

        # A client that moved to shards may leave the old file behind, going
        # stale, so it is only used where there are no shards at all.
        if not shards and single.is_file():
            try:
                found.update(parse_single(single.read_bytes(), wanted))
            except _PARSE_ERRORS as exc:
                self._log(f"could not read {single.name}: {exc}")
        return found
