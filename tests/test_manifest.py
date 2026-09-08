"""Tests for manifest building and conflict detection."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import manifest as m  # noqa: E402


def write(root: Path, relpath: str, content: str) -> Path:
    target = root / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return target


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_digest_ignores_mtime(self):
        a = self.root / "a"
        b = self.root / "b"
        write(a, "save.dat", "hello")
        write(b, "save.dat", "hello")
        os.utime(b / "save.dat", (1, 1))

        ma = m.build_manifest(a)
        mb = m.build_manifest(b)
        self.assertEqual(ma.digest, mb.digest, "identical content must hash equal")
        self.assertNotEqual(ma.newest_mtime, mb.newest_mtime)

    def test_digest_changes_with_content(self):
        a = self.root / "a"
        write(a, "save.dat", "hello")
        before = m.build_manifest(a).digest
        write(a, "save.dat", "goodbye")
        self.assertNotEqual(before, m.build_manifest(a).digest)

    def test_excludes_cache_and_logs(self):
        a = self.root / "a"
        write(a, "save.dat", "x")
        write(a, "cache/blob.bin", "junk")
        write(a, "game.log", "junk")
        write(a, "Thumbs.db", "junk")
        built = m.build_manifest(a)
        self.assertEqual(set(built.files), {"save.dat"})

    def test_nested_paths_use_forward_slashes(self):
        a = self.root / "a"
        write(a, "profiles/slot1/save.dat", "x")
        built = m.build_manifest(a)
        self.assertIn("profiles/slot1/save.dat", built.files)

    def test_missing_dir_is_empty_manifest(self):
        built = m.build_manifest(self.root / "nope")
        self.assertTrue(built.is_empty)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.local = self.root / "local"
        self.remote = self.root / "remote"
        self.local.mkdir()
        self.remote.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _decide(self, ancestor=None):
        return m.decide(
            m.build_manifest(self.local),
            m.build_manifest(self.remote),
            ancestor,
        )

    def test_both_empty(self):
        self.assertEqual(self._decide().state, m.EMPTY)

    def test_identical_is_in_sync(self):
        write(self.local, "s.dat", "same")
        write(self.remote, "s.dat", "same")
        self.assertEqual(self._decide().state, m.IN_SYNC)

    def test_local_only(self):
        write(self.local, "s.dat", "x")
        self.assertEqual(self._decide().state, m.LOCAL_ONLY)

    def test_remote_only(self):
        write(self.remote, "s.dat", "x")
        self.assertEqual(self._decide().state, m.REMOTE_ONLY)

    def test_first_link_with_both_populated_is_conflict(self):
        write(self.local, "s.dat", "one")
        write(self.remote, "s.dat", "two")
        self.assertEqual(self._decide(ancestor=None).state, m.CONFLICT)

    def test_fast_forward_upload(self):
        write(self.local, "s.dat", "base")
        write(self.remote, "s.dat", "base")
        ancestor = m.build_manifest(self.remote).digest
        write(self.local, "s.dat", "played more")
        decision = self._decide(ancestor=ancestor)
        self.assertEqual(decision.state, m.UPLOAD)
        self.assertFalse(decision.needs_user_choice)

    def test_fast_forward_download(self):
        write(self.local, "s.dat", "base")
        write(self.remote, "s.dat", "base")
        ancestor = m.build_manifest(self.local).digest
        write(self.remote, "s.dat", "played on pc")
        self.assertEqual(self._decide(ancestor=ancestor).state, m.DOWNLOAD)

    def test_both_changed_is_conflict(self):
        write(self.local, "s.dat", "base")
        write(self.remote, "s.dat", "base")
        ancestor = m.build_manifest(self.local).digest
        write(self.local, "s.dat", "deck progress")
        write(self.remote, "s.dat", "pc progress")
        decision = self._decide(ancestor=ancestor)
        self.assertEqual(decision.state, m.CONFLICT)
        self.assertTrue(decision.needs_user_choice)

    def test_newer_side_reported_for_conflict(self):
        write(self.local, "s.dat", "deck")
        write(self.remote, "s.dat", "pc")
        os.utime(self.local / "s.dat", (1000, 1000))
        os.utime(self.remote / "s.dat", (2000, 2000))
        self.assertEqual(self._decide().newer_side, "remote")


class DiffTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_diff_classifies_changes(self):
        a, b = self.root / "a", self.root / "b"
        write(a, "keep.dat", "same")
        write(a, "new.dat", "added")
        write(a, "changed.dat", "v2")
        write(b, "keep.dat", "same")
        write(b, "changed.dat", "v1")
        write(b, "gone.dat", "removed")

        diff = m.diff_manifests(m.build_manifest(a), m.build_manifest(b))
        self.assertEqual(diff.added, ["new.dat"])
        self.assertEqual(diff.modified, ["changed.dat"])
        self.assertEqual(diff.removed, ["gone.dat"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
