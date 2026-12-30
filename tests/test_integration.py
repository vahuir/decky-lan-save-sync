"""End-to-end sync between two live servers over loopback.

Stands up two complete devices (store + provider + server + client + engine),
pairs them, and drives real save data across a real socket. This is the test
that proves the pieces actually fit together.
"""

import asyncio
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import manifest as mf  # noqa: E402
from savesync import protocol  # noqa: E402
from savesync.client import SyncClient  # noqa: E402
from savesync.gamedb import GameDB  # noqa: E402
from savesync.manifest import build_manifest  # noqa: E402
from savesync.pairing import PairingManager  # noqa: E402
from savesync.provider import GameEntry  # noqa: E402
from savesync.rules import combine  # noqa: E402
from savesync.server import SyncServer  # noqa: E402
from savesync.state import Store  # noqa: E402
from savesync.syncengine import SyncEngine  # noqa: E402


class StubProvider:
    """A provider backed by a plain directory, standing in for Steam."""

    def __init__(self, store, save_root: Path, games):
        self.store = store
        self.save_root = Path(save_root)
        self._games = games  # {game_key: app_name}
        # Games Steam knows about but whose save folder never resolved -- a
        # redirected Proton prefix that does not exist, say.
        self.unresolved = set()
        # Counts only forced re-enumerations: the real GameProvider serves
        # refresh=False from a cache, so those are cheap. A refresh re-parses
        # shortcuts.vdf and re-runs the heuristic folder search for every game.
        self.sweeps = 0

    def list_games(self, refresh=False):
        if refresh:
            self.sweeps += 1
        entries = []
        for game_key, app_name in self._games.items():
            path = self.save_root / game_key
            manifest = build_manifest(path)
            if game_key in self.unresolved:
                entries.append(
                    GameEntry(
                        game_key=game_key,
                        app_name=app_name,
                        unresolved_reason="Launch options point at a missing prefix.",
                    )
                )
                continue
            entries.append(
                GameEntry(
                    game_key=game_key,
                    app_name=app_name,
                    save_path=str(path),
                    prefix_source="default",
                    save_source="db",
                    confidence=1.0,
                    enabled=bool(self.store.game(game_key).get("enabled", True)),
                    exists=path.is_dir(),
                    file_count=manifest.file_count,
                    total_size=manifest.total_size,
                )
            )
        return entries

    def get(self, game_key, refresh=False):
        # Forwards refresh exactly like the real GameProvider, so the sweep
        # counter reflects what would actually happen on a device.
        return next(
            (g for g in self.list_games(refresh) if g.game_key == game_key), None
        )

    def rules_for(self, game_key):
        return tuple(self.store.game(game_key)["excludes"])

    def manifest(self, game_key, refresh=False, rules=()):
        entry = self.get(game_key, refresh)
        if entry is None:
            return mf.Manifest()
        return build_manifest(
            Path(entry.save_path), rules=combine(self.rules_for(game_key), rules)
        )


class Device:
    """One complete device under test."""

    def __init__(self, root: Path, name: str, platform: str, games):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.saves = root / "saves"
        self.work = root / "work"
        self.saves.mkdir(exist_ok=True)
        self.work.mkdir(exist_ok=True)

        self.store = Store(root / "state.json", platform)
        self.store.device_name = name
        self.provider = StubProvider(self.store, self.saves, games)
        self.pairing = PairingManager()
        self.server = SyncServer(self.store, self.provider, self.pairing, self.work)
        self.client = SyncClient(self.store, self.provider, self.work)
        self.engine = SyncEngine(self.store, self.provider, self.client)
        self.port = 0

    async def start(self):
        self.port = await self.server.start(0, host="127.0.0.1")

    async def stop(self):
        await self.server.stop()

    def write_save(self, game_key: str, relpath: str, content: str):
        target = self.saves / game_key / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def read_save(self, game_key: str, relpath: str) -> str:
        return (self.saves / game_key / relpath).read_text()

    def save_digest(self, game_key: str) -> str:
        return build_manifest(self.saves / game_key).digest

    def peer_record(self, other: "Device"):
        peer = self.store.get_peer(other.store.device_id)
        if peer:
            peer["address"] = "127.0.0.1"
            peer["port"] = other.port
        return peer


