import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import pairing  # noqa: E402


class PairingTests(unittest.TestCase):
    def test_code_shape(self):
        for _ in range(50):
            code = pairing.generate_code()
            self.assertEqual(len(code), 6)
            self.assertTrue(code.isdigit())

    def test_tokens_are_unique_and_long(self):
        tokens = {pairing.generate_token() for _ in range(100)}
        self.assertEqual(len(tokens), 100)
        self.assertEqual(len(tokens.pop()), 64)

    def test_correct_code_pairs_once(self):
        manager = pairing.PairingManager()
        session = manager.start()
        self.assertTrue(manager.verify(session.code))
        # Window is single-use: the same code must not work twice.
        self.assertFalse(manager.verify(session.code))

    def test_wrong_code_rejected(self):
        manager = pairing.PairingManager()
        session = manager.start()
        wrong = "000000" if session.code != "000000" else "111111"
        self.assertFalse(manager.verify(wrong))

    def test_attempts_are_limited(self):
        manager = pairing.PairingManager()
        session = manager.start()
        wrong = "000000" if session.code != "000000" else "111111"
        for _ in range(pairing.MAX_ATTEMPTS):
            manager.verify(wrong)
        # Even the right code must fail once the window is burned.
        self.assertFalse(manager.verify(session.code))

    def test_expired_session_rejected(self):
        manager = pairing.PairingManager()
        session = manager.start(ttl=-1)
        self.assertTrue(session.expired)
        self.assertFalse(manager.verify(session.code))

    def test_no_session_means_no_pairing(self):
        self.assertFalse(pairing.PairingManager().verify("123456"))

    def test_wrong_length_rejected(self):
        manager = pairing.PairingManager()
        manager.start()
        self.assertFalse(manager.verify("123"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
