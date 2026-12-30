"""Keys: the same on every device, and safe as folder names."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync.identity import (  # noqa: E402
    STEAM64_BASE, account_id, make_key, shortcut_game, split_key, steam_game,
)


class IdentityTests(unittest.TestCase):
    def test_account_from_either_form(self):
        for value in (111, "111", STEAM64_BASE + 111, str(STEAM64_BASE + 111)):
            self.assertEqual(account_id(value), "111")
        for value in ("", 0, "0", "x", -1, None):
            self.assertEqual(account_id(value), "")

    def test_every_key_we_make_is_valid(self):
        games = [steam_game(10), steam_game(2**32 - 1)]
        games += map(shortcut_game, ("Balatro", "Baldur's Gate 3", "ゼルダ", "...", "x" * 500))
        for game in games:
            with self.subTest(game):
                self.assertEqual(split_key(make_key("111", game)), ("111", game))

    def test_names_without_latin_letters_do_not_collide(self):
        self.assertNotEqual(shortcut_game("ゼルダ"), shortcut_game("マリオ"))
        self.assertEqual(shortcut_game("ゼルダ"), shortcut_game(" ゼルダ "))

    def test_anything_else_is_refused(self):
        for key in (
            "", "balatro", "111", "111.", "111.steam-", "111.steam-010", "x.steam-10",
            "111.steam-10/..", "111.shortcut-../../x", "..", "../1.steam-10", "111.shortcut-a.b",
            "111.shortcut-A", "111.shortcut-a-", "111.steam-10\n", "١.steam-10", "111.shortcut-" + "a" * 300,
        ):
            with self.subTest(key):
                self.assertIsNone(split_key(key))


if __name__ == "__main__":
    unittest.main()
