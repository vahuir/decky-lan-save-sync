"""File manifests and three-way conflict detection.

A manifest is a hash of every file in a save folder. Comparing the local
manifest, the remote manifest and the manifest recorded at the *last successful
sync* (the common ancestor) tells us whether we can safely fast-forward one
side, or whether both changed and the user has to choose - exactly the choice
Steam Cloud puts in front of you when a save conflicts.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .rules import is_left_out
from .util import sha256_file

#: Never sync these - they are caches, lock files or editor noise.
DEFAULT_EXCLUDES = (
    "*.tmp", "*.temp", "*.log", "*.bak~", "*.crdownload", "*.part",
    "Thumbs.db", "desktop.ini", ".DS_Store", "*.lock", "*.pid",
    "**/cache/**", "**/Cache/**", "**/logs/**", "**/Logs/**",
    "**/crashes/**", "**/CrashDumps/**", "**/GPUCache/**", "**/ShaderCache/**",
)

# Sync states.
IN_SYNC = "in_sync"
UPLOAD = "upload"
DOWNLOAD = "download"
CONFLICT = "conflict"
LOCAL_ONLY = "local_only"
REMOTE_ONLY = "remote_only"
EMPTY = "empty"


@dataclass
class FileEntry:
    size: int
    mtime: float
    sha256: str

    def to_dict(self) -> Dict[str, object]:
        return {"size": self.size, "mtime": self.mtime, "sha256": self.sha256}

    @classmethod
    def from_dict(cls, data: Dict) -> "FileEntry":
        return cls(
            size=int(data.get("size", 0)),
            mtime=float(data.get("mtime", 0.0)),
            sha256=str(data.get("sha256", "")),
        )


def digest_of(hashes: Dict[str, str]) -> str:
    """Identifies a version of a save by the hash of each of its files."""
    hasher = hashlib.sha256()
    for relpath in sorted(hashes):
        hasher.update(relpath.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(hashes[relpath].encode("ascii"))
        hasher.update(b"\x00")
    return hasher.hexdigest()


@dataclass
class Manifest:
    """The content of one save folder at a point in time."""

    files: Dict[str, FileEntry] = field(default_factory=dict)
    root: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.files

    @property
    def file_count(self) -> int:
        return len(self.files)

    @property
    def total_size(self) -> int:
        return sum(entry.size for entry in self.files.values())

    @property
    def newest_mtime(self) -> float:
        return max((entry.mtime for entry in self.files.values()), default=0.0)

    @property
    def digest(self) -> str:
        """Content hash of the whole folder.

        Deliberately excludes mtimes: copying a save across devices changes
        timestamps, and that must not read as a modification.
        """
        return digest_of(self.hashes)

    @property
    def hashes(self) -> Dict[str, str]:
        return {path: entry.sha256 for path, entry in self.files.items()}

    def without(self, rules: Tuple[str, ...]) -> "Manifest":
        """This manifest minus the files the given sync rules leave out."""
        if not rules:
            return self
        kept = {p: e for p, e in self.files.items() if not is_left_out(p, rules)}
        return Manifest(files=kept, root=self.root)

    def to_dict(self) -> Dict[str, object]:
        return {
            "files": {path: entry.to_dict() for path, entry in self.files.items()},
            "digest": self.digest,
            "file_count": self.file_count,
            "total_size": self.total_size,
            "newest_mtime": self.newest_mtime,
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "Manifest":
        files = {
            str(path): FileEntry.from_dict(entry)
            for path, entry in (data.get("files") or {}).items()
        }
        return cls(files=files, root=str(data.get("root", "")))


def is_excluded(relpath: str, excludes: Tuple[str, ...]) -> bool:
    normalised = relpath.replace(os.sep, "/")
    name = normalised.rsplit("/", 1)[-1]
    for pattern in excludes:
        if fnmatch.fnmatch(normalised, pattern) or fnmatch.fnmatch(name, pattern):
            return True
        # Match a directory segment anywhere in the path for "**/cache/**".
        if pattern.startswith("**/") and pattern.endswith("/**"):
            segment = pattern[3:-3].lower()
            if segment in [part.lower() for part in normalised.split("/")[:-1]]:
                return True
    return False


def build_manifest(
    root: Path,
    excludes: Tuple[str, ...] = DEFAULT_EXCLUDES,
    max_files: int = 50000,
    rules: Tuple[str, ...] = (),
) -> Manifest:
    """Hash every file under ``root``."""
    manifest = Manifest(root=str(root))
    if not root or not Path(root).is_dir():
        return manifest

    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            try:
                relpath = str(full.relative_to(root)).replace(os.sep, "/")
            except ValueError:
                continue
            if is_excluded(relpath, excludes) or is_left_out(relpath, rules):
                continue
            try:
                stat = full.stat()
                if not full.is_file() or full.is_symlink():
                    continue
                manifest.files[relpath] = FileEntry(
                    size=stat.st_size,
                    mtime=stat.st_mtime,
                    sha256=sha256_file(full),
                )
            except OSError:
                # Unreadable file: skip it rather than aborting the manifest.
                continue
            if len(manifest.files) >= max_files:
                return manifest
    return manifest


@dataclass
class Diff:
    added: List[str] = field(default_factory=list)
    removed: List[str] = field(default_factory=list)
    modified: List[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.modified)

    def to_dict(self) -> Dict[str, object]:
        return {
            "added": self.added,
            "removed": self.removed,
            "modified": self.modified,
            "total": len(self.added) + len(self.removed) + len(self.modified),
        }


def diff_manifests(source: Manifest, target: Manifest) -> Diff:
    """What would change in ``target`` if ``source`` were applied to it."""
    result = Diff()
    for path, entry in source.files.items():
        other = target.files.get(path)
        if other is None:
            result.added.append(path)
        elif other.sha256 != entry.sha256:
            result.modified.append(path)
    for path in target.files:
        if path not in source.files:
            result.removed.append(path)
    result.added.sort()
    result.removed.sort()
    result.modified.sort()
    return result


@dataclass
class SyncDecision:
    state: str
    reason: str
    local_digest: str = ""
    remote_digest: str = ""
    ancestor_digest: str = ""
    local_newest: float = 0.0
    remote_newest: float = 0.0
    local_files: int = 0
    remote_files: int = 0
    local_size: int = 0
    remote_size: int = 0

    @property
    def needs_user_choice(self) -> bool:
        return self.state == CONFLICT

    @property
    def newer_side(self) -> str:
        if self.local_newest > self.remote_newest:
            return "local"
        if self.remote_newest > self.local_newest:
            return "remote"
        return "equal"

    def to_dict(self) -> Dict[str, object]:
        payload = {
            "state": self.state,
            "reason": self.reason,
            "local_digest": self.local_digest,
            "remote_digest": self.remote_digest,
            "ancestor_digest": self.ancestor_digest,
            "local_newest": self.local_newest,
            "remote_newest": self.remote_newest,
            "local_files": self.local_files,
            "remote_files": self.remote_files,
            "local_size": self.local_size,
            "remote_size": self.remote_size,
            "newer_side": self.newer_side,
            "needs_user_choice": self.needs_user_choice,
        }
        return payload


def decide(
    local: Manifest,
    remote: Manifest,
    ancestor_digest: Optional[str] = None,
) -> SyncDecision:
    """Decide what to do with a game, given both sides and the last sync point."""
    local_digest = local.digest
    remote_digest = remote.digest

    decision = SyncDecision(
        state=IN_SYNC,
        reason="",
        local_digest=local_digest,
        remote_digest=remote_digest,
        ancestor_digest=ancestor_digest or "",
        local_newest=local.newest_mtime,
        remote_newest=remote.newest_mtime,
        local_files=local.file_count,
        remote_files=remote.file_count,
        local_size=local.total_size,
        remote_size=remote.total_size,
    )

    if local.is_empty and remote.is_empty:
        decision.state = EMPTY
        decision.reason = "No save data on either device."
        return decision

    if local_digest == remote_digest:
        decision.state = IN_SYNC
        decision.reason = "Both devices have identical save data."
        return decision

    if local.is_empty:
        decision.state = REMOTE_ONLY
        decision.reason = "Save data exists only on the remote device."
        return decision

    if remote.is_empty:
        decision.state = LOCAL_ONLY
        decision.reason = "Save data exists only on this device."
        return decision

    if not ancestor_digest:
        # Never synced before: we have no common ancestor, so we cannot prove
        # one side is a strict descendant of the other. Ask, like Steam does.
        decision.state = CONFLICT
        decision.reason = (
            "These devices have not synced this game before and both have save data."
        )
        return decision

    local_changed = local_digest != ancestor_digest
    remote_changed = remote_digest != ancestor_digest

    if local_changed and remote_changed:
        decision.state = CONFLICT
        decision.reason = "Both devices changed this save since the last sync."
    elif local_changed:
        decision.state = UPLOAD
        decision.reason = "This device has newer save data."
    elif remote_changed:
        decision.state = DOWNLOAD
        decision.reason = "The remote device has newer save data."
    else:
        decision.state = IN_SYNC
        decision.reason = "Both devices match the last sync."
    return decision
