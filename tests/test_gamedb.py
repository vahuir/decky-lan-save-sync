"""Validates the shipped game database and the resolution chain."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import paths  # noqa: E402
from savesync.gamedb import GameDB, heuristic_candidates, resolve_save_locations  # noqa: E402
from savesync.util import slugify  # noqa: E402

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "gamedb.json"
KNOWN_PLACEHOLDERS = {
    "winAppData", "winLocalAppData", "winLocalAppDataLow", "winDocuments",
    "winMyGames", "winSavedGames", "winPublic", "winProgramData", "winProfile",
    "home", "game",
}


class ShippedDatabaseTests(unittest.TestCase):
    """Guards the format so a bad contribution fails CI, not a user's saves."""

    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads(DB_PATH.read_text(encoding="utf-8"))
        cls.db = GameDB.load(DB_PATH)

    def test_database_is_not_empty(self):
        self.assertGreater(len(self.db), 20)

    def test_keys_are_slugified(self):
        for key in self.raw["games"]:
            self.assertEqual(key, slugify(key), f"{key!r} is not a normalised slug")

    def test_keys_are_sorted(self):
        keys = list(self.raw["games"])
        self.assertEqual(keys, sorted(keys), "keep game keys alphabetical")

    def test_every_entry_has_a_name_and_saves(self):
        for key, entry in self.raw["games"].items():
            self.assertTrue(entry.get("name"), f"{key} is missing a display name")
            self.assertTrue(entry.get("saves"), f"{key} has no save locations")

    def test_placeholders_are_known(self):
        for key, entry in self.raw["games"].items():
            for save in entry["saves"]:
                template = save["path"]
                self.assertTrue(
                    template.startswith("<"),
                    f"{key}: {template!r} should start with a placeholder",
                )
                placeholder = template[1:template.index(">")]
                self.assertIn(placeholder, KNOWN_PLACEHOLDERS, f"{key}: unknown <{placeholder}>")

    def test_paths_use_forward_slashes(self):
        for key, entry in self.raw["games"].items():
            for save in entry["saves"]:
                self.assertNotIn("\\", save["path"], f"{key}: use forward slashes")

    def test_no_duplicate_aliases(self):
        seen = {}
        for key, entry in self.raw["games"].items():
            for alias in entry.get("aliases", []):
                normalised = slugify(alias)
                self.assertNotIn(
                    normalised, seen, f"alias {alias!r} claimed by {seen.get(normalised)} and {key}"
                )
                seen[normalised] = key

    def test_every_entry_resolves_inside_a_prefix(self):
        roots = paths.prefix_profile_roots(Path("/steam/compatdata/1/pfx"))
        from savesync.gamedb import db_candidates

        for key, entry in self.raw["games"].items():
            candidates = db_candidates(entry, roots, Path("/games/example"))
            self.assertTrue(candidates, f"{key} resolved to nothing on Linux")

    def test_lookup_by_alias_and_display_name(self):
        self.assertIsNotNone(self.db.lookup(slugify("GTA V")))
        self.assertIsNotNone(self.db.lookup(slugify("Sekiro")))
        self.assertIsNotNone(self.db.lookup(slugify("Hollow Knight")))

    def test_unknown_game_returns_none(self):
        self.assertIsNone(self.db.lookup("definitely-not-a-real-game-xyz"))


class ResolutionChainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.roots = {
            "winAppData": self.root / "AppData/Roaming",
            "winLocalAppData": self.root / "AppData/Local",
            "winLocalAppDataLow": self.root / "AppData/LocalLow",
            "winDocuments": self.root / "Documents",
            "winMyGames": self.root / "Documents/My Games",
            "winSavedGames": self.root / "Saved Games",
        }
        for path in self.roots.values():
            path.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_save(self, root_key: str, name: str, filename: str = "save.dat"):
        target = self.roots[root_key] / name
        target.mkdir(parents=True, exist_ok=True)
        (target / filename).write_text("progress")
        return target

    def test_manual_override_wins(self):
        override = self.root / "custom"
        override.mkdir()
        (override / "save.dat").write_text("x")
        self._make_save("winAppData", "Balatro")

        found = resolve_save_locations(
            "Balatro", "balatro", GameDB.load(DB_PATH), self.roots,
            manual_override=str(override),
        )
        self.assertEqual(found[0].source, "manual")
        self.assertEqual(found[0].path, str(override))

    def test_database_entry_is_found(self):
        expected = self._make_save("winAppData", "Balatro")
        found = resolve_save_locations("Balatro", "balatro", GameDB.load(DB_PATH), self.roots)
        self.assertEqual(found[0].source, "db")
        self.assertEqual(Path(found[0].path), expected)
        self.assertTrue(found[0].exists)

    def test_heuristic_finds_unknown_game(self):
        expected = self._make_save("winAppData", "My Cool Indie Game", "profile.sav")
        found = resolve_save_locations(
            "My Cool Indie Game", "my-cool-indie-game", GameDB({}), self.roots
        )
        self.assertTrue(found)
        self.assertEqual(found[0].source, "heuristic")
        self.assertEqual(Path(found[0].path), expected)

    def test_heuristic_finds_nested_publisher_folder(self):
        expected = self._make_save("winMyGames", "SomeStudio/Skyward Drift", "slot0.sav")
        found = heuristic_candidates("Skyward Drift", self.roots)
        self.assertIn(str(expected), [c.path for c in found])

    def test_heuristic_skips_junk_directories(self):
        (self.roots["winAppData"] / "cache").mkdir()
        (self.roots["winAppData"] / "logs").mkdir()
        found = heuristic_candidates("cache", self.roots)
        self.assertEqual(found, [])

    def test_heuristic_ignores_unrelated_games(self):
        self._make_save("winAppData", "Totally Different Title")
        found = heuristic_candidates("Skyward Drift", self.roots)
        self.assertEqual(found, [])

    def test_save_hints_raise_confidence(self):
        self._make_save("winAppData", "Skyward Drift", "profile.sav")
        with_hint = heuristic_candidates("Skyward Drift", self.roots)[0]

        plain = self.roots["winLocalAppData"] / "Skyward Drift"
        plain.mkdir(parents=True)
        (plain / "readme.txt").write_text("no save data here")
        without = [c for c in heuristic_candidates("Skyward Drift", self.roots)
                   if c.path == str(plain)][0]

        self.assertGreater(with_hint.confidence, without.confidence)

    def test_missing_db_file_degrades_gracefully(self):
        db = GameDB.load(self.root / "does-not-exist.json")
        self.assertEqual(len(db), 0)
        self.assertIsNone(db.lookup("balatro"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
