"""The local control API of the Windows companion, without its sync server."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))
sys.path.insert(0, str(ROOT / "windows"))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from aiohttp import web  # noqa: E402

from savesync.provider import GameEntry  # noqa: E402
from savesync_win.app import SaveSyncApp  # noqa: E402


class FileChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.save = Path(tmp.name) / "save"
        (self.save / "Config").mkdir(parents=True)
        (self.save / "slot.sav").write_text("x")
        (self.save / "Config" / "video.ini").write_text("x")

        with mock.patch.dict("os.environ", {"LOCALAPPDATA": tmp.name}):
            self.app = SaveSyncApp()
        entry = GameEntry(game_key="game", app_name="Game", save_path=str(self.save), exists=True)
        patcher = mock.patch.object(self.app.provider, "list_games", return_value=[entry])
        patcher.start()
        self.addCleanup(patcher.stop)

        app = web.Application()
        app.router.add_post("/api/save-files", self.app._ui_save_files)
        app.router.add_post("/api/sync-rules", self.app._ui_sync_rules)
        app.router.add_post("/api/game-enabled", self.app._ui_game_enabled)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def post(self, path, **body):
        response = await self.client.post(path, json={"game_key": "game", **body})
        return response.status, await response.json()

    async def test_choosing_files(self):
        status, saved = await self.post("/api/sync-rules", rules=["Config\\"])
        self.assertEqual((status, saved["rules"]), (200, ["Config/"]))
        _, listing = await self.post("/api/save-files", peer_rules=["*.sav"])
        self.assertEqual(
            [(i["path"], i["rule"], i["peer_rule"]) for i in listing["items"]],
            [("Config", "Config/", ""), ("slot.sav", "", "*.sav")],
        )
        self.assertEqual(set(self.app.provider.manifest("game").files), {"slot.sav"})

    async def test_turning_a_game_off(self):
        await self.post("/api/game-enabled", enabled=False)
        self.assertFalse(self.app.store.game("game")["enabled"])
        await self.post("/api/game-enabled", enabled=True)
        self.assertTrue(self.app.store.game("game")["enabled"])

    async def test_bad_input_is_reported(self):
        for path, body in (
            ("/api/sync-rules", {"rules": ["*"]}),
            ("/api/sync-rules", {}),
            ("/api/save-files", {"folder": "../.."}),
        ):
            with self.subTest(body):
                status, payload = await self.post(path, **body)
                self.assertEqual((status, payload["ok"]), (400, False))

    async def test_other_web_sites_cannot_change_rules(self):
        response = await self.client.post(
            "/api/sync-rules", data='{"game_key": "game", "rules": ["*.sav"]}',
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(response.status, 415)
        self.assertEqual(self.app.provider.rules_for("game"), ())


if __name__ == "__main__":
    unittest.main()
