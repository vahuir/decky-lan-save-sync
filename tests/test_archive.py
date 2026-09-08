"""Tests for archive packing and safe extraction."""

import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import archive, manifest  # noqa: E402


def write(root: Path, relpath: str, content: str) -> Path:
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return target


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_pack_and_apply_round_trip(self):
        src = self.root / "src"
        dst = self.root / "dst"
        write(src, "save.dat", "progress")
        write(src, "profiles/slot1.sav", "slot one")

        bundle = archive.pack_directory(src, self.root / "bundle.tar.gz")
        result = archive.apply_archive(bundle, dst)

        self.assertEqual(result.written, 2)
        self.assertEqual((dst / "save.dat").read_text(), "progress")
        self.assertEqual((dst / "profiles/slot1.sav").read_text(), "slot one")
        self.assertEqual(
            manifest.build_manifest(src).digest,
            manifest.build_manifest(dst).digest,
        )

    def test_apply_removes_extraneous_files(self):
        src = self.root / "src"
        dst = self.root / "dst"
        write(src, "keep.dat", "v2")
        write(dst, "keep.dat", "v1")
        write(dst, "stale.dat", "old slot")

        bundle = archive.pack_directory(src, self.root / "b.tar.gz")
        result = archive.apply_archive(bundle, dst, delete_extraneous=True)

        self.assertEqual(result.deleted, 1)
        self.assertFalse((dst / "stale.dat").exists())
        self.assertEqual((dst / "keep.dat").read_text(), "v2")

    def test_apply_can_preserve_extraneous_files(self):
        src = self.root / "src"
        dst = self.root / "dst"
        write(src, "keep.dat", "v2")
        write(dst, "stale.dat", "old")
        bundle = archive.pack_directory(src, self.root / "b.tar.gz")
        archive.apply_archive(bundle, dst, delete_extraneous=False)
        self.assertTrue((dst / "stale.dat").exists())

    def test_backup_created_and_pruned(self):
        src = self.root / "src"
        write(src, "save.dat", "x")
        backups = self.root / "backups"
        for _ in range(4):
            archive.backup_directory(src, backups, "balatro", keep=2)
        remaining = archive.list_backups(backups, "balatro")
        self.assertLessEqual(len(remaining), 2)

    def test_backup_of_empty_dir_is_noop(self):
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(archive.backup_directory(empty, self.root / "b", "x"), "")


class SafetyTests(unittest.TestCase):
    """Archives come from the network; extraction must never escape the target."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _build_evil(self, name: str, *, kind: str = "file") -> Path:
        path = self.root / "evil.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            if kind == "file":
                data = b"pwned"
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            elif kind == "symlink":
                info = tarfile.TarInfo(name)
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)
        return path

    def test_rejects_parent_traversal(self):
        bundle = self._build_evil("../../escaped.txt")
        with self.assertRaises(archive.UnsafeArchiveError):
            archive.apply_archive(bundle, self.root / "dst")
        self.assertFalse((self.root.parent / "escaped.txt").exists())

    def test_rejects_absolute_path(self):
        bundle = self._build_evil("/tmp/savesync-escaped.txt")
        with self.assertRaises(archive.UnsafeArchiveError):
            archive.apply_archive(bundle, self.root / "dst")

    def test_rejects_symlink_member(self):
        bundle = self._build_evil("link.dat", kind="symlink")
        with self.assertRaises(archive.UnsafeArchiveError):
            archive.apply_archive(bundle, self.root / "dst")

    def test_live_save_untouched_when_archive_rejected(self):
        dst = self.root / "dst"
        write(dst, "save.dat", "precious")
        bundle = self._build_evil("../../escaped.txt")
        with self.assertRaises(archive.UnsafeArchiveError):
            archive.apply_archive(bundle, dst)
        self.assertEqual((dst / "save.dat").read_text(), "precious")

    def test_incomplete_archive_rejected_against_expected_manifest(self):
        src = self.root / "src"
        write(src, "a.dat", "one")
        write(src, "b.dat", "two")
        expected = manifest.build_manifest(src)
        partial = archive.pack_directory(
            src, self.root / "partial.tar.gz", only_paths=["a.dat"]
        )
        with self.assertRaises(archive.UnsafeArchiveError):
            archive.apply_archive(partial, self.root / "dst", expected=expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
