"""Packing, backing up and safely applying save archives.

Archives arrive over the network from a paired peer, so extraction is treated as
untrusted input: every member is validated against path traversal, symlinks and
device files before anything is written.

Every apply is preceded by a backup of the current save folder. If a sync ever
goes wrong, the previous state is still on disk.
"""

from __future__ import annotations

import os
import shutil
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional

from .manifest import DEFAULT_EXCLUDES, Manifest, build_manifest, is_excluded
from .rules import Rules, is_left_out

ARCHIVE_SUFFIX = ".tar.gz"


class UnsafeArchiveError(Exception):
    """Raised when an archive member would escape the destination directory."""


@dataclass
class ApplyResult:
    written: int = 0
    deleted: int = 0
    backup_path: str = ""
    bytes_written: int = 0


def pack_directory(
    root: Path,
    destination: Path,
    only_paths: Optional[Iterable[str]] = None,
    excludes=DEFAULT_EXCLUDES,
    rules: Rules = (),
) -> Path:
    """Create a .tar.gz of ``root``, optionally limited to ``only_paths``."""
    root = Path(root)
    destination.parent.mkdir(parents=True, exist_ok=True)

    if only_paths is not None:
        wanted = set(only_paths)
    else:
        wanted = set(build_manifest(root, excludes=excludes, rules=rules).files)

    with tarfile.open(destination, "w:gz", compresslevel=6) as tar:
        for relpath in sorted(wanted):
            full = root / relpath
            if not full.is_file() or full.is_symlink():
                continue
            info = tar.gettarinfo(str(full), arcname=relpath)
            # Normalise ownership so archives are reproducible across devices.
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with open(full, "rb") as handle:
                tar.addfile(info, handle)
    return destination


def _is_within(base: Path, target: Path) -> bool:
    try:
        target.relative_to(base)
        return True
    except ValueError:
        return False


def _safe_members(tar: tarfile.TarFile, dest: Path) -> List[tarfile.TarInfo]:
    """Reject anything that is not a plain file landing inside ``dest``."""
    safe: List[tarfile.TarInfo] = []
    dest = dest.resolve()
    for member in tar.getmembers():
        name = member.name.replace("\\", "/")
        if name.startswith("/") or ".." in Path(name).parts:
            raise UnsafeArchiveError(f"archive member escapes destination: {member.name!r}")
        if member.issym() or member.islnk():
            raise UnsafeArchiveError(f"archive contains a link: {member.name!r}")
        if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
            raise UnsafeArchiveError(f"archive contains a device node: {member.name!r}")
        if not (member.isfile() or member.isdir()):
            continue
        resolved = (dest / name).resolve()
        if not _is_within(dest, resolved) and resolved != dest:
            raise UnsafeArchiveError(f"archive member escapes destination: {member.name!r}")
        safe.append(member)
    return safe


def backup_directory(
    root: Path, backup_root: Path, label: str, keep: int = 10, rules: Rules = ()
) -> str:
    """Snapshot ``root`` before it is modified. Returns the archive path.

    Files left out by ``rules`` are not in the snapshot: a sync using the same
    rules never touches them.
    """
    root = Path(root)
    if not root.is_dir():
        return ""

    manifest = build_manifest(root, rules=rules)
    if manifest.is_empty:
        return ""

    backup_dir = Path(backup_root) / label
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    destination = backup_dir / f"{stamp}{ARCHIVE_SUFFIX}"
    copy = 2
    while destination.exists():  # Two changes within a second.
        destination = backup_dir / f"{stamp}_{copy}{ARCHIVE_SUFFIX}"
        copy += 1
    pack_directory(root, destination, rules=rules)
    prune_backups(backup_dir, keep=keep)
    return str(destination)


