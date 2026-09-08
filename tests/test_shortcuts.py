"""Prefix resolution, including compatdata paths moved by launch options."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync.shortcuts import (  # noqa: E402
    Shortcut,
    compat_data_override,
    resolve_prefix,
    resolve_prefix_info,
)


def make_shortcut(launch_options="", app_id=2379780800):
    return Shortcut(
        app_id=app_id,
        app_name="Test Game",
        exe='"/home/deck/Games/test.exe"',
        start_dir='"/home/deck/Games"',
        launch_options=launch_options,
        app_id_candidates=[app_id],
    )


class LaunchOptionParsingTests(unittest.TestCase):
    def test_no_launch_options(self):
        self.assertIsNone(compat_data_override(""))
        self.assertIsNone(compat_data_override("%command% -windowed"))

    def test_bare_value(self):
        self.assertEqual(
            compat_data_override("STEAM_COMPAT_DATA_PATH=/mnt/games/pfx %command%"),
            Path("/mnt/games/pfx"),
        )

    def test_quoted_value_with_spaces(self):
        self.assertEqual(
            compat_data_override('STEAM_COMPAT_DATA_PATH="/mnt/my games/pfx" %command%'),
            Path("/mnt/my games/pfx"),
        )
        self.assertEqual(
            compat_data_override("STEAM_COMPAT_DATA_PATH='/mnt/my games/pfx' %command%"),
            Path("/mnt/my games/pfx"),
        )

    def test_ignores_other_variables(self):
        opts = "PROTON_USE_WINED3D=1 MANGOHUD=1 %command%"
        self.assertIsNone(compat_data_override(opts))

    def test_reads_value_among_other_variables(self):
        opts = (
            "MANGOHUD=1 STEAM_COMPAT_DATA_PATH=/run/media/sd/pfx/game "
            "PROTON_NO_ESYNC=1 %command%"
        )
        self.assertEqual(compat_data_override(opts), Path("/run/media/sd/pfx/game"))

    def test_expands_home(self):
        result = compat_data_override("STEAM_COMPAT_DATA_PATH=~/prefixes/game %command%")
        self.assertEqual(result, Path.home() / "prefixes" / "game")

    def test_unresolved_variable_is_rejected(self):
        # Better to report nothing than to resolve a literal "$NOPE" folder.
        self.assertIsNone(
            compat_data_override("STEAM_COMPAT_DATA_PATH=$NOT_SET_ANYWHERE/x %command%")
        )


class PrefixResolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

        # The default location Steam creates whether or not the game uses it.
        self.library = self.root / "library"
        self.default_prefix = (
            self.library / "steamapps" / "compatdata" / "2379780800" / "pfx"
        )
        (self.default_prefix / "drive_c").mkdir(parents=True)

    def test_default_location_when_no_launch_options(self):
        result = resolve_prefix_info(make_shortcut(), libraries=[self.library])
        self.assertEqual(result.prefix, self.default_prefix)
        self.assertEqual(result.source, "default")

    def test_launch_options_override_wins(self):
        custom = self.root / "elsewhere" / "mygame"
        (custom / "pfx" / "drive_c").mkdir(parents=True)
        shortcut = make_shortcut(f"STEAM_COMPAT_DATA_PATH={custom} %command%")

        result = resolve_prefix_info(shortcut, libraries=[self.library])
        self.assertEqual(result.prefix, custom / "pfx")
        self.assertEqual(result.source, "launch_options")

    def test_override_may_point_straight_at_the_prefix(self):
        custom = self.root / "elsewhere" / "mygame"
        (custom / "drive_c").mkdir(parents=True)
        shortcut = make_shortcut(f"STEAM_COMPAT_DATA_PATH={custom} %command%")

        self.assertEqual(resolve_prefix(shortcut, libraries=[self.library]), custom)

    def test_override_may_be_a_shared_parent(self):
        # Steam creates the usual per-app-id folder under the redirected root.
        custom = self.root / "shared"
        (custom / "2379780800" / "pfx" / "drive_c").mkdir(parents=True)
        shortcut = make_shortcut(f"STEAM_COMPAT_DATA_PATH={custom} %command%")

        self.assertEqual(
            resolve_prefix(shortcut, libraries=[self.library]),
            custom / "2379780800" / "pfx",
        )

    def test_broken_override_does_not_fall_back_to_the_default(self):
        """The bug this guards: Steam leaves an empty prefix at the default
        location, so falling back finds it, reports a clean sync and writes
        saves into a folder the game never reads."""
        shortcut = make_shortcut("STEAM_COMPAT_DATA_PATH=/nonexistent/pfx %command%")

        result = resolve_prefix_info(shortcut, libraries=[self.library])
        self.assertIsNone(result.prefix)
        self.assertNotEqual(result.prefix, self.default_prefix)
        self.assertIn("/nonexistent/pfx", result.detail)

    def test_missing_prefix_explains_itself(self):
        shortcut = make_shortcut(app_id=999)
        shortcut.app_id_candidates = [999]
        result = resolve_prefix_info(shortcut, libraries=[self.library])
        self.assertIsNone(result.prefix)
        self.assertTrue(result.detail)


if __name__ == "__main__":
    unittest.main()
