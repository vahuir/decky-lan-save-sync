"""Rules that leave files out of a sync, and what applying them must preserve."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import archive, rules  # noqa: E402
from savesync.manifest import build_manifest  # noqa: E402
from savesync.paths import is_too_broad  # noqa: E402


class MatchingTests(unittest.TestCase):
    def check(self, rule, matching, others=()):
        for path in matching:
            self.assertTrue(rules.is_left_out(path, (rule,)), f"{rule} should match {path}")
        for path in others:
            self.assertFalse(rules.is_left_out(path, (rule,)), f"{rule} should not match {path}")

    def test_single_file(self):
        self.check("Config/a.ini", ["Config/a.ini", "config/A.INI"], ["a.ini", "x/Config/a.ini"])

    def test_folder(self):
        self.check("Shaders/", ["Shaders/a", "shaders/x/b"], ["Shaders", "Shaders2/a", "x/Shaders/a"])

    def test_name_pattern_matches_in_any_folder(self):
        self.check("*.ini", ["a.ini", "x/y/B.INI"], ["a.ini.bak"])

    def test_path_pattern(self):
        self.check("Saves/*/thumb.png", ["Saves/1/thumb.png"], ["thumb.png"])
        self.check("*/cache/", ["a/cache/x", "a/b/cache/x"], ["cache", "a/cache"])

    def test_brackets_are_literal(self):
        self.check("[x]*.sav", ["[x]1.sav"], ["x1.sav"])

    def test_folder_items(self):
        self.assertEqual(rules.matching_rule("A/B", ("A/",), is_folder=True), "A/")
        self.assertEqual(rules.matching_rule("A", ("A/",), is_folder=True), "A/")
        self.assertEqual(rules.matching_rule("A.ini", ("*.ini",), is_folder=True), "")



class BookTests(unittest.TestCase):
    """One list for all devices, whatever order they meet in."""

    def test_changes_made_apart_are_all_kept(self):
        start = rules.edited({}, ("*.ini", "Config/"))
        one = rules.edited(start, ("Config/",))
        other = rules.edited(start, ("*.ini", "Config/", "Shaders/"))
        merged = rules.merge(one, other)
        self.assertEqual(merged, rules.merge(other, one))
        self.assertEqual(rules.in_force(merged), ("Config/", "Shaders/"))
        self.assertEqual(rules.merge(merged, start), merged)

    def test_a_removed_rule_can_come_back(self):
        book = rules.edited(rules.edited(rules.edited({}, ("A.ini",)), ()), ("a.ini",))
        self.assertEqual(rules.in_force(rules.merge(book, rules.edited({}, ("A.ini",)))), ("a.ini",))

    def test_travels_unchanged(self):
        book = rules.edited(rules.edited({}, ("Ñu*.ini", "B/")), ("B/",))
        self.assertEqual(rules.read_book(json.loads(json.dumps(rules.write_book(book)))), book)

    def test_nonsense_from_the_network_is_refused(self):
        for bad in (None, {}, ["a"], [["a", 1]], [["a", "1", True]], [["a", 0, True]],
                    [["a", 1, 1]], [["*", 1, True]], [["../x", 1, True]], [["a", 1, True]] * 1001):
            with self.subTest(str(bad)[:40]), self.assertRaises(ValueError):
                rules.read_book(bad)


class NormaliseTests(unittest.TestCase):
    def test_cleans_up(self):
        self.assertEqual(
            rules.normalise([" Config\\a.ini ", "/x//y/", "", "./b", "X/Y/"]),
            ("Config/a.ini", "x/y/", "b"),
        )

    def test_rejects_nonsense(self):
        for bad in (["../x"], ["*"], ["**/"], ["*.*"], [3], "x", ["y" * 4000]):
            with self.subTest(bad), self.assertRaises(ValueError):
                rules.normalise(bad)

    def test_header_round_trip(self):
        original = ("Configuración/", "*.ini")
        header = rules.to_header(original)
        self.assertTrue(header.isascii())
        self.assertEqual(rules.from_header(header), original)
        self.assertEqual(rules.from_header(""), ())

    def test_header_fits_both_devices_at_their_limit(self):
        one = rules.normalise([f"folder-{i:03}/" for i in range(200)])
        other = rules.normalise([f"other--{i:03}/" for i in range(200)])
        header = rules.to_header(rules.combine(one, other))
        self.assertLess(len(header), 8000)
        self.assertEqual(len(rules.from_header(header)), 400)


class ApplyTests(unittest.TestCase):
    RULES = ("*.ini",)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "live"

    def write(self, base, **files):
        for name, content in files.items():
            path = self.root / base / name.replace("__", "/").replace("_", ".")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

    def pack(self, base, **kwargs):
        return archive.pack_directory(self.root / base, self.root / f"{base}.tar.gz", **kwargs)

    def live_files(self):
        return {
            p.relative_to(self.live).as_posix(): p.read_text()
            for p in self.live.rglob("*") if p.is_file()
        }

    def test_left_out_files_survive_a_mirrored_sync(self):
        self.write("live", a_sav="old", gone_sav="x", video_ini="mine")
        self.write("other", a_sav="new")
        archive.apply_archive(self.pack("other"), self.live, rules=self.RULES)
        self.assertEqual(self.live_files(), {"a.sav": "new", "video.ini": "mine"})

    def test_left_out_files_are_not_overwritten_even_if_sent(self):
        self.write("live", video_ini="mine")
        self.write("other", a_sav="new", video_ini="theirs")
        archive.apply_archive(self.pack("other"), self.live, rules=self.RULES)
        self.assertEqual(self.live_files(), {"a.sav": "new", "video.ini": "mine"})

    def test_caches_that_never_sync_are_not_deleted(self):
        self.write("live", game_log="log", cache__x_bin="cache", old_sav="x")
        self.write("other", a_sav="new")
        archive.apply_archive(self.pack("other"), self.live)
        self.assertEqual(
            self.live_files(), {"a.sav": "new", "game.log": "log", "cache/x.bin": "cache"}
        )

    def test_backup_skips_what_the_sync_does_not_touch(self):
        self.write("live", a_sav="1", video_ini="mine")
        backup = archive.backup_directory(self.live, self.root / "b", "g", rules=self.RULES)
        out = self.root / "out"
        archive.apply_archive(Path(backup), out)
        self.assertEqual(set(build_manifest(out).files), {"a.sav"})

    def test_restoring_brings_back_files_from_before_the_rule(self):
        self.write("live", a_sav="1", video_ini="before")
        backup = Path(archive.backup_directory(self.live, self.root / "b", "g"))
        self.write("live", a_sav="2", video_ini="after", other_ini="keep")
        archive.apply_archive(backup, self.live, rules=self.RULES, restoring=True)
        self.assertEqual(
            self.live_files(), {"a.sav": "1", "video.ini": "before", "other.ini": "keep"}
        )


class BroadFolderTests(unittest.TestCase):
    def test_refuses_shared_folders_and_their_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            roaming = root / "profile" / "AppData" / "Roaming"
            (roaming / "Game").mkdir(parents=True)
            library = root / "library"
            (library / "steamapps").mkdir(parents=True)
            for path in (roaming, roaming.parent, root / "profile", library, Path.home()):
                self.assertTrue(is_too_broad(path, [roaming]), path)
            self.assertTrue(is_too_broad(Path(root.anchor)))
            self.assertFalse(is_too_broad(roaming / "Game", [roaming]))


if __name__ == "__main__":
    unittest.main()