class SyncIntegrationTests(unittest.IsolatedAsyncioTestCase):
    GAMES = {"balatro": "Balatro", "dead-cells": "Dead Cells"}

    async def asyncSetUp(self):
        self._tmp = tempfile.mkdtemp(prefix="savesync-it-")
        root = Path(self._tmp)
        self.deck = Device(root / "deck", "Steam Deck", "linux", self.GAMES)
        self.pc = Device(root / "pc", "Gaming PC", "windows", self.GAMES)
        await self.deck.start()
        await self.pc.start()

    async def asyncTearDown(self):
        await self.deck.stop()
        await self.pc.stop()
        shutil.rmtree(self._tmp, ignore_errors=True)

    async def _pair(self):
        """Deck displays a code; the PC submits it."""
        session = self.deck.pairing.start()
        peer = await self.pc.client.pair("127.0.0.1", self.deck.port, session.code)
        return peer

    # -- handshake ---------------------------------------------------------

    async def test_probe_reports_device_info(self):
        info = await self.pc.client.probe("127.0.0.1", self.deck.port)
        self.assertEqual(info["device_name"], "Steam Deck")
        self.assertEqual(info["platform"], "linux")
        self.assertEqual(info["protocol"], protocol.PROTOCOL_VERSION)

    async def test_pairing_establishes_mutual_records(self):
        peer = await self._pair()
        self.assertEqual(peer["name"], "Steam Deck")
        # Both sides now know each other.
        self.assertIsNotNone(self.pc.store.get_peer(self.deck.store.device_id))
        self.assertIsNotNone(self.deck.store.get_peer(self.pc.store.device_id))
        # And they agree on the shared token.
        self.assertEqual(
            self.pc.store.peer_token(self.deck.store.device_id),
            self.deck.store.peer_token(self.pc.store.device_id),
        )

    async def test_wrong_code_does_not_pair(self):
        session = self.deck.pairing.start()
        wrong = "000000" if session.code != "000000" else "111111"
        with self.assertRaises(Exception):
            await self.pc.client.pair("127.0.0.1", self.deck.port, wrong)
        self.assertEqual(self.pc.store.peers, {})

    async def test_unauthenticated_requests_are_refused(self):
        import aiohttp

        url = f"http://127.0.0.1:{self.deck.port}{protocol.EP_GAMES}"
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as response:
                self.assertEqual(response.status, 401)
            async with session.get(url, headers={"Authorization": "Bearer nope"}) as response:
                self.assertEqual(response.status, 401)

    # -- transfer ----------------------------------------------------------

    async def test_upload_pushes_local_save_to_peer(self):
        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "pc run in progress")
        peer = self.pc.peer_record(self.deck)

        result = await self.pc.engine.sync_game(peer, "balatro")

        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], protocol.DIRECTION_UPLOAD)
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), "pc run in progress")
        self.assertEqual(self.pc.save_digest("balatro"), self.deck.save_digest("balatro"))

    async def test_download_pulls_remote_save(self):
        await self._pair()
        self.deck.write_save("balatro", "save.jkr", "deck run")
        peer = self.pc.peer_record(self.deck)

        result = await self.pc.engine.sync_game(peer, "balatro")

        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], protocol.DIRECTION_DOWNLOAD)
        self.assertEqual(self.pc.read_save("balatro", "save.jkr"), "deck run")

    async def test_nested_save_structure_survives_round_trip(self):
        await self._pair()
        self.pc.write_save("dead-cells", "profiles/slot1/user.dat", "slot one")
        self.pc.write_save("dead-cells", "profiles/slot2/user.dat", "slot two")
        self.pc.write_save("dead-cells", "settings.cfg", "config")
        peer = self.pc.peer_record(self.deck)

        await self.pc.engine.sync_game(peer, "dead-cells")

        self.assertEqual(self.deck.read_save("dead-cells", "profiles/slot2/user.dat"), "slot two")
        self.assertEqual(self.pc.save_digest("dead-cells"), self.deck.save_digest("dead-cells"))

    async def test_in_sync_is_a_no_op(self):
        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "same")
        peer = self.pc.peer_record(self.deck)
        await self.pc.engine.sync_game(peer, "balatro")

        second = await self.pc.engine.sync_game(peer, "balatro")
        self.assertEqual(second["action"], "none")
        self.assertTrue(second["ok"])
        self.assertEqual(second["state"], mf.IN_SYNC)

    # -- conflicts ---------------------------------------------------------

    async def test_conflict_is_reported_and_writes_nothing(self):
        await self._pair()
        # Establish a common ancestor first.
        self.pc.write_save("balatro", "save.jkr", "shared base")
        peer = self.pc.peer_record(self.deck)
        await self.pc.engine.sync_game(peer, "balatro")

        # Now both sides diverge.
        self.pc.write_save("balatro", "save.jkr", "pc progress")
        self.deck.write_save("balatro", "save.jkr", "deck progress")

        result = await self.pc.engine.sync_game(peer, "balatro")

        self.assertEqual(result["state"], mf.CONFLICT)
        self.assertTrue(result["needs_user_choice"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["action"], "none")
        # Neither save was touched.
        self.assertEqual(self.pc.read_save("balatro", "save.jkr"), "pc progress")
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), "deck progress")

    async def test_conflict_resolved_keep_local(self):
        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "base")
        peer = self.pc.peer_record(self.deck)
        await self.pc.engine.sync_game(peer, "balatro")
        self.pc.write_save("balatro", "save.jkr", "pc wins")
        self.deck.write_save("balatro", "save.jkr", "deck loses")

        result = await self.pc.engine.sync_game(peer, "balatro", resolution="local")

        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], protocol.DIRECTION_UPLOAD)
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), "pc wins")

    async def test_conflict_resolved_keep_remote(self):
        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "base")
        peer = self.pc.peer_record(self.deck)
        await self.pc.engine.sync_game(peer, "balatro")
        self.pc.write_save("balatro", "save.jkr", "pc loses")
        self.deck.write_save("balatro", "save.jkr", "deck wins")

        result = await self.pc.engine.sync_game(peer, "balatro", resolution="remote")

        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], protocol.DIRECTION_DOWNLOAD)
        self.assertEqual(self.pc.read_save("balatro", "save.jkr"), "deck wins")

    async def test_first_link_with_both_populated_needs_a_choice(self):
        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "pc had a run")
        self.deck.write_save("balatro", "save.jkr", "deck had a run")
        peer = self.pc.peer_record(self.deck)

        result = await self.pc.engine.sync_game(peer, "balatro")
        self.assertEqual(result["state"], mf.CONFLICT)
        self.assertTrue(result["needs_user_choice"])

    # -- backups and bulk --------------------------------------------------

    async def test_overwritten_save_is_backed_up_first(self):
        from savesync.archive import list_backups

        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "about to be replaced")
        self.deck.write_save("balatro", "save.jkr", "incoming")
        peer = self.pc.peer_record(self.deck)

        await self.pc.engine.sync_game(peer, "balatro", resolution="remote")

        backups = list_backups(self.pc.work / "backups", "balatro")
        self.assertGreaterEqual(len(backups), 1, "a backup must exist before overwriting")

    async def test_sync_all_reports_synced_and_conflicts(self):
        await self._pair()
        peer = self.pc.peer_record(self.deck)
        # balatro: clean upload. dead-cells: divergent, so a conflict.
        self.pc.write_save("balatro", "save.jkr", "only on pc")
        self.pc.write_save("dead-cells", "user.dat", "pc side")
        self.deck.write_save("dead-cells", "user.dat", "deck side")

        summary = await self.pc.engine.sync_all([peer])

        synced_keys = {s["game_key"] for s in summary["synced"]}
        conflict_keys = {c["game_key"] for c in summary["conflicts"]}
        self.assertIn("balatro", synced_keys)
        self.assertIn("dead-cells", conflict_keys)
        self.assertEqual(summary["failures"], [])

    async def test_status_reports_remote_missing_game(self):
        await self._pair()
        peer = self.pc.peer_record(self.deck)
        self.deck.provider._games = {"balatro": "Balatro"}  # deck lacks dead-cells
        status = await self.pc.engine.status(peer, "dead-cells")
        self.assertEqual(status["state"], "remote_missing")

    async def test_status_reports_both_save_locations(self):
        """Each device needs the other's folder to show them side by side."""
        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "pc")
        self.deck.write_save("balatro", "save.jkr", "pc")
        peer = self.pc.peer_record(self.deck)

        status = await self.pc.engine.status(peer, "balatro")

        self.assertTrue(status["save_path"])
        self.assertTrue(status["remote_save_path"])
        self.assertNotEqual(status["save_path"], status["remote_save_path"])
        self.assertEqual(status["remote_platform"], "linux")

    async def test_unresolved_games_are_reported_not_dropped(self):
        """A game whose save folder never resolved used to vanish from the
        summary, making a broken setup look like a clean run."""
        await self._pair()
        self.pc.provider.unresolved.add("dead-cells")
        self.pc.write_save("balatro", "save.jkr", "pc")
        peer = self.pc.peer_record(self.deck)

        summary = await self.pc.engine.sync_all([peer])

        skipped = {item["game_key"] for item in summary["skipped"]}
        self.assertIn("dead-cells", skipped)
        reason = next(i["reason"] for i in summary["skipped"] if i["game_key"] == "dead-cells")
        self.assertIn("prefix", reason)

    async def test_status_all_sweeps_the_game_list_once(self):
        """status_all must not re-enumerate games once per game.

        A sweep re-parses shortcuts.vdf and re-runs the heuristic folder search
        for every game, so doing it per game is quadratic on a real device.
        """
        await self._pair()
        peer = self.pc.peer_record(self.deck)
        self.pc.write_save("balatro", "s.dat", "x")
        self.pc.write_save("dead-cells", "s.dat", "y")

        self.pc.provider.sweeps = 0
        statuses = (await self.pc.engine.status_all([peer]))["statuses"]

        self.assertEqual(len(statuses), len(self.GAMES))
        self.assertLessEqual(
            self.pc.provider.sweeps,
            2,
            f"status_all swept the game list {self.pc.provider.sweeps} times for "
            f"{len(self.GAMES)} games; it should sweep once",
        )

    async def test_sync_all_sweeps_the_game_list_once(self):
        await self._pair()
        peer = self.pc.peer_record(self.deck)
        self.pc.write_save("balatro", "s.dat", "x")
        self.pc.write_save("dead-cells", "s.dat", "y")

        self.pc.provider.sweeps = 0
        await self.pc.engine.sync_all([peer])

        self.assertLessEqual(
            self.pc.provider.sweeps,
            2,
            f"sync_all swept the game list {self.pc.provider.sweeps} times",
        )

    # -- leaving files out -------------------------------------------------

    async def _with_settings(self):
        """Both devices share a save but keep different settings."""
        await self._pair()
        self.pc.write_save("balatro", "save.jkr", "run")
        self.pc.write_save("balatro", "video.ini", "4k")
        self.deck.write_save("balatro", "video.ini", "800p")
        return self.pc.peer_record(self.deck)

    def _assert_settings_untouched(self):
        self.assertEqual(self.pc.read_save("balatro", "video.ini"), "4k")
        self.assertEqual(self.deck.read_save("balatro", "video.ini"), "800p")

    async def _round_trip(self, peer):
        first = await self.pc.engine.sync_game(peer, "balatro")
        self.assertEqual(first["action"], protocol.DIRECTION_UPLOAD)
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), "run")
        self._assert_settings_untouched()

        again = await self.pc.engine.sync_game(peer, "balatro")
        self.assertEqual(again["state"], mf.IN_SYNC)

        self.deck.write_save("balatro", "save.jkr", "deck progress")
        back = await self.pc.engine.sync_game(peer, "balatro")
        self.assertEqual(back["action"], protocol.DIRECTION_DOWNLOAD)
        self.assertEqual(self.pc.read_save("balatro", "save.jkr"), "deck progress")
        self._assert_settings_untouched()

    async def test_rules_on_the_initiating_device(self):
        peer = await self._with_settings()
        self.pc.store.set_game_rules("balatro", ["*.ini"])
        await self._round_trip(peer)

    async def test_rules_on_the_other_device_count_too(self):
        peer = await self._with_settings()
        self.deck.store.set_game_rules("balatro", ["*.ini"])
        await self._round_trip(peer)

    async def test_either_device_can_start_the_next_sync(self):
        peer = await self._with_settings()
        self.pc.store.set_game_rules("balatro", ["*.ini"])
        await self.pc.engine.sync_game(peer, "balatro")

        self.deck.write_save("balatro", "save.jkr", "deck progress")
        result = await self.deck.engine.sync_game(self.deck.peer_record(self.pc), "balatro")
        self.assertEqual(result["action"], protocol.DIRECTION_UPLOAD)
        self.assertEqual(self.pc.read_save("balatro", "save.jkr"), "deck progress")
        self._assert_settings_untouched()

    async def test_upload_to_a_version_without_rules_is_refused(self):
        """It would delete its copy of every file we leave out."""
        peer = await self._with_settings()
        self.pc.store.set_game_rules("balatro", ["*.ini"])
        detail = self.pc.client.remote_manifest_detail

        async def old_version(*args):
            manifest, envelope = await detail(*args)
            envelope.pop("excludes")
            return manifest.without(("*.ini",)), envelope

        self.pc.client.remote_manifest_detail = old_version
        with self.assertRaises(protocol.ProtocolError):
            await self.pc.engine.sync_game(peer, "balatro")
        self._assert_settings_untouched()

    async def test_invalid_rules_header_is_refused(self):
        import aiohttp

        peer = await self._with_settings()
        url = f"http://127.0.0.1:{self.deck.port}/api/v1/games/balatro/archive"
        headers = {"Authorization": f"Bearer {peer['token']}", protocol.HEADER_RULES: "{nope"}
        async with aiohttp.ClientSession() as session:
            async with session.post(url, data=b"", headers=headers) as response:
                self.assertEqual(response.status, 400)
        self._assert_settings_untouched()

    async def test_game_turned_off_on_either_device_never_syncs(self):
        await self._pair()
        peer = self.pc.peer_record(self.deck)
        self.pc.write_save("balatro", "save.jkr", "pc")
        self.deck.write_save("balatro", "save.jkr", "deck")
        for device, state in ((self.pc, "unavailable"), (self.deck, "remote_missing")):
            with self.subTest(device.store.device_name):
                device.store.set_game_enabled("balatro", False)
                for resolution in (None, "local", "remote"):
                    result = await self.pc.engine.sync_game(peer, "balatro", resolution)
                    self.assertEqual((result["ok"], result["state"]), (False, state))
                    self.assertIn("turned off", result["reason"])
                device.store.set_game_enabled("balatro", True)
        self.assertEqual(self.pc.read_save("balatro", "save.jkr"), "pc")
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), "deck")

    async def test_archives_of_a_game_turned_off_are_refused(self):
        """Covers a peer that skips the manifest, or turning it off mid-sync."""
        await self._pair()
        peer = self.pc.peer_record(self.deck)
        self.pc.write_save("balatro", "save.jkr", "pc")
        self.deck.write_save("balatro", "save.jkr", "deck")
        self.deck.store.set_game_enabled("balatro", False)
        for transfer in (self.pc.client.upload, self.pc.client.download):
            with self.assertRaises(protocol.ProtocolError):
                await transfer(peer, "balatro")
        self.assertEqual(self.pc.read_save("balatro", "save.jkr"), "pc")
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), "deck")

    async def test_unpair_removes_access(self):
        await self._pair()
        peer = self.pc.peer_record(self.deck)
        self.assertTrue(await self.pc.client.unpair(peer))
        self.assertEqual(self.pc.store.peers, {})
        self.assertEqual(self.deck.store.peers, {})



