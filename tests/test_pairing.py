import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import p256, pairing, pake  # noqa: E402

PHONE, CONSOLE = b"phone", b"console"


def wrong_for(code):
    return "000000" if code != "000000" else "111111"


def attempt(manager, code):
    """Type ``code`` on the other device. The token both end up with, or None."""
    party = pake.Party(code, is_a=True)
    begun = manager.begin(PHONE, CONSOLE, party.share)
    if begun is None:
        return None
    exchange, share = begun
    keys = party.finish(PHONE, CONSOLE, share)
    confirmed = manager.confirm(exchange, keys.confirm_a)
    if confirmed is None:
        return None
    token, proof = confirmed
    assert proof == keys.confirm_b and token == pake.token_from(keys.shared)
    return token


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.manager = pairing.PairingManager()

    def test_code_shape(self):
        for _ in range(50):
            code = pairing.generate_code()
            self.assertEqual(len(code), 6)
            self.assertTrue(code.isdigit())

    def test_correct_code_pairs_once(self):
        session = self.manager.start()
        self.assertEqual(len(attempt(self.manager, session.code)), 64)
        # Window is single-use: the same code must not work twice.
        self.assertIsNone(attempt(self.manager, session.code))

    def test_every_pairing_has_its_own_token(self):
        tokens = {attempt(self.manager, self.manager.start().code) for _ in range(5)}
        self.assertEqual(len(tokens), 5)

    def test_wrong_code_rejected(self):
        session = self.manager.start()
        self.assertIsNone(attempt(self.manager, wrong_for(session.code)))
        self.assertIsNone(attempt(self.manager, session.code[:3]))
        self.assertIsNotNone(attempt(self.manager, session.code))

    def test_attempts_are_limited(self):
        session = self.manager.start()
        for _ in range(pairing.MAX_ATTEMPTS):
            attempt(self.manager, wrong_for(session.code))
        # Even the right code must fail once the window is burned.
        self.assertIsNone(attempt(self.manager, session.code))

    def test_the_last_attempt_still_counts(self):
        session = self.manager.start()
        for _ in range(pairing.MAX_ATTEMPTS - 1):
            attempt(self.manager, wrong_for(session.code))
        self.assertIsNotNone(attempt(self.manager, session.code))

    def test_starting_without_finishing_uses_an_attempt(self):
        """Or someone could collect answers for as long as the window is open."""
        self.manager.start()
        share = pake.Party("123456", is_a=True).share
        begun = [self.manager.begin(PHONE, CONSOLE, share) for _ in range(20)]
        self.assertEqual(sum(b is not None for b in begun), pairing.MAX_ATTEMPTS)

    def test_a_proof_can_only_be_tried_once(self):
        session = self.manager.start()
        party = pake.Party(session.code, is_a=True)
        exchange, share = self.manager.begin(PHONE, CONSOLE, party.share)
        proof = party.finish(PHONE, CONSOLE, share).confirm_a
        self.assertIsNone(self.manager.confirm(exchange, bytes(32)))
        self.assertIsNone(self.manager.confirm(exchange, proof))

    def test_expired_session_rejected(self):
        session = self.manager.start(ttl=-1)
        self.assertTrue(session.expired)
        self.assertIsNone(attempt(self.manager, session.code))

    def test_no_session_means_no_pairing(self):
        self.assertIsNone(attempt(self.manager, "123456"))

    def test_nonsense_shares_are_refused(self):
        self.manager.start()
        off_curve = b"\x04" + (5).to_bytes(32, "big") * 2
        for share in (b"", bytes(65), off_curve, b"\x04" + b"\xff" * 64):
            with self.subTest(share[:2]):
                self.assertIsNone(self.manager.begin(PHONE, CONSOLE, share))


class PakeTests(unittest.TestCase):
    def test_standard_vector(self):
        """The first one of RFC 9382, appendix B."""
        w = 0x2EE57912099D31560B3A44B1184B9B4866E904C49D12AC5042C97DCA461B1A5F
        x = 0x43DD0FD7215BDCB482879FCA3220C6A968E66D70B1356CAC18BB26C84A78D729
        y = 0xDCB60106F276B02606D8EF0A328C02E4B629F84F89786AF5BEFB0BC75B6E66BE
        with unittest.mock.patch.object(pake, "scalar_from_code", return_value=w):
            a, b = pake.Party("", True, x), pake.Party("", False, y)
        self.assertEqual(
            a.share.hex(),
            "04a56fa807caaa53a4d28dbb9853b9815c61a411118a6fe516a8798434751470"
            "f9010153ac33d0d5f2047ffdb1a3e42c9b4e6be662766e1eeb4116988ede5f912c",
        )
        self.assertEqual(
            b.share.hex(),
            "0406557e482bd03097ad0cbaa5df82115460d951e3451962f1eaf4367a420676"
            "d09857ccbc522686c83d1852abfa8ed6e4a1155cf8f1543ceca528afb591a1e0b7",
        )
        with unittest.mock.patch.object(pake, "CONTEXT", b""):
            keys = a.finish(b"server", b"client", b.share)
            self.assertEqual(keys, b.finish(b"server", b"client", a.share))
        self.assertEqual(keys.shared.hex(), "0e0672dc86f8e45565d338b0540abe69")
        self.assertEqual(
            keys.confirm_a.hex(),
            "58ad4aa88e0b60d5061eb6b5dd93e80d9c4f00d127c65b3b35b1b5281fee38f0",
        )
        self.assertEqual(
            keys.confirm_b.hex(),
            "d3e2e547f1ae04f2dbdbf0fc4b79f8ecff2dff314b5d32fe9fcef2fb26dc459b",
        )

    def test_disagreeing_on_who_is_who_fails(self):
        a, b = pake.Party("123456", True), pake.Party("123456", False)
        ours = a.finish(b"phone", b"impostor", b.share)
        theirs = b.finish(b"phone", b"console", a.share)
        self.assertNotEqual(ours.shared, theirs.shared)
        self.assertNotEqual(ours.confirm_a, theirs.confirm_a)

    def test_curve(self):
        self.assertTrue(all(map(p256.is_on_curve, (p256.BASE, pake.M, pake.N))))
        self.assertIsNone(p256.multiply(p256.ORDER, p256.BASE))
        self.assertEqual(p256.decode(p256.encode(p256.BASE)), p256.BASE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
