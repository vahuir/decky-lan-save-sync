"""The storage, with devices that need not ever be on at the same time."""

import asyncio
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import aiohttp
from yarl import URL

ROOT = Path(__file__).resolve().parents[1]
for folder in ("storage", "py_modules", "tests"):
    sys.path.insert(0, str(ROOT / folder))

from savesync import exclusions  # noqa: E402
from savesync.state import Store  # noqa: E402
from savesync.discovery import DiscoveredPeer  # noqa: E402
from savesync.protocol import EP_INFO, ProtocolError  # noqa: E402
from savesync_storage import app as storage_app  # noqa: E402
from savesync_storage import cli  # noqa: E402
from savesync_storage.app import StorageApp  # noqa: E402
from test_integration import Device  # noqa: E402

ANA, LUIS = "111.steam-10", "222.steam-10"
SHORTCUT = "111.shortcut-dead-cells"


class StorageTests(unittest.IsolatedAsyncioTestCase):
    GAMES = {ANA: "Balatro", LUIS: "Balatro", SHORTCUT: "Dead Cells"}

    async def asyncSetUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="LANSaveSync-storage-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        self.data = tmp / "data"
        self.hub = StorageApp(self.data, name="hub")
        self.hub.store.set_setting("port", 0)
        # Without the network discovery, tests say who is around.
        self.around = set()
        self.hub._online = lambda: {d.store.device_id for d in self.around}
        await self.hub.start(discover=False)
        self.addAsyncCleanup(self.hub.stop)

        self.deck, self.pc = self.devices = [
            Device(tmp / name, name, "linux", dict(self.GAMES)) for name in ("deck", "pc")
        ]
        for device in self.devices:
            await device.start()
            self.addAsyncCleanup(device.stop)
            code = device.pairing.start().code
            await self.hub.client.pair("127.0.0.1", device.port, code)
            device.store.touch_peer(self.hub.store.device_id, port=self.hub.server.port)
            self.assertEqual(
                device.store.peers[self.hub.store.device_id]["kind"], "storage"
            )
            self.hub.store.touch_peer(device.store.device_id, "127.0.0.1", device.port)

    async def sync(self, device, game=ANA, **options):
        """Only the device and the storage are on."""
        peer = {**device.store.get_peer(self.hub.store.device_id), "port": self.hub.server.port}
        [result] = await device.engine.sync_everywhere([peer], game, **options)
        return result["action"] if result["ok"] else result["state"]

    def write(self, device, content, game=ANA):
        device.write_save(game, "save.dat", content)

    def kept(self, game=ANA):
        return self.data.joinpath("saves", *game.split("."), "save.dat").read_text()

    async def command(self, *argv):
        """Run a command the way a terminal would, against the live storage."""
        out, err = io.StringIO(), io.StringIO()

        def call():
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                return cli.main(["--data", str(self.data), *argv])

        code = await asyncio.to_thread(call)
        return code, out.getvalue() + err.getvalue()

    # -- keeping and handing out saves ----------------------------------------

    async def test_a_save_travels_between_devices_never_on_together(self):
        self.write(self.deck, "v1")
        self.assertEqual(await self.sync(self.deck), "upload")
        self.assertEqual(self.kept(), "v1")
        self.assertEqual(await self.sync(self.pc), "download")
        self.write(self.pc, "v2")
        self.assertEqual(await self.sync(self.pc), "upload")
        self.assertEqual(await self.sync(self.deck), "download")
        self.assertEqual(self.deck.read_save(ANA, "save.dat"), "v2")

    async def test_users_do_not_mix(self):
        self.write(self.deck, "ana")
        self.write(self.pc, "luis", LUIS)
        self.assertEqual(await self.sync(self.deck), "upload")
        self.assertEqual(await self.sync(self.pc, LUIS), "upload")
        self.assertEqual((self.kept(), self.kept(LUIS)), ("ana", "luis"))
        self.assertEqual(await self.sync(self.deck, LUIS), "download")
        self.assertEqual(self.deck.read_save(ANA, "save.dat"), "ana")
        self.assertEqual(self.deck.read_save(LUIS, "save.dat"), "luis")

    async def test_conflicts_wait_for_the_user_on_a_device(self):
        self.write(self.deck, "v1")
        await self.sync(self.deck)
        await self.sync(self.pc)
        self.write(self.deck, "deck")
        self.write(self.pc, "pc")
        await self.sync(self.deck)
        self.assertEqual(await self.sync(self.pc), "conflict")
        self.assertEqual((self.kept(), self.pc.read_save(ANA, "save.dat")), ("deck", "pc"))
        self.assertEqual(await self.sync(self.pc, resolution="local"), "upload")
        self.assertEqual(await self.sync(self.deck), "download")

    async def test_a_game_nobody_has_yet_leaves_no_trace(self):
        self.assertEqual(await self.sync(self.deck), "none")
        self.assertFalse((self.data / "saves").exists())
        self.assertEqual(self.hub.provider.list_games(), [])

    async def test_survives_a_restart(self):
        self.write(self.deck, "v1")
        await self.sync(self.deck)
        again = StorageApp(self.data)
        [game] = again.provider.list_games()
        self.assertEqual((game.game_key, game.app_name), (ANA, "Balatro"))
        self.assertEqual(again.store.device_id, self.hub.store.device_id)

    # -- passing them on --------------------------------------------------------

    async def pass_on(self):
        await asyncio.wait_for(asyncio.gather(*self.hub._passing.values()), 20)

    async def test_what_arrives_goes_to_the_others_that_are_on(self):
        self.around = {self.deck, self.pc}
        self.write(self.deck, "v1")
        with mock.patch.object(storage_app, "PASS_ON_DELAY", 0.05):
            await self.sync(self.deck)
            await self.pass_on()
        self.assertEqual(self.pc.read_save(ANA, "save.dat"), "v1")

    async def test_a_game_open_on_a_device_is_not_touched(self):
        self.write(self.deck, "v1")
        await self.sync(self.deck)
        await self.sync(self.pc)
        self.around = {self.deck, self.pc}
        self.pc.store.running_games = {ANA}
        self.write(self.deck, "v2")
        with mock.patch.object(storage_app, "PASS_ON_DELAY", 0.05):
            await self.sync(self.deck)
            await self.pass_on()
        self.assertEqual((self.kept(), self.pc.read_save(ANA, "save.dat")), ("v2", "v1"))

    async def test_a_busy_device_is_tried_again(self):
        self.around = {self.deck, self.pc}
        self.write(self.deck, "v1")
        with mock.patch.object(storage_app, "PASS_ON_DELAY", 0.4):
            with self.pc.store.transferring(ANA, writing=False):
                await self.sync(self.deck)
                await asyncio.sleep(0.7)
                self.assertFalse((self.pc.saves / ANA).exists())
            await self.pass_on()
        self.assertEqual(self.pc.read_save(ANA, "save.dat"), "v1")

    # -- hostile or broken requests ---------------------------------------------

    async def test_a_key_cannot_leave_the_folder(self):
        peer = self.deck.store.get_peer(self.hub.store.device_id)
        headers = {"Authorization": f"Bearer {peer['token']}"}
        base = f"https://127.0.0.1:{self.hub.server.port}/api/v1/games/"
        before = {p for p in self.data.parent.rglob("*")}
        async with aiohttp.ClientSession(headers=headers) as session:
            for key in ("..%2F..%2Fx", "111.shortcut-..%2F..%2Fx", "111.steam-10%2F..", "balatro",
                        "111.steam-10%5C..", "C:%5Cx"):
                url = URL(f"{base}{key}/archive", encoded=True)
                with self.subTest(key):
                    async with session.post(url, data=b"x", ssl=False) as response:
                        self.assertEqual(response.status, 404)
                    async with session.get(url, ssl=False) as response:
                        self.assertEqual(response.status, 404)
        self.assertEqual({p for p in self.data.parent.rglob("*")}, before)

    async def test_control_needs_the_key(self):
        port = self.hub._control.addresses[0][1]
        async with aiohttp.ClientSession() as session:
            async with session.post(f"http://127.0.0.1:{port}/pair", json={}) as response:
                self.assertEqual(response.status, 401)
            async with session.get(
                f"https://127.0.0.1:{self.hub.server.port}{EP_INFO}", ssl=False
            ) as response:
                self.assertEqual(response.status, 200)

    # -- commands ---------------------------------------------------------------

    async def test_restoring_a_version_reaches_the_devices(self):
        for content in ("v1", "v2", "v3"):
            self.write(self.deck, content)
            await self.sync(self.deck)
        await self.sync(self.pc)
        code, text = await self.command("versions", "balatro")
        versions = [line.split()[0] for line in text.splitlines()[1:]]
        self.assertEqual((code, len(versions)), (0, 2))

        code, text = await self.command("restore", "Balatro", versions[-1])
        self.assertEqual(code, 0, text)
        self.assertEqual(self.kept(), "v1")
        for device in self.devices:
            self.assertEqual(await self.sync(device), "download")
            self.assertEqual(device.read_save(ANA, "save.dat"), "v1")
        # The version it replaced can be brought back as well.
        _, text = await self.command("versions", ANA)
        self.assertEqual(len(text.splitlines()), 4)

    async def test_leaving_a_file_out_deletes_it_only_from_the_storage(self):
        def settings():
            return [d.read_save(ANA, "Settings.json") for d in self.devices]

        self.deck.write_save(ANA, "Settings.json", "old")
        self.write(self.deck, "v1")
        await self.sync(self.deck)
        await self.sync(self.pc)
        self.write(self.pc, "v2")  # Played before hearing of the rule.
        exclusions.choose(self.deck.store, self.deck.provider, ANA, ("Settings.json",))
        self.deck.write_save(ANA, "Settings.json", "deck")
        self.pc.write_save(ANA, "Settings.json", "pc")

        self.assertEqual(await self.sync(self.deck), "none")
        folder = self.data.joinpath("saves", *ANA.split("."))
        self.assertEqual([f.name for f in folder.iterdir()], ["save.dat"])
        self.assertEqual(await self.sync(self.pc), "upload")
        self.assertEqual(await self.sync(self.deck), "download")
        self.assertEqual((settings(), self.kept()), (["deck", "pc"], "v2"))

        # A version that still had the file gives back the save, not the settings.
        _, text = await self.command("versions", ANA)
        oldest = text.splitlines()[-1].split()[0]
        self.assertEqual((await self.command("restore", ANA, oldest))[0], 0)
        self.assertEqual([f.name for f in folder.iterdir()], ["save.dat"])
        for device in self.devices:
            self.assertEqual(await self.sync(device), "download")
        self.assertEqual((settings(), self.kept()), (["deck", "pc"], "v1"))

    async def test_commands(self):
        self.write(self.deck, "v1")
        self.write(self.deck, "v1", LUIS)
        await self.sync(self.deck)
        await self.sync(self.deck, LUIS)
        code, text = await self.command("games")
        self.assertEqual(code, 0)
        self.assertIn("Balatro", text)
        code, text = await self.command("versions", "Balatro")
        self.assertEqual(code, 1)
        self.assertIn(LUIS, text)
        self.assertIn("deck", (await self.command("status"))[1])
        self.assertEqual((await self.command("restore", ANA, "../state"))[0], 1)
        self.assertEqual((await self.command("forget", "deck"))[0], 0)
        self.assertEqual({p["name"] for p in self.hub.store.peers.values()}, {"pc"})
        self.assertEqual((await self.command("run"))[0], 1)

    def announce(self, *devices):
        """What the network discovery would have found."""
        self.hub.discovery = mock.Mock(stop=mock.AsyncMock())
        self.hub.discovery.get.return_value = None
        self.hub.discovery.peers.return_value = [
            DiscoveredPeer(d.store.device_id, d.store.device_name, "linux", "127.0.0.1", d.port)
            for d in devices
        ]

    async def test_a_device_is_added_with_the_code_it_shows(self):
        for device in self.devices:
            self.hub.store.remove_peer(device.store.device_id)
            device.store.remove_peer(self.hub.store.device_id)
        self.announce(*self.devices)
        code, text = await self.command("pair", "123456")
        self.assertEqual(code, 1)
        self.assertIn("no device around is showing a code", text)

        shown = self.deck.pairing.start().code
        wrong = "000000" if shown != "000000" else "111111"
        self.assertEqual((await self.command("pair", wrong))[0], 1)
        self.assertEqual((self.hub.store.peers, self.deck.store.peers), ({}, {}))
        code, text = await self.command("pair", shown)
        self.assertEqual((code, text.strip()), (0, "Paired with deck."))
        self.assertEqual([p["name"] for p in self.hub.store.peers.values()], ["deck"])
        self.assertEqual([p["kind"] for p in self.deck.store.peers.values()], ["storage"])

    async def test_several_devices_showing_a_code(self):
        self.announce(*self.devices)
        self.deck.pairing.start()
        shown = self.pc.pairing.start().code
        code, text = await self.command("pair", shown)
        self.assertEqual(code, 1)
        self.assertIn(f"pc (127.0.0.1:{self.pc.port})", text)
        code, _ = await self.command("pair", shown, "--address", f"127.0.0.1:{self.pc.port}")
        self.assertEqual(code, 0)
        self.assertEqual((await self.command("pair", "1", "--address", "x:y"))[0], 1)

    async def test_nobody_gets_in_from_the_other_side(self):
        """The storage has no screen, so whoever runs it has to add each device."""
        stranger = Device(self.data.parent / "stranger", "stranger", "linux", {})
        await stranger.start()
        self.addAsyncCleanup(stranger.stop)
        port, before = self.hub.server.port, set(self.hub.store.peers)
        with self.assertRaisesRegex(ProtocolError, "from the storage itself"):
            await stranger.matcher.start("127.0.0.1", port)
        with self.assertRaises(ProtocolError):
            await stranger.client.pair("127.0.0.1", port, "123456")
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"https://127.0.0.1:{port}/api/v1/match", json={}, ssl=False
            ) as response:
                self.assertEqual(response.status, 403)
        self.assertEqual(set(self.hub.store.peers), before)

    async def test_commands_say_when_nothing_is_running(self):
        await self.hub.stop()
        code, text = await self.command("status")
        self.assertEqual(code, 1)
        self.assertIn("the storage is not running", text)

    # -- linking ------------------------------------------------------------------

    async def test_offers_games_from_other_sources_to_link_with(self):
        self.write(self.deck, "x", SHORTCUT)
        await self.sync(self.deck, SHORTCUT)
        del self.pc.provider._games[SHORTCUT]
        self.pc.provider._games["111.steam-588650"] = "Dead Cells"
        real = self.pc.provider.list_games

        def list_games(refresh=False):
            games = real(refresh)
            for game in games:
                game.user_id, game.game_id = game.game_key.split(".")
                game.name_key = "dead-cells"
            return games

        self.pc.provider.list_games = list_games
        peer = self.pc.store.get_peer(self.hub.store.device_id)
        options = await self.pc.client.link_options([peer], "111.steam-588650")
        self.assertEqual(
            options, [{"game": "shortcut-dead-cells", "app_name": "Dead Cells", "devices": ["hub"]}]
        )


