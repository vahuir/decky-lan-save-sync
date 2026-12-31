"""Pairing by accepting the same number, and what someone in between can do."""

import asyncio
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from savesync import matching, protocol, tls  # noqa: E402
from savesync.pairing import party_id  # noqa: E402
from test_integration import Device  # noqa: E402


class MatchingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(tempfile.mkdtemp(prefix="savesync-match-"))
        self.addCleanup(shutil.rmtree, root, True)
        self.root = root
        patcher = mock.patch.object(matching, "POLL", 0.05)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.deck, self.pc = [
            Device(root / name, name, "linux", {"balatro": "Balatro"}) for name in ("deck", "pc")
        ]
        for device in (self.deck, self.pc):
            await device.start()
            self.addAsyncCleanup(device.stop)

    async def ask(self):
        return await self.deck.matcher.start("127.0.0.1", self.pc.port)

    async def settle(self, *devices):
        for _ in range(200):
            if not any(device.matcher.busy for device in devices or (self.deck, self.pc)):
                return
            await asyncio.sleep(0.02)
        self.fail("still pairing")

    def assert_unpaired(self):
        self.assertEqual((self.deck.store.peers, self.pc.store.peers), ({}, {}))

    async def test_both_accept_in_any_order(self):
        for first, second in ((self.deck, self.pc), (self.pc, self.deck)):
            with self.subTest(first=first.store.device_name):
                await self.ask()
                ours, theirs = self.deck.matcher.to_dict(), self.pc.matcher.to_dict()
                self.assertEqual(ours["number"], theirs["number"])
                self.assertRegex(ours["number"], r"^\d{6}$")
                self.assertEqual((ours["device_name"], theirs["device_name"]), ("pc", "deck"))
                first.matcher.answer(True)
                await asyncio.sleep(0.2)
                self.assert_unpaired()
                self.assertEqual(second.matcher.to_dict()["state"], "waiting")
                second.matcher.answer(True)
                await self.settle()
                [there], [here] = self.deck.store.peers.values(), self.pc.store.peers.values()
                self.assertEqual(there["token"], here["token"])
                self.assertEqual(there["fingerprint"], self.pc.store.identity.fingerprint)
                self.assertEqual(here["fingerprint"], self.deck.store.identity.fingerprint)
                self.assertEqual(self.deck.matcher.to_dict()["state"], "accepted")

                self.deck.write_save("balatro", "s", "x")
                self.assertTrue(
                    (await self.deck.engine.sync_game(self.deck.peer_record(self.pc), "balatro"))["ok"]
                )
                await self.deck.client.unpair(self.deck.peer_record(self.pc))
                self.assert_unpaired()

    async def test_both_accept_at_once(self):
        await self.ask()
        self.pc.matcher.answer(True)
        self.deck.matcher.answer(True)
        await self.settle()
        self.assertEqual((len(self.deck.store.peers), len(self.pc.store.peers)), (1, 1))

    async def test_either_can_decline(self):
        for who in (self.deck, self.pc):
            for other_accepted in (False, True):
                with self.subTest(who=who.store.device_name, other_accepted=other_accepted):
                    self.pc.matcher._turned_down.clear()
                    await self.ask()
                    other = self.pc if who is self.deck else self.deck
                    if other_accepted:
                        other.matcher.answer(True)
                        await asyncio.sleep(0.15)
                    who.matcher.answer(False)
                    await self.settle()
                    self.assert_unpaired()
                    self.assertEqual(self.deck.matcher.to_dict()["state"], "declined")
                    self.assertEqual(self.pc.matcher.to_dict()["state"], "declined")

    async def test_an_answer_cannot_be_changed(self):
        await self.ask()
        self.pc.matcher.answer(True)
        with self.assertRaises(protocol.ProtocolError):
            self.pc.matcher.answer(False)

    async def test_whoever_is_declined_has_to_wait(self):
        await self.ask()
        self.pc.matcher.answer(False)
        await self.settle()
        with self.assertRaisesRegex(protocol.ProtocolError, "Wait"):
            await self.ask()

    async def test_only_one_at_a_time(self):
        await self.ask()
        laptop = Device(self.root / "laptop", "laptop", "linux", {})
        await laptop.start()
        self.addAsyncCleanup(laptop.stop)
        with self.assertRaisesRegex(protocol.ProtocolError, "another one"):
            await laptop.matcher.start("127.0.0.1", self.pc.port)
        self.assertEqual(self.pc.matcher.to_dict()["device_name"], "deck")

    async def test_it_expires_without_an_answer(self):
        await self.ask()
        self.pc.matcher.answer(True)
        for device in (self.deck, self.pc):
            device.matcher.current.expires_at = time.time() - 1
        await self.settle()
        with self.assertRaises(protocol.ProtocolError):
            self.deck.matcher.answer(True)
        self.assert_unpaired()
        self.assertEqual(self.pc.matcher.to_dict()["state"], "expired")

    async def test_not_paired_if_the_other_goes_away_before_knowing(self):
        await self.ask()
        self.pc.matcher.answer(True)
        await asyncio.sleep(0.15)
        await self.pc.server.stop()
        self.deck.matcher.answer(True)
        self.deck.matcher.current.expires_at = time.time() + 0.3
        await self.settle(self.deck)
        self.assertEqual(self.deck.store.peers, {})

    async def test_someone_in_between_makes_the_numbers_differ(self):
        """Even an attacker that runs both exchanges by the rules, one inside the other."""
        attacker = tls.Identity(self.root / "attacker.pem")
        session = aiohttp.ClientSession()
        self.addAsyncCleanup(session.close)
        real = f"https://127.0.0.1:{self.pc.port}"

        async def forward(request):
            body = await request.json() if request.can_read_body else None
            if request.path == protocol.EP_MATCH:
                body["fingerprint"] = attacker.fingerprint
                # The commitment names who starts, so the attacker needs its own.
                body["commitment"] = matching.commitment(
                    party_id(attacker.fingerprint, body["device_id"]), b"n" * 32
                ).hex()
            elif request.path == protocol.EP_MATCH_REVEAL:
                body["nonce"] = (b"n" * 32).hex()
            async with session.request(
                request.method, real + request.path, json=body, ssl=False
            ) as answer:
                payload = await answer.json()
            if request.path == protocol.EP_MATCH_ANSWER:
                payload = {"accept": True}  # A lie: nobody has accepted there.
            return web.json_response(payload, status=answer.status)

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", forward)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=attacker.server_context)
        await site.start()

        await self.deck.matcher.start("127.0.0.1", site._server.sockets[0].getsockname()[1])
        ours, theirs = self.deck.matcher.to_dict(), self.pc.matcher.to_dict()
        self.assertNotEqual(ours["number"], theirs["number"])
        await asyncio.sleep(0.2)
        # Being told that the other side accepted is not enough.
        self.assertFalse(ours["accepted_here"])
        self.assert_unpaired()

    async def test_the_starter_cannot_pick_its_value_afterwards(self):
        """Or it could try values until the number is the one it wants."""
        body = {
            "device_id": "x", "fingerprint": "ab" * 32, "device_name": "x",
            "commitment": matching.commitment(party_id("ab" * 32, "x"), b"a" * 32).hex(),
        }
        async with aiohttp.ClientSession() as session:
            async def post(path, **data):
                url = f"https://127.0.0.1:{self.pc.port}{path}"
                async with session.post(url, json=data, ssl=False) as response:
                    return response.status, await response.json()

            _, answer = await post(protocol.EP_MATCH, **body)
            exchange = answer["exchange"]
            self.assertIsNone(self.pc.matcher.to_dict())  # Nothing to show yet.
            self.assertEqual((await post(protocol.EP_MATCH_ANSWER, exchange=exchange, accept=True))[0], 409)
            other = (b"b" * 32).hex()
            self.assertEqual((await post(protocol.EP_MATCH_REVEAL, exchange=exchange, nonce=other))[0], 409)
            good = (b"a" * 32).hex()
            self.assertEqual((await post(protocol.EP_MATCH_REVEAL, exchange=exchange, nonce=good))[0], 409)
            self.assertIsNone(self.pc.matcher.to_dict())

            for bad in (
                {**body, "commitment": "ab"}, {**body, "commitment": None},
                {**body, "device_id": "a:b"}, {**body, "fingerprint": 5}, {**body, "port": "x"}, {},
            ):
                with self.subTest(json.dumps(bad)[:60]):
                    self.assertEqual((await post(protocol.EP_MATCH, **bad))[0], 400)
            self.assertFalse(self.pc.matcher.busy)
        self.assert_unpaired()

    async def test_a_strangers_name_is_cleaned(self):
        self.deck.store.device_name = "PC\n\n\u202eevil " + "x" * 500
        await self.ask()
        shown = self.pc.matcher.to_dict()["device_name"]
        self.assertEqual(shown[:7], "PCevil ")
        self.assertEqual(len(shown), 60)


if __name__ == "__main__":
    unittest.main(verbosity=2)
