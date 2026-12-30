"""What is different on a Mac: native games, launch agents, app bundles."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))
sys.path.insert(0, str(ROOT / "windows"))

from savesync import discovery, paths  # noqa: E402
from savesync.gamedb import GameDB  # noqa: E402
from savesync.provider import GameProvider  # noqa: E402
from savesync.shortcuts import Shortcut  # noqa: E402
from savesync.state import Store  # noqa: E402
from savesync_win import running, startup_mac  # noqa: E402
from savesync_win.tray import Tray  # noqa: E402

DB = GameDB({"games": {"balatro": {"name": "Balatro", "saves": [{"path": "<winAppData>/Balatro"}]}}})


class MacTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.support = self.home / "Library" / "Application Support"
        self.steam = self.support / "Steam"
        (self.steam / "steamapps").mkdir(parents=True)
        for target in (
            mock.patch.object(paths, "IS_WINDOWS", False),
            mock.patch.object(paths, "IS_MAC", True),
            mock.patch.object(Path, "home", lambda: self.home),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.provider = GameProvider(Store(self.home / "state.json", "mac"), DB)

    def entry(self, name):
        shortcut = Shortcut(1, name, f'"/Applications/{name}.app"', "/Applications/")
        return self.provider._build_entry(shortcut, "shortcut-x", "1")

    def test_finds_steam(self):
        self.assertEqual(paths.find_steam_root(), self.steam)
        self.assertEqual(paths.platform_name(), "mac")

    def test_does_not_wait_for_the_network_permission(self):
        with mock.patch.object(discovery, "primary_ipv4", lambda: "192.168.1.5"), \
                mock.patch("socket.getaddrinfo", side_effect=AssertionError):
            self.assertEqual(discovery.local_ipv4_addresses(), ["192.168.1.5"])

    def test_a_known_location_counts_only_once_it_exists(self):
        entry = self.entry("Balatro")
        self.assertFalse(entry.is_resolved)
        self.assertIn("this Mac", entry.unresolved_reason)

        (self.support / "Balatro").mkdir()
        entry = self.entry("Balatro")
        self.assertEqual(
            (entry.save_path, entry.save_source), (str(self.support / "Balatro"), "db")
        )

    def test_finds_a_unity_folder_by_name(self):
        save = self.support / "unity.Team Cherry.Hollow Knight"
        save.mkdir()
        (save / "user1.dat").write_text("x")
        self.assertEqual(self.entry("Hollow Knight").save_path, str(save))

    def test_never_takes_steam_for_a_game(self):
        (self.steam / "config").mkdir()
        (self.steam / "config" / "config.json").write_text("x")
        self.assertFalse(self.entry("Steam").is_resolved)
        self.assertFalse(self.entry("Config").is_resolved)

    def test_shared_folders_are_too_broad(self):
        roots = paths.mac_profile_roots().values()
        for folder in (self.home, self.support, self.home / "Library", self.home / "library"):
            with self.subTest(folder):
                self.assertTrue(paths.is_too_broad(folder, roots))
        self.assertFalse(paths.is_too_broad(self.support / "Balatro", roots))

    def test_an_app_is_its_own_folder(self):
        for exe, folder in (
            ('"/Applications/My Game.app"', "/Applications/My Game.app"),
            ("/Games/One.app/Contents/MacOS/One", "/Games/One.app"),
            ("/Games/two/run.sh", "/Games/two"),
        ):
            with self.subTest(exe):
                shortcut = Shortcut(1, "Game", exe, "/Games/two")
                self.assertEqual(shortcut.install_dir, Path(folder))


class LaunchAgentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent = Path(tmp.name) / "LaunchAgents" / "agent.plist"
        self.command = ["/Applications/LAN Save Sync.app/Contents/MacOS/LANSaveSync", "--no-browser"]
        for name, value in (("AGENT", self.agent), ("command", lambda: self.command)):
            patcher = mock.patch.object(startup_mac, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_turning_it_on_and_off(self):
        startup_mac.set_enabled(False)  # Nothing to remove, and no error.
        startup_mac.follow_moved_exe()
        self.assertFalse(startup_mac.is_enabled())
        startup_mac.set_enabled(True)
        self.assertTrue(startup_mac.is_enabled())
        self.command = ["/elsewhere", "--no-browser"]
        startup_mac.follow_moved_exe()
        self.assertEqual(startup_mac._read(), self.command)
        startup_mac.set_enabled(False)
        self.assertFalse(startup_mac.is_enabled())


class CommandTests(unittest.TestCase):
    def test_only_an_app_that_stays_put(self):
        for path, works in (
            ("/Applications/LAN Save Sync.app/Contents/MacOS/LANSaveSync", True),
            ("/private/var/folders/x/AppTranslocation/Y/d/LAN Save Sync.app/Contents/MacOS/LANSaveSync", False),
        ):
            with self.subTest(path), mock.patch.object(sys, "executable", path):
                self.assertEqual(startup_mac.command(), [])  # From source.
                with mock.patch.object(sys, "frozen", True, create=True):
                    self.assertEqual(bool(startup_mac.command()), works)


class TrayTests(unittest.IsolatedAsyncioTestCase):
    async def test_syncs_with_every_device(self):
        app = mock.Mock()
        app._live_peers.return_value = [{"device_id": "a"}, {"device_id": "b"}]
        app.engine.sync_all = mock.AsyncMock()
        Tray(app, asyncio.get_running_loop())._sync_all()
        await asyncio.sleep(0.05)
        app.engine.sync_all.assert_awaited_once_with(app._live_peers.return_value)


@unittest.skipUnless(sys.platform == "darwin", "lists Mac processes")
class RunningTests(unittest.TestCase):
    def test_sees_real_programs(self):
        programs = running.program_paths()
        folder = str(Path(sys._base_executable).resolve().parent)
        self.assertEqual(running.running_games({"python": folder}, programs), {"python"})

    def test_ignores_shared_folders(self):
        programs = ["/Applications/Other.app/Contents/MacOS/Other"]
        self.assertEqual(running.running_games({"game": "/Applications/"}, programs), set())


if __name__ == "__main__":
    unittest.main()