class OldRulesTests(unittest.TestCase):
    def test_the_list_each_device_had_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps({"games": {"g": {"excludes": ["*.ini"], "last_sync": {}}}}))
            self.assertEqual(Store(path, "linux").rules("g"), ("*.ini",))


class KindTests(unittest.TestCase):
    def test_a_paired_device_is_kept_as_it_describes_itself(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state.json", "windows")
            store.add_peer("hub", "Mac hub", "token", "mac", fingerprint="ab" * 32)
            seen = DiscoveredPeer("hub", "Mac storage", "mac", "10.0.0.2", 1, kind="storage")
            store.meet_peer(seen)
            peer = Store(Path(folder) / "state.json", "windows").peers["hub"]
            self.assertEqual((peer["name"], peer["kind"]), ("Mac storage", "storage"))
            self.assertEqual(peer["token"], "token")
            store.meet_peer(DiscoveredPeer("stranger", "X", "mac", "10.0.0.3", 1))
            self.assertEqual(set(store.peers), {"hub"})


class FolderTests(unittest.TestCase):
    def test_default_folder(self):
        with mock.patch.dict("os.environ"):
            cli.os.environ.pop("SAVESYNC_STORAGE_DATA", None)
            self.assertEqual(cli.default_data(), Path.home() / "LANSaveSync-storage")
            cli.os.environ["SAVESYNC_STORAGE_DATA"] = "/data"
            self.assertEqual(cli.default_data(), Path("/data"))


if __name__ == "__main__":
    unittest.main()
