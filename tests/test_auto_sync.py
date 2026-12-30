"""The Decky backend's reaction to games starting and stopping."""

import asyncio
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "py_modules"))

# Decky injects this module at runtime; it does not exist anywhere else.
_decky = types.ModuleType("decky")
_decky.logger = mock.Mock()
_decky.emit = mock.AsyncMock()

# Not mock.patch.dict: undoing it would also unload every savesync module that
# main imports, and later test modules would get second copies of them.
sys.modules["decky"] = _decky
import main  # noqa: E402
del sys.modules["decky"]

from savesync.provider import GameEntry  # noqa: E402
from savesync.state import Store  # noqa: E402
from savesync.util import slugify  # noqa: E402


class PluginTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_path = Path(tmp.name) / "state.json"
        self.plugin = main.Plugin()
        self.plugin.store = Store(self.state_path, "linux")
        self.plugin.store.add_peer("pc", "PC", "token", address="127.0.0.1")
        self.plugin.discovery = None
        self.plugin.engine = mock.Mock()
        self.plugin.engine.sync_everywhere = mock.AsyncMock(
            return_value=[{"action": "none", "ok": True, "peer_name": "PC"}]
        )

        def entry(name="Game", *_args):
            key = slugify(name)
            return GameEntry(
                game_key=key,
                app_name=name,
                save_path="/saves",
                auto_sync=self.plugin.store.game(key)["auto_sync"],
            )

        self.plugin.provider = mock.Mock()
        self.plugin.provider.get.side_effect = entry
        self.plugin.provider.find.side_effect = entry
        self.plugin.provider.note_opened.return_value = False


class AutoSyncTests(PluginTestCase):
    async def test_syncs_by_default(self):
        await self.plugin.on_game_event("Game", False)
        self.plugin.engine.sync_everywhere.assert_awaited_once()

    async def test_every_paired_device_takes_part(self):
        self.plugin.store.add_peer("laptop", "Laptop", "token2")
        for sync in (self.plugin.on_game_event("Game", False), self.plugin.sync_game("game")):
            await sync
            peers = self.plugin.engine.sync_everywhere.await_args.args[0]
            self.assertEqual({peer["device_id"] for peer in peers}, {"pc", "laptop"})

    async def test_opted_out_game_is_skipped_either_way(self):
        await self.plugin.set_game_auto_sync("game", False)
        for running in (True, False):
            for steam_app_id in (0, 10):
                result = await self.plugin.on_game_event("Game", running, steam_app_id)
                self.assertIn("skipped", result)
        self.plugin.engine.sync_everywhere.assert_not_awaited()

    async def test_opted_out_game_still_syncs_by_hand(self):
        await self.plugin.set_game_auto_sync("game", False)
        result = await self.plugin.sync_game("game")
        self.assertTrue(result["ok"])
        self.plugin.engine.sync_everywhere.assert_awaited_once()

    async def test_open_games_are_tracked_whatever_the_settings(self):
        self.plugin.store.set_setting("auto_sync_on_game_close", False)
        running = lambda: self.plugin.store.running_games  # noqa: E731
        await self.plugin.on_game_event("Game", True, 10)
        self.assertEqual(running(), {"game"})
        await self.plugin.on_game_event("Game", False, 10)
        self.assertEqual(running(), set())

        await self.plugin.on_game_event("Missed Stop", True)
        await self.plugin.set_running_games([{"name": "Other Game", "steam_app_id": 0}])
        self.assertEqual(running(), {"other-game"})

    async def test_only_closing_a_game_syncs_it(self):
        await self.plugin.on_game_event("Game", True)
        self.plugin.engine.sync_everywhere.assert_not_awaited()
        self.assertEqual(self.plugin.store.running_games, {"game"})
        await self.plugin.on_game_event("Game", False)
        self.plugin.engine.sync_everywhere.assert_awaited_once()

    async def test_launching_over_another_users_save_does_not_send_it(self):
        self.plugin.provider.note_opened.return_value = True
        self.assertIn("skipped", await self.plugin.on_game_event("Game", True))
        self.plugin.engine.sync_everywhere.assert_not_awaited()
        self.assertEqual(self.plugin.store.running_games, {"game"})

    async def test_choice_survives_a_restart(self):
        await self.plugin.set_game_auto_sync("game", False)
        self.assertFalse(Store(self.state_path, "linux").game("game")["auto_sync"])

    async def test_steam_game_with_cloud_is_skipped(self):
        self.plugin.provider.find.side_effect = None
        self.plugin.provider.find.return_value = None
        result = await self.plugin.on_game_event("Game", False, 20)
        self.assertIn("skipped", result)
        self.plugin.engine.sync_everywhere.assert_not_awaited()