def prune_backups(backup_dir: Path, keep: int = 10) -> int:
    """Keep only the ``keep`` newest backups. Returns how many were removed."""
    try:
        archives = sorted(
            (p for p in backup_dir.glob(f"*{ARCHIVE_SUFFIX}") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return 0

    removed = 0
    for stale in archives[keep:]:
        try:
            stale.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def list_backups(backup_root: Path, label: str) -> List[dict]:
    backup_dir = Path(backup_root) / label
    if not backup_dir.is_dir():
        return []
    entries = []
    for archive in sorted(backup_dir.glob(f"*{ARCHIVE_SUFFIX}"), reverse=True):
        try:
            stat = archive.stat()
        except OSError:
            continue
        entries.append(
            {
                "path": str(archive),
                "name": archive.name,
                "size": stat.st_size,
                "created": stat.st_mtime,
            }
        )
    return entries


def restore_backup(
    archive: Path, root: Path, backup_root: Path, label: str, keep: int = 10, rules: Rules = ()
) -> ApplyResult:
    """Put one of our own snapshots back, saving what is there now first."""
    # Pruned only afterwards, or it could take the very snapshot we want.
    saved = backup_directory(root, backup_root, label, keep=sys.maxsize)
    result = apply_archive(archive, root, True, rules=rules, restoring=True)
    if saved:
        prune_backups(Path(saved).parent, keep=keep)
    return result


def apply_archive(
    archive_path: Path,
    target_root: Path,
    delete_extraneous: bool = True,
    expected: Optional[Manifest] = None,
    rules: Rules = (),
    restoring: bool = False,
) -> ApplyResult:
    """Extract an archive over ``target_root``.

    Written atomically-ish: files are unpacked to a staging directory first, so a
    corrupt or malicious archive is rejected before the live save is touched.

    Files that never take part in a sync - those matching ``rules`` or
    :data:`DEFAULT_EXCLUDES` - are neither overwritten nor deleted. They are
    missing from the archive because they were left out, not because the other
    device deleted them, and they are not in our backup either.

    ``restoring`` one of our own backups does write everything it holds, since
    the user may want back a file from before they left it out.
    """
    target_root = Path(target_root)
    target_root.mkdir(parents=True, exist_ok=True)
    result = ApplyResult()

    staging = Path(tempfile.mkdtemp(prefix="savesync-apply-", dir=str(target_root.parent)))
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            members = _safe_members(tar, staging)
            for member in members:
                _extract_member(tar, member, staging)

        incoming: List[str] = []
        for dirpath, _dirnames, filenames in os.walk(staging):
            for filename in filenames:
                full = Path(dirpath) / filename
                incoming.append(str(full.relative_to(staging)).replace(os.sep, "/"))

        if expected is not None:
            missing = set(expected.files) - set(incoming)
            if missing:
                raise UnsafeArchiveError(
                    f"archive is missing {len(missing)} expected file(s); refusing to apply"
                )

        if rules and not restoring:
            incoming = [path for path in incoming if not is_left_out(path, rules)]

        for relpath in incoming:
            source = staging / relpath
            destination = target_root / relpath
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
            result.written += 1
            try:
                result.bytes_written += destination.stat().st_size
            except OSError:
                pass

        if delete_extraneous:
            keep = set(incoming)
            for dirpath, _dirnames, filenames in os.walk(target_root):
                for filename in filenames:
                    full = Path(dirpath) / filename
                    relpath = str(full.relative_to(target_root)).replace(os.sep, "/")
                    if is_excluded(relpath, DEFAULT_EXCLUDES) or is_left_out(relpath, rules):
                        continue
                    if relpath not in keep:
                        try:
                            full.unlink()
                            result.deleted += 1
                        except OSError:
                            continue
            _prune_empty_dirs(target_root)

        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _extract_member(tar: tarfile.TarFile, member: tarfile.TarInfo, staging: Path) -> None:
    """Extract one member, using tarfile's own "data" filter where available.

    Python 3.12+ can reject traversal, links and device nodes itself. We keep
    :func:`_safe_members` regardless - it runs before anything is written and
    covers the older interpreters that ship on some distros.
    """
    try:
        tar.extract(member, path=str(staging), set_attrs=False, filter="data")
    except TypeError:
        # Interpreter predates the extraction filters.
        tar.extract(member, path=str(staging), set_attrs=False)


def _prune_empty_dirs(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        if Path(dirpath) == root:
            continue
        if not dirnames and not filenames:
            try:
                Path(dirpath).rmdir()
            except OSError:
                continue
