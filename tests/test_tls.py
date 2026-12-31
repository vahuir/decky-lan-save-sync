"""What someone on the same network can see and do."""

import asyncio
import json
import os
import shutil
import ssl
import stat
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from savesync import protocol, tls  # noqa: E402
from savesync.state import Store  # noqa: E402
from test_integration import Device  # noqa: E402

SECRET = "the contents of a save " * 50


class IdentityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "new" / "device.pem"

    def test_is_kept(self):
        first = tls.Identity(self.path)
        self.assertTrue(tls.is_fingerprint(first.fingerprint))
        self.assertEqual(tls.Identity(self.path).fingerprint, first.fingerprint)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["device.pem"])

    def test_every_device_has_its_own(self):
        other = self.path.with_name("other.pem")
        self.assertNotEqual(tls.Identity(self.path).fingerprint, tls.Identity(other).fingerprint)

    def test_a_broken_file_is_replaced(self):
        self.path.parent.mkdir()
        for content in ("", "junk", "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"):
            self.path.write_text(content)
            with self.subTest(content[:10]):
                self.assertTrue(tls.is_fingerprint(tls.Identity(self.path).fingerprint))

    @unittest.skipIf(os.name == "nt", "Windows keeps the profile private instead")
    def test_only_the_owner_can_read_the_key(self):
        tls.Identity(self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_certificates_are_always_valid(self):
        """Numbers are encoded differently depending on their first bits."""
        for _ in range(30):
            self.path.unlink(missing_ok=True)
            tls.Identity(self.path)

    def test_the_key_stays_out_of_the_state(self):
        store = Store(self.path.with_name("state.json"), "linux")
        self.assertTrue(store.identity.fingerprint)
        store.save()
        self.assertNotIn("PRIVATE", store.path.read_text())

    def test_pairings_without_a_certificate_are_dropped(self):
        store = Store(self.path.with_name("state.json"), "linux")
        store.add_peer("old", "Old", "token")
        store.add_peer("new", "New", "token", fingerprint="ab" * 32)
        self.assertEqual(set(Store(store.path, "linux").peers), {"new"})


class Relay:
    """Someone in between who passes on whatever arrives, and keeps a copy."""

    def __init__(self, port):
        self.target = port
        self.seen = b""

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc):
        self._server.close()

    async def _serve(self, reader, writer):
        far_reader, far_writer = await asyncio.open_connection("127.0.0.1", self.target)

        async def copy(source, target):
            try:
                while True:
                    data = await source.read(65536)
                    if not data:
                        break
                    self.seen += data
                    target.write(data)
                    await target.drain()
            except (ConnectionError, OSError):
                pass
            finally:
                target.close()

        await asyncio.gather(copy(reader, far_writer), copy(far_reader, writer))


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    GAMES = {"balatro": "Balatro"}

    async def asyncSetUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="savesync-tls-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.deck, self.pc = [
            Device(self.root / name, name, "linux", self.GAMES) for name in ("deck", "pc")
        ]
        for device in (self.deck, self.pc):
            await device.start()
            self.addAsyncCleanup(device.stop)

    async def pair(self, port=None):
        code = self.deck.pairing.start().code
        return await self.pc.client.pair("127.0.0.1", port or self.deck.port, code)

    async def test_nothing_readable_crosses_the_network(self):
        async with Relay(self.deck.port) as relay:
            code = self.deck.pairing.start().code
            peer = await self.pc.client.pair("127.0.0.1", relay.port, code)
            self.pc.write_save("balatro", "save.jkr", SECRET)
            result = await self.pc.engine.sync_game(peer, "balatro")
            self.assertTrue(result["ok"], result)
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), SECRET)
        self.assertGreater(len(relay.seen), 1000)
        for secret in (code, peer["token"], "Bearer", "balatro", "save.jkr", "/api/v1"):
            self.assertNotIn(secret.encode(), relay.seen)

    async def test_the_token_never_crosses_not_even_encrypted(self):
        said = []
        original = web.json_response

        def record(data, **options):
            said.append(json.dumps(data))
            return original(data, **options)

        with unittest.mock.patch.object(web, "json_response", record):
            peer = await self.pair()
        self.assertTrue(said)
        self.assertNotIn(peer["token"], "".join(said))
        self.assertEqual(self.deck.store.peer_token(self.pc.store.device_id), peer["token"])

    async def test_both_sides_keep_the_other_certificate(self):
        peer = await self.pair()
        self.assertEqual(peer["fingerprint"], self.deck.store.identity.fingerprint)
        [back] = self.deck.store.peers.values()
        self.assertEqual(back["fingerprint"], self.pc.store.identity.fingerprint)
        # So the one that showed the code can start a sync as well.
        self.assertTrue(await self.deck.client.probe(self.deck.peer_record(self.pc)))

    async def impostor(self):
        """A server with its own certificate that records what it is sent."""
        heard = []

        async def handler(request):
            heard.append((request.path, dict(request.headers), await request.read()))
            return web.json_response(
                protocol.info_payload(self.deck.store) if request.path == protocol.EP_INFO else {}
            )

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        identity = tls.Identity(self.root / "impostor.pem")
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=identity.server_context)
        await site.start()
        return site._server.sockets[0].getsockname()[1], heard

    async def test_an_impostor_is_told_nothing(self):
        """Announcing oneself as a paired device used to be enough to get its token."""
        peer = await self.pair()
        port, heard = await self.impostor()
        peer["port"] = port
        self.pc.write_save("balatro", "save.jkr", SECRET)
        client = self.pc.client
        for ask in (
            client.probe(peer), client.remote_games(peer), client.running_games(peer),
            client.remote_manifest(peer, "balatro"), client.upload(peer, "balatro"),
            client.download(peer, "balatro"),
        ):
            with self.assertRaisesRegex(protocol.IdentityError, "not the one you paired"):
                await ask
        [result] = await self.pc.engine.sync_everywhere([peer], "balatro")
        self.assertFalse(result["ok"])
        self.assertEqual(heard, [])

    async def test_an_impostor_does_not_stop_the_other_devices(self):
        peer = await self.pair()
        port, _ = await self.impostor()
        fake = {**peer, "device_id": "fake", "port": port, "fingerprint": "ab" * 32}
        self.pc.write_save("balatro", "save.jkr", SECRET)
        await self.pc.engine.sync_everywhere([fake, peer], "balatro")
        self.assertEqual(self.deck.read_save("balatro", "save.jkr"), SECRET)

    async def test_the_code_cannot_be_relayed(self):
        """An active attacker who passes the pairing on between both devices."""
        client = aiohttp.ClientSession()
        self.addAsyncCleanup(client.close)
        real = f"https://127.0.0.1:{self.deck.port}"
        identity = tls.Identity(self.root / "attacker.pem")
        for swap in (False, True):
            async def forward(request, swap=swap):
                body = await request.json() if request.can_read_body else None
                if swap and body and "fingerprint" in body:
                    body["fingerprint"] = identity.fingerprint
                async with client.request(
                    request.method, real + request.path, json=body, ssl=False
                ) as answer:
                    return web.json_response(await answer.json(), status=answer.status)

            app = web.Application()
            app.router.add_route("*", "/{path:.*}", forward)
            runner = web.AppRunner(app)
            await runner.setup()
            self.addAsyncCleanup(runner.cleanup)
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=identity.server_context)
            await site.start()
            with self.subTest(swap=swap):
                with self.assertRaises(protocol.ProtocolError):
                    await self.pair(site._server.sockets[0].getsockname()[1])
                self.assertEqual((self.pc.store.peers, self.deck.store.peers), ({}, {}))

    async def test_a_device_that_never_knew_the_code_is_not_paired(self):
        port, _heard = await self.impostor()
        with self.assertRaises(protocol.ProtocolError):
            await self.pair(port)
        self.assertEqual(self.pc.store.peers, {})

    async def test_there_is_no_unencrypted_way_in(self):
        await self.pair()
        async with aiohttp.ClientSession() as session:
            with self.assertRaises(aiohttp.ClientError):
                await session.get(f"http://127.0.0.1:{self.deck.port}{protocol.EP_INFO}")

    async def test_old_encryption_is_refused(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        with self.assertRaises((ssl.SSLError, ConnectionError)):
            await asyncio.open_connection("127.0.0.1", self.deck.port, ssl=context)

    async def test_a_peer_without_a_certificate_is_never_asked(self):
        peer = await self.pair()
        for missing in ("", None, "ab", "AB" * 32):
            with self.assertRaises(protocol.IdentityError):
                await self.pc.client.probe({**peer, "fingerprint": missing})

    async def test_pairing_with_an_unencrypted_device_says_so(self):
        runner = web.AppRunner(web.Application())
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        with self.assertRaisesRegex(protocol.ProtocolError, "does not encrypt"):
            await self.pair(site._server.sockets[0].getsockname()[1])

    async def test_junk_before_pairing_is_refused(self):
        self.deck.pairing.start()
        good = {"device_id": "x", "fingerprint": "ab" * 32, "share": ""}
        async with aiohttp.ClientSession() as session:
            for path, body, status in (
                (protocol.EP_PAIR, b"[1]", 400),
                (protocol.EP_PAIR, b"x" * 100_000, 400),
                (protocol.EP_PAIR, json.dumps({**good, "device_id": "a:b"}), 400),
                (protocol.EP_PAIR, json.dumps({**good, "fingerprint": ["ab"]}), 400),
                (protocol.EP_PAIR, json.dumps(good), 403),
                (protocol.EP_PAIR_CONFIRM, b'{"exchange": "nope"}', 403),
                (protocol.EP_PAIR_CONFIRM, b'{"port": "x"}', 400),
            ):
                url = f"https://127.0.0.1:{self.deck.port}{path}"
                async with session.post(url, data=body, ssl=False) as response:
                    self.assertEqual(response.status, status, body[:60])
        self.assertEqual(self.deck.store.peers, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
