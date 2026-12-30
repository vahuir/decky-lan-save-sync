"""The Decky backend's reaction to games starting and stopping."""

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

with mock.patch.dict(sys.modules, {"decky": _decky}):
    import main  # noqa: E402

from savesync.provider import GameEntry  # noqa: E402
from savesync.state import Store  # noqa: E402


class AutoSyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_path = Path(tmp.name) / "state.json"
        self.plugin = main.Plugin()
        self.plugin.store = Store(self.state_path, "linux")
        self.plugin.store.add_peer("pc", "PC", "token", address="127.0.0.1")
        self.plugin.discovery = None
        self.plugin.engine = mock.Mock()
        self.plugin.engine.sync_game = mock.AsyncMock(return_value={"action": "none", "ok": True})

        def entry(*_args):
            return GameEntry(
                game_key="game",
                app_name="Game",
                save_path="/saves",
                auto_sync=self.plugin.store.game("game")["auto_sync"],
            )

        self.plugin.provider = mock.Mock()
        self.plugin.provider.get.side_effect = entry
        self.plugin.provider.get_steam_app.side_effect = entry

    async def test_syncs_by_default(self):
        await self.plugin.on_game_event("Game", False)
        self.plugin.engine.sync_game.assert_awaited_once()

    async def test_opted_out_game_is_skipped_on_launch_and_close(self):
        await self.plugin.set_game_auto_sync("game", False)
        for running in (True, False):
            for steam_app_id in (0, 10):
                result = await self.plugin.on_game_event("Game", running, steam_app_id)
                self.assertIn("skipped", result)
        self.plugin.engine.sync_game.assert_not_awaited()

    async def test_opted_out_game_still_syncs_by_hand(self):
        await self.plugin.set_game_auto_sync("game", False)
        result = await self.plugin.sync_game("pc", "game")
        self.assertTrue(result["ok"])
        self.plugin.engine.sync_game.assert_awaited_once()

    async def test_choice_survives_a_restart(self):
        await self.plugin.set_game_auto_sync("game", False)
        self.assertFalse(Store(self.state_path, "linux").game("game")["auto_sync"])

    async def test_steam_game_with_cloud_is_skipped(self):
        self.plugin.provider.get_steam_app.side_effect = None
        self.plugin.provider.get_steam_app.return_value = None
        result = await self.plugin.on_game_event("Game", False, 20)
        self.assertIn("skipped", result)
        self.plugin.engine.sync_game.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
