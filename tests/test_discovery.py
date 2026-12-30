"""Tests for discovery packet handling.

These drive ``_handle_packet`` directly rather than opening real sockets, so
they are deterministic and run anywhere (CI included).
"""

import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "py_modules"))

from savesync import discovery  # noqa: E402


def packet(**overrides) -> bytes:
    payload = {
        "magic": discovery.MAGIC,
        "type": discovery.MSG_ANNOUNCE,
        "device_id": "remote-1",
        "device_name": "Gaming PC",
        "platform": "windows",
        "port": 42137,
        "version": "0.1.0",
        "protocol": 1,
    }
    payload.update(overrides)
    return json.dumps(payload).encode("utf-8")


class PacketTests(unittest.TestCase):
    def setUp(self):
        self.changes = 0
        self.service = discovery.DiscoveryService(
            device_id="local-1",
            device_name="Steam Deck",
            platform="linux",
            api_port=42137,
            on_change=self._on_change,
        )

    def _on_change(self):
        self.changes += 1

    def test_announcement_registers_peer(self):
        self.service._handle_packet(packet(), ("192.168.1.50", 42138))
        peers = self.service.peers()
        self.assertEqual(len(peers), 1)
        self.assertEqual(peers[0].device_name, "Gaming PC")
        self.assertEqual(peers[0].address, "192.168.1.50")
        self.assertEqual(peers[0].port, 42137)
        self.assertEqual(self.changes, 1)

    def test_ignores_own_announcements(self):
        self.service._handle_packet(packet(device_id="local-1"), ("192.168.1.9", 42138))
        self.assertEqual(self.service.peers(), [])

    def test_ignores_foreign_magic(self):
        self.service._handle_packet(packet(magic="something-else"), ("192.168.1.50", 42138))
        self.assertEqual(self.service.peers(), [])

    def test_ignores_malformed_payloads(self):
        for junk in (b"not json", b"", b"[]", b"\xff\xfe\x00"):
            self.service._handle_packet(junk, ("192.168.1.50", 42138))
        self.assertEqual(self.service.peers(), [])

    def test_repeated_announcement_does_not_spam_changes(self):
        for _ in range(5):
            self.service._handle_packet(packet(), ("192.168.1.50", 42138))
        self.assertEqual(len(self.service.peers()), 1)
        self.assertEqual(self.changes, 1, "only the first sighting should notify")

    def test_says_what_it_is_and_reports_a_change(self):
        seen = []
        self.service._on_seen = seen.append
        self.service._handle_packet(packet(), ("192.168.1.50", 42138))
        for _ in range(2):
            self.service._handle_packet(packet(kind="storage"), ("192.168.1.50", 42138))
        self.assertEqual([peer.kind for peer in seen], ["", "storage"])
        self.service.kind = "handheld"
        self.assertEqual(json.loads(self.service._payload("announce"))["kind"], "handheld")

    def test_address_change_notifies(self):
        self.service._handle_packet(packet(), ("192.168.1.50", 42138))
        self.service._handle_packet(packet(), ("192.168.1.77", 42138))
        self.assertEqual(self.changes, 2)
        self.assertEqual(self.service.peers()[0].address, "192.168.1.77")

    def test_rename_notifies(self):
        self.service._handle_packet(packet(), ("192.168.1.50", 42138))
        self.service._handle_packet(packet(device_name="Living Room PC"), ("192.168.1.50", 42138))
        self.assertEqual(self.service.peers()[0].device_name, "Living Room PC")
        self.assertEqual(self.changes, 2)

    def test_goodbye_removes_peer(self):
        self.service._handle_packet(packet(), ("192.168.1.50", 42138))
        self.service._handle_packet(packet(type=discovery.MSG_GOODBYE), ("192.168.1.50", 42138))
        self.assertEqual(self.service.peers(), [])

    def test_stale_peers_are_hidden_and_expired(self):
        self.service._handle_packet(packet(), ("192.168.1.50", 42138))
        peer = self.service._peers["remote-1"]
        peer.last_seen = time.time() - (discovery.PEER_TIMEOUT + 5)
        self.assertTrue(peer.is_stale)
        self.assertEqual(self.service.peers(), [])
        self.assertIsNone(self.service.get("remote-1"))
        self.assertTrue(self.service._expire_stale())
        self.assertEqual(self.service._peers, {})

    def test_missing_fields_get_safe_defaults(self):
        raw = json.dumps(
            {"magic": discovery.MAGIC, "type": "announce", "device_id": "sparse"}
        ).encode()
        self.service._handle_packet(raw, ("192.168.1.60", 42138))
        peer = self.service.peers()[0]
        self.assertEqual(peer.device_name, "Unknown")
        self.assertEqual(peer.port, 0)


class NetworkHelperTests(unittest.TestCase):
    def test_broadcast_targets_include_global_fallback(self):
        targets = discovery.broadcast_targets()
        self.assertIn("255.255.255.255", targets)
        self.assertEqual(len(targets), len(set(targets)), "no duplicate targets")

    def test_broadcast_targets_are_dotted_quads(self):
        for target in discovery.broadcast_targets():
            octets = target.split(".")
            self.assertEqual(len(octets), 4)
            self.assertTrue(all(o.isdigit() and 0 <= int(o) <= 255 for o in octets))

    def test_local_addresses_exclude_loopback(self):
        self.assertFalse(any(a.startswith("127.") for a in discovery.local_ipv4_addresses()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