class LaunchTests(PluginTestCase):
    """Holding a game back until its newest save is here."""

    def setUp(self):
        super().setUp()
        self.plugin.client = mock.Mock()
        self.plugin.client.probe = mock.AsyncMock()
        self.sync = self.plugin.engine.sync_everywhere

    async def prepare(self, **outcome):
        self.sync.return_value = [{"action": "none", "ok": False, "peer_name": "PC", **outcome}]
        return await self.plugin.prepare_launch("Game")

    async def test_syncs_and_reports_what_stands_in_the_way(self):
        for outcome, state in (
            ({"state": "download", "ok": True}, "ready"),
            ({"state": "in_sync", "ok": True}, "ready"),
            ({"state": "remote_missing"}, "ready"),
            ({"state": "conflict", "needs_user_choice": True}, "conflict"),
            ({"state": "open", "reason": "Open on PC."}, "open"),
            ({"state": "error", "reason": "disk full"}, "error"),
        ):
            with self.subTest(outcome):
                result = await self.prepare(**outcome)
                self.assertEqual(result["state"], state)
                self.assertEqual(result["reason"], outcome.get("reason", ""))

    async def test_nobody_around_does_not_keep_the_player_waiting(self):
        async def silent(*_args):
            await asyncio.sleep(60)

        self.plugin.client.probe.side_effect = silent
        with mock.patch.object(main, "LAUNCH_PROBE_TIMEOUT", 0.05):
            self.assertEqual((await self.prepare(state="download"))["state"], "ready")
        self.sync.assert_not_awaited()

    async def test_warns_of_a_newer_save_that_cannot_be_fetched(self):
        store = self.plugin.store
        store.add_peer("pc", "PC", "tok", "windows", "127.0.0.1", 1)
        store.note_ahead("game", "pc", "v2", 1700000000)
        self.plugin.client.probe.side_effect = main.PeerUnavailable("off")
        result = await self.plugin.prepare_launch("Game")
        self.assertEqual((result["state"], result["devices"]), ("behind", "PC"))
        self.assertEqual(result["newest"], 1700000000)
        self.assertIn("not on the network", result["reason"])

        self.plugin.client.probe.side_effect = None
        self.plugin._live_peers = lambda: [{"device_id": "pc", "address": "x", "port": 1}]
        result = await self.prepare(state="error", reason="disk full", peer_id="pc")
        self.assertEqual((result["state"], result["reason"]), ("behind", "disk full"))

        store.record_sync("game", "pc", "v2", "download")
        self.assertEqual((await self.prepare(state="in_sync", ok=True))["state"], "ready")

    async def test_a_missed_stop_does_not_get_in_the_way(self):
        self.plugin.store.running_games = {"game"}
        await self.prepare(state="in_sync", ok=True)
        self.assertEqual(self.plugin.store.running_games, set())

    async def test_only_games_that_sync_are_held(self):
        def entry(name, **options):
            return GameEntry(game_key=name, app_name=name, **{"save_path": "/s", **options})

        self.plugin.provider.list_games.return_value = [
            entry("Shortcut", app_id=99),
            entry("Steam", app_id=10, origin="steam"),
            entry("Off", enabled=False),
            entry("By hand", auto_sync=False),
            entry("Unknown", save_path=""),
        ]
        self.assertEqual(
            (await self.plugin.get_launch_games())["games"],
            [{"name": "Shortcut", "steam_app_id": 0}, {"name": "Steam", "steam_app_id": 10}],
        )
        self.plugin.store.set_setting("auto_sync_on_game_launch", False)
        self.assertEqual((await self.plugin.get_launch_games())["games"], [])


class RenameTests(unittest.IsolatedAsyncioTestCase):
    """Decky keeps a plugin's data under its name, which changed after 0.6.0."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = self.root / "settings" / "LAN Save Sync"
        self.runtime = self.root / "data" / "LAN Save Sync"
        self.old_settings = self.root / "settings" / main.OLD_NAME
        self.old_backups = self.root / "data" / main.OLD_NAME / "backups"
        for folder in (self.settings, self.runtime, self.old_settings, self.old_backups / "game"):
            folder.mkdir(parents=True)
        (self.old_backups / "game" / "1.tar.gz").write_text("backup")
        Store(self.old_settings / "state.json", "linux").add_peer("pc", "PC", "token")

    def test_takes_over_pairings_and_backups(self):
        main._adopt_old_data(self.settings, self.runtime)
        self.assertIn("pc", Store(self.settings / "state.json", "linux").peers)
        self.assertTrue((self.runtime / "backups" / "game" / "1.tar.gz").is_file())
        main._adopt_old_data(self.settings, self.runtime)  # Nothing left to do.

    def test_never_replaces_newer_data(self):
        Store(self.settings / "state.json", "linux").add_peer("deck", "Deck", "token")
        main._adopt_old_data(self.settings, self.runtime)
        self.assertEqual(set(Store(self.settings / "state.json", "linux").peers), {"deck"})
        self.assertTrue((self.old_settings / "state.json").is_file())

    async def test_waits_until_the_old_plugin_is_gone(self):
        plugins = self.root / "plugins"
        old = plugins / main.OLD_NAME
        old.mkdir(parents=True)
        plugin = main.Plugin()

        async def uninstall(_seconds):
            status = await plugin.get_status()
            self.assertEqual((status["ok"], status["error"]), (False, main.RENAMED))
            self.assertFalse((self.settings / "state.json").exists())
            old.rmdir()

        class Started(Exception):
            pass

        with mock.patch.object(main, "PLUGIN_DIR", plugins / "LAN Save Sync"), \
                mock.patch.object(main, "_settings_dir", lambda: self.settings), \
                mock.patch.object(main, "_runtime_dir", lambda: self.runtime), \
                mock.patch.object(main.asyncio, "sleep", uninstall), \
                mock.patch.object(main.GameDB, "load", side_effect=Started):
            with self.assertRaises(Started):
                await plugin._main()
        self.assertEqual(plugin.blocked, "")
        self.assertIn("pc", plugin.store.peers)


if __name__ == "__main__":
    unittest.main()
