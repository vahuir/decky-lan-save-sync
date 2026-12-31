"""The local control API of the Windows companion, without its sync server."""

import asyncio
import contextlib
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
from savesync_win import app as win_app  # noqa: E402
from savesync_win import running, startup  # noqa: E402
from savesync_win.app import SaveSyncApp  # noqa: E402


class OtherSitesTests(unittest.IsolatedAsyncioTestCase):
    async def test_other_sites_cannot_use_the_interface(self):
        async def ok(_request):
            return web.json_response({})

        app = web.Application(middlewares=[win_app._only_our_page])
        app.router.add_post("/api/pair", ok)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        ours = f"127.0.0.1:{client.port}"
        for headers, status in (
            ({}, 200),
            ({"Origin": f"http://{ours}"}, 200),
            ({"Origin": "https://example.com"}, 403),
            ({"Origin": "null"}, 403),
            ({"Origin": "http://127.0.0.1:9"}, 403),
            ({"Host": "example.com", "Origin": "http://example.com"}, 403),
        ):
            with self.subTest(headers):
                response = await client.post("/api/pair", data="{}", headers=headers)
                self.assertEqual(response.status, status)


class PortTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_copies_never_share_a_port(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                first, second = SaveSyncApp(), SaveSyncApp()
        with mock.patch.object(win_app, "UI_PORT", 0):
            await first._start_ui()
        self.addAsyncCleanup(first._ui_runner.cleanup)
        taken = first._ui_runner.addresses[0][1]
        with mock.patch.object(win_app, "UI_PORT", taken):
            await second._start_ui()
        self.addAsyncCleanup(second._ui_runner.cleanup)
        self.assertNotEqual(second._ui_runner.addresses[0][1], taken)
        self.assertEqual(second.ui_port, second._ui_runner.addresses[0][1])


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



class RunningGamesTests(unittest.TestCase):
    def test_matches_programs_inside_the_game_folder(self):
        base = Path(tempfile.gettempdir()) / "games"
        folders = {
            "one": str(base / "One"),
            "one-more": str(base / "One More"),
            "root": Path(base.anchor).anchor,
            "none": "",
        }
        programs = [str(base / "One" / "bin" / "game.exe")]
        self.assertEqual(running.running_games(folders, programs), {"one"})

    @unittest.skipUnless(sys.platform == "win32", "lists Windows processes")
    def test_sees_real_programs(self):
        folder = str(Path(getattr(sys, "_base_executable", sys.executable)).parent)
        self.assertEqual(
            running.running_games({"python": folder}, running.program_paths()), {"python"}
        )


@unittest.skipUnless(sys.platform == "win32", "uses the Windows registry")
class StartupTests(unittest.TestCase):
    """Against the real registry, in a key of its own."""

    BASE = r"Software\LANSaveSyncTest"

    def setUp(self):
        self.command = '"C:\\one\\LANSaveSync.exe" --no-browser'
        for name, value in (
            ("RUN_KEY", self.BASE + r"\Run"),
            ("APPROVED_KEY", self.BASE + r"\Approved"),
            ("command", lambda: self.command),
        ):
            patcher = mock.patch.object(startup, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.clean)

    def clean(self):
        import winreg

        for key in (self.BASE + r"\Run", self.BASE + r"\Approved", self.BASE):
            with contextlib.suppress(OSError):
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)

    def test_turning_it_on_and_off(self):
        self.assertFalse(startup.is_enabled())
        startup.set_enabled(False)  # Nothing to remove, and no error.
        startup.set_enabled(True)
        self.assertTrue(startup.is_enabled())
        self.assertEqual(startup._read(startup.RUN_KEY), self.command)
        startup.set_enabled(False)
        self.assertFalse(startup.is_enabled())
        self.assertIsNone(startup._read(startup.RUN_KEY))

    def test_respects_the_task_manager(self):
        import winreg

        startup.set_enabled(True)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, startup.APPROVED_KEY) as key:
            winreg.SetValueEx(key, startup.VALUE, 0, winreg.REG_BINARY, b"\x03" + bytes(11))
        self.assertFalse(startup.is_enabled())
        self.command = "moved"
        startup.follow_moved_exe()
        self.assertFalse(startup.is_enabled())
        startup.set_enabled(True)
        self.assertTrue(startup.is_enabled())

    def test_follows_the_exe_only_when_on(self):
        startup.follow_moved_exe()
        self.assertIsNone(startup._read(startup.RUN_KEY))
        startup.set_enabled(True)
        self.command = '"C:\\two\\LANSaveSync.exe" --no-browser'
        startup.follow_moved_exe()
        self.assertEqual(startup._read(startup.RUN_KEY), self.command)


class OnlyOneTests(unittest.IsolatedAsyncioTestCase):
    async def test_notices_its_own_copy_and_no_other(self):
        async def status(_request):
            return web.json_response({"device_id": "mine"})

        app = web.Application()
        app.router.add_get("/api/status", status)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            async with TestServer(app) as server:
                with mock.patch.multiple(
                    win_app, UI_PORT=server.port, state_file=lambda: state
                ):
                    check = lambda: asyncio.to_thread(win_app.already_running)  # noqa: E731
                    self.assertFalse(await check())  # Never run before.
                    state.write_text('{"device_id": "mine"}')
                    self.assertTrue(await check())
                    # Another Windows user's, on the same port.
                    state.write_text('{"device_id": "other"}')
                    self.assertFalse(await check())
                    await server.close()
                    state.write_text('{"device_id": "mine"}')
                    self.assertFalse(await check())


class GameClosedTests(unittest.IsolatedAsyncioTestCase):
    async def test_closing_a_game_syncs_it_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict("os.environ", {"LOCALAPPDATA": tmp}):
                app = SaveSyncApp()
            app.store.add_peer("deck", "Deck", "token", address="127.0.0.1")
            entry = GameEntry(
                game_key="game", game_id="own", app_name="Game", save_path=tmp, install_dir=tmp
            )
            app.provider = mock.Mock()
            app.provider.list_games.return_value = [entry]
            app.provider.get.return_value = entry
            app.provider.note_opened.return_value = False
            app.engine = mock.Mock(sync_everywhere=mock.AsyncMock(return_value=[]))
            app._online = lambda: {"deck"}
            seen = iter([[str(Path(tmp) / "g.exe")], [str(Path(tmp) / "g.exe")]])
            opened = []

            def programs():
                opened.append(set(app.store.running_games))
                return next(seen, [])

            with mock.patch.object(running, "program_paths", programs), mock.patch(
                "savesync_win.app.WATCH_INTERVAL", 0.01
            ):
                watcher = asyncio.create_task(app._watch_games())
                await asyncio.sleep(0.4)
                watcher.cancel()
            self.assertIn({"game"}, opened)
            app.provider.note_opened.assert_called_once()
            app.engine.sync_everywhere.assert_awaited_once()
            self.assertEqual(app.engine.sync_everywhere.await_args.args[1], "game")


if __name__ == "__main__":
    unittest.main()