class SeveralDevicesTests(unittest.IsolatedAsyncioTestCase):
    """Three devices, all paired with each other."""

    GAMES = {"balatro": "Balatro", "dead-cells": "Dead Cells"}

    async def asyncSetUp(self):
        self._tmp = tempfile.mkdtemp(prefix="savesync-many-")
        self.deck, self.pc, self.laptop = self.devices = [
            Device(Path(self._tmp) / name, name, "linux", self.GAMES)
            for name in ("deck", "pc", "laptop")
        ]
        for device in self.devices:
            await device.start()
        for one, other in ((0, 1), (0, 2), (1, 2)):
            code = self.devices[other].pairing.start().code
            await self.devices[one].client.pair("127.0.0.1", self.devices[other].port, code)

    async def asyncTearDown(self):
        for device in self.devices:
            await device.stop()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def write(self, device, content, game="balatro"):
        device.write_save(game, "save.jkr", content)

    async def sync(self, device, *others, **options):
        """Sync from a device, by default with both others; states by name."""
        others = others or [d for d in self.devices if d is not device]
        results = await device.engine.sync_everywhere(
            [device.peer_record(other) for other in others], "balatro", **options
        )
        return {r["peer_name"]: r["action"] if r["ok"] else r["state"] for r in results}

    def assertSaves(self, *expected):
        self.assertEqual([d.read_save("balatro", "save.jkr") for d in self.devices], list(expected))

    async def start_in_step(self):
        self.write(self.deck, "v1")
        await self.sync(self.deck)
        await self.sync(self.pc, self.laptop)
        self.assertSaves("v1", "v1", "v1")

    async def test_every_device_gets_the_save(self):
        self.write(self.deck, "v1")
        self.assertEqual(await self.sync(self.deck), {"pc": "upload", "laptop": "upload"})
        self.assertSaves("v1", "v1", "v1")

    async def test_a_newer_save_reaches_the_devices_already_visited(self):
        for source, others in (
            (self.laptop, (self.pc, self.laptop)),
            (self.laptop, (self.laptop, self.pc)),
        ):
            with self.subTest([d.store.device_name for d in others]):
                await self.start_in_step()
                self.write(source, "v2")
                result = await self.sync(self.deck, *others)
                self.assertEqual(result, {"pc": "upload", "laptop": "download"})
                self.assertSaves("v2", "v2", "v2")

    async def test_no_false_conflict_when_the_peer_is_behind(self):
        await self.start_in_step()
        self.write(self.deck, "v2")
        await self.sync(self.deck)
        # The PC and the laptop both have v2, but never compared it.
        self.write(self.pc, "v3")
        self.assertEqual(await self.sync(self.pc, self.laptop), {"laptop": "upload"})
        self.assertEqual(self.laptop.read_save("balatro", "save.jkr"), "v3")

    async def test_no_false_conflict_when_we_are_behind(self):
        await self.start_in_step()
        self.write(self.deck, "v2")
        await self.sync(self.deck)
        self.write(self.pc, "v3")
        self.assertEqual(await self.sync(self.laptop, self.pc), {"pc": "download"})
        self.assertEqual(self.laptop.read_save("balatro", "save.jkr"), "v3")

    async def test_no_false_conflict_after_others_downloaded_from_us(self):
        await self.start_in_step()
        self.write(self.deck, "v2")
        await self.sync(self.pc, self.deck)
        await self.sync(self.laptop, self.deck)
        self.write(self.deck, "v3")
        self.assertEqual(await self.sync(self.deck), {"pc": "upload", "laptop": "upload"})
        self.write(self.pc, "v4")
        self.assertEqual(await self.sync(self.laptop, self.pc), {"pc": "download"})

    async def test_no_false_conflict_whoever_starts(self):
        """Only the starting device records an agreement when nothing moves."""
        for starter, other in ((self.pc, self.laptop), (self.laptop, self.pc)):
            for player in (self.pc, self.laptop):
                with self.subTest(starter=starter.store.device_name, player=player.store.device_name):
                    await self.start_in_step()
                    self.write(self.deck, "v2")
                    await self.sync(self.deck)
                    self.write(player, "v3")
                    expected = "upload" if player is starter else "download"
                    result = await self.sync(starter, other)
                    self.assertEqual(result, {other.store.device_name: expected})
                    # Start over from a clean, agreed state.
                    for device in self.devices:
                        self.write(device, "v1")
                        for game in device.store.all_games().values():
                            game["last_sync"], game["held"] = {}, []

    async def test_real_conflicts_still_ask(self):
        await self.start_in_step()
        self.write(self.deck, "v2")
        await self.sync(self.deck)
        self.write(self.pc, "pc plays")
        self.write(self.laptop, "laptop plays")
        self.assertEqual(await self.sync(self.pc, self.laptop), {"laptop": "conflict"})
        self.assertEqual(await self.sync(self.laptop, self.pc), {"pc": "conflict"})
        self.assertSaves("v2", "pc plays", "laptop plays")

    async def test_going_back_to_an_old_save_is_not_undone(self):
        await self.start_in_step()
        self.write(self.deck, "v2")
        await self.sync(self.deck)
        await self.sync(self.pc, self.laptop)
        self.write(self.pc, "v1")  # A backup, restored by hand.
        self.write(self.laptop, "v3")
        self.assertEqual(await self.sync(self.pc, self.laptop), {"laptop": "conflict"})
        self.assertEqual(await self.sync(self.laptop, self.pc), {"pc": "conflict"})

    async def test_one_answer_settles_a_conflict_everywhere(self):
        for choice, winner in (("local", "deck plays"), ("remote", "pc plays")):
            with self.subTest(choice):
                await self.start_in_step()
                self.write(self.pc, "pc plays")
                await self.sync(self.pc, self.laptop)
                self.write(self.deck, "deck plays")
                self.assertEqual(
                    await self.sync(self.deck), {"pc": "conflict", "laptop": "conflict"}
                )
                result = await self.sync(
                    self.deck, resolution=choice, resolution_peer=self.pc.store.device_id
                )
                self.assertNotIn("conflict", result.values())
                self.assertSaves(winner, winner, winner)
                for device in self.devices:
                    self.write(device, "v1")

    async def test_a_failed_answer_is_asked_again(self):
        await self.start_in_step()
        self.write(self.pc, "pc plays")
        self.write(self.deck, "deck plays")
        peer = self.deck.peer_record(self.pc)
        with mock.patch.object(
            self.deck.client, "download", side_effect=protocol.PeerUnavailable("gone")
        ):
            await self.sync(self.deck, self.pc, resolution="remote",
                            resolution_peer=peer["device_id"])
        self.assertEqual(await self.sync(self.deck, self.pc), {"pc": "conflict"})

    async def test_a_device_that_is_off_does_not_stop_the_rest(self):
        self.write(self.deck, "v1")
        self.write(self.deck, "v1", "dead-cells")
        peers = [self.deck.peer_record(d) for d in (self.pc, self.laptop)]
        await self.pc.stop()
        self.assertEqual(await self.sync(self.deck), {"laptop": "upload", "pc": "offline"})

        summary = await self.deck.engine.sync_all(peers)
        self.assertEqual(summary["offline"], ["pc"])
        self.assertEqual([s["game_key"] for s in summary["synced"]], ["dead-cells"])
        self.assertEqual(summary["failures"], [])

        status = await self.deck.engine.status_all(peers)
        self.assertEqual(status["offline"], [self.pc.store.device_id])
        self.assertEqual({s["peer_name"] for s in status["statuses"]}, {"laptop"})

    async def test_sync_all_covers_every_device(self):
        self.write(self.deck, "v1")
        self.write(self.laptop, "x", "dead-cells")
        peers = [self.deck.peer_record(d) for d in (self.pc, self.laptop)]
        summary = await self.deck.engine.sync_all(peers)
        self.assertEqual((summary["conflicts"], summary["failures"]), ([], []))
        self.assertSaves("v1", "v1", "v1")
        for device in self.devices:
            self.assertEqual(device.read_save("dead-cells", "save.jkr"), "x")


if __name__ == "__main__":
    unittest.main(verbosity=2)
