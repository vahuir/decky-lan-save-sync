"""LAN peer discovery over UDP multicast.

Deliberately dependency-free rather than using zeroconf/mDNS: the Decky plugin
runs on SteamOS with an immutable filesystem where bundling native wheels is
awkward, and both ends of this protocol are our own code, so we do not need
generic service discovery - just "shout who I am, listen for others".

Each device multicasts a small JSON announcement every few seconds. Receivers
keep a table of peers seen recently. Announcements carry no secrets: only a
device id, a display name, the platform and the API port. Pairing (and the
token that grants access to saves) is a separate, explicit step.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import struct
import time
from dataclasses import dataclass, asdict
from typing import Callable, Dict, List, Optional

from . import paths
from .version import PROTOCOL_VERSION

MULTICAST_GROUP = "239.255.42.99"
DISCOVERY_PORT = 42138
ANNOUNCE_INTERVAL = 4.0
PEER_TIMEOUT = 20.0
MAGIC = "savesync/1"

MSG_ANNOUNCE = "announce"
MSG_QUERY = "query"
MSG_GOODBYE = "goodbye"


def primary_ipv4() -> Optional[str]:
    """Best guess at the LAN address of this device.

    Uses the connect-a-UDP-socket trick: no packet is actually sent, but the
    kernel picks the source address it would route from, which is exactly the
    interface we want to multicast on.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))  # TEST-NET-1, guaranteed unrouted
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def local_ipv4_addresses() -> List[str]:
    """Every local IPv4 address we can find, without third-party modules."""
    addresses = set()
    primary = primary_ipv4()
    if primary:
        addresses.add(primary)
    if paths.is_mac():
        # Looking up our own name asks the network, and macOS holds that back,
        # and us with it, until the user allows access to it.
        return sorted(addresses)
    with contextlib.suppress(OSError):
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.add(info[4][0])
    return sorted(a for a in addresses if not a.startswith("127."))


def broadcast_targets() -> List[str]:
    """Directed broadcast addresses to try, plus the global fallback.

    Home routers and some Wi-Fi drivers drop 255.255.255.255 but forward the
    subnet-directed broadcast, so we send to both. Assumes a /24, which is what
    essentially every consumer network uses.
    """
    targets = []
    for address in local_ipv4_addresses():
        octets = address.split(".")
        if len(octets) == 4:
            targets.append(".".join(octets[:3] + ["255"]))
    targets.append("255.255.255.255")
    seen = set()
    return [t for t in targets if not (t in seen or seen.add(t))]


@dataclass
class DiscoveredPeer:
    device_id: str
    device_name: str
    platform: str
    address: str
    port: int
    version: str = ""
    protocol: int = 1
    last_seen: float = 0.0
    #: Empty for versions that do not say.
    kind: str = ""

    @property
    def is_stale(self) -> bool:
        return (time.time() - self.last_seen) > PEER_TIMEOUT

    def to_dict(self) -> Dict[str, object]:
        payload = asdict(self)
        payload["is_stale"] = self.is_stale
        payload["seconds_since_seen"] = round(time.time() - self.last_seen, 1)
        return payload


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, service: "DiscoveryService"):
        self._service = service
        self.transport: Optional[asyncio.DatagramTransport] = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        self._service._handle_packet(data, addr)

    def error_received(self, exc) -> None:  # pragma: no cover - transient
        # Unreachable broadcast targets are routine on machines with several
        # interfaces; log once rather than on every announce tick.
        self._service._log_once(f"discovery socket error: {exc}")


class DiscoveryService:
    """Announces this device and tracks the peers announcing nearby."""

    def __init__(
        self,
        device_id: str,
        device_name: str,
        platform: str,
        api_port: int,
        version: str = "",
        protocol: int = PROTOCOL_VERSION,
        on_change: Optional[Callable[[], None]] = None,
        logger: Optional[Callable[[str], None]] = None,
        kind: str = "",
        on_seen: Optional[Callable[[DiscoveredPeer], None]] = None,
    ):
        self.device_id = device_id
        self.device_name = device_name
        self.platform = platform
        self.kind = kind
        self.api_port = api_port
        self.version = version
        self.protocol = protocol
        self._on_change = on_change
        #: Called with a peer that is new or describes itself differently.
        self._on_seen = on_seen
        self._logger = logger
        self._peers: Dict[str, DiscoveredPeer] = {}
        self._transport: Optional[asyncio.DatagramTransport] = None
        self._sock: Optional[socket.socket] = None
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._local_ip: Optional[str] = None
        self._broadcast_targets: List[str] = []
        self._logged_once: set = set()

    # -- lifecycle ---------------------------------------------------------

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(message)

    def _log_once(self, message: str) -> None:
        if message in self._logged_once:
            return
        self._logged_once.add(message)
        self._log(message)

    def _make_socket(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with contextlib.suppress(AttributeError, OSError):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", DISCOVERY_PORT))

        membership = struct.pack("4sl", socket.inet_aton(MULTICAST_GROUP), socket.INADDR_ANY)
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)

        # On a multi-homed device (Wi-Fi + Ethernet + VPN tunnels) the kernel
        # may pick the wrong interface for multicast; pin it to the LAN one.
        self._local_ip = primary_ipv4()
        if self._local_ip:
            with contextlib.suppress(OSError):
                sock.setsockopt(
                    socket.IPPROTO_IP,
                    socket.IP_MULTICAST_IF,
                    socket.inet_aton(self._local_ip),
                )

        sock.setblocking(False)
        return sock

    async def start(self) -> None:
        if self._running:
            return
        loop = asyncio.get_running_loop()
        self._broadcast_targets = broadcast_targets()
        self._sock = self._make_socket()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _DiscoveryProtocol(self), sock=self._sock
        )
        self._running = True
        self._task = asyncio.create_task(self._announce_loop())
        self.send(MSG_QUERY)
        self._log(f"discovery started on udp/{DISCOVERY_PORT}")

    async def stop(self) -> None:
        self._running = False
        with contextlib.suppress(Exception):
            self.send(MSG_GOODBYE)
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._transport:
            self._transport.close()
            self._transport = None
        self._sock = None
        self._peers.clear()
        self._log("discovery stopped")

    # -- sending -----------------------------------------------------------

    def _payload(self, kind: str) -> bytes:
        return json.dumps(
            {
                "magic": MAGIC,
                "type": kind,
                "device_id": self.device_id,
                "device_name": self.device_name,
                "platform": self.platform,
                "kind": self.kind,
                "port": self.api_port,
                "version": self.version,
                "protocol": self.protocol,
            }
        ).encode("utf-8")

    def send(self, kind: str = MSG_ANNOUNCE) -> None:
        if not self._transport:
            return
        packet = self._payload(kind)
        with contextlib.suppress(OSError):
            self._transport.sendto(packet, (MULTICAST_GROUP, DISCOVERY_PORT))
        # Broadcast as well: some routers and Wi-Fi drivers drop multicast.
        # Failures here are normal (a down interface, a sandbox) and ignored;
        # as long as one transport lands, the peer is found.
        for target in self._broadcast_targets:
            with contextlib.suppress(OSError):
                self._transport.sendto(packet, (target, DISCOVERY_PORT))

    async def _announce_loop(self) -> None:
        while self._running:
            self.send(MSG_ANNOUNCE)
            if self._expire_stale():
                self._notify()
            await asyncio.sleep(ANNOUNCE_INTERVAL)

    # -- receiving ---------------------------------------------------------

    def _handle_packet(self, data: bytes, addr) -> None:
        try:
            message = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(message, dict) or message.get("magic") != MAGIC:
            return

        device_id = str(message.get("device_id") or "")
        if not device_id or device_id == self.device_id:
            return  # Ignore our own announcements.

        kind = message.get("type")
        if kind == MSG_GOODBYE:
            if self._peers.pop(device_id, None) is not None:
                self._notify()
            return

        peer = DiscoveredPeer(
            device_id=device_id,
            device_name=str(message.get("device_name") or "Unknown"),
            platform=str(message.get("platform") or ""),
            address=addr[0],
            port=int(message.get("port") or 0),
            version=str(message.get("version") or ""),
            protocol=int(message.get("protocol") or 1),
            last_seen=time.time(),
            kind=str(message.get("kind") or ""),
        )

        previous = self._peers.get(device_id)
        self._peers[device_id] = peer
        changed = (
            previous is None
            or previous.address != peer.address
            or previous.port != peer.port
            or previous.device_name != peer.device_name
            or previous.platform != peer.platform
            or previous.kind != peer.kind
        )
        if changed and self._on_seen:
            with contextlib.suppress(Exception):
                self._on_seen(peer)

        # Someone asked who is out there: answer directly so they see us at once.
        if kind == MSG_QUERY and self._transport:
            with contextlib.suppress(OSError):
                self._transport.sendto(self._payload(MSG_ANNOUNCE), addr)

        if changed:
            self._notify()

    def _expire_stale(self) -> bool:
        stale = [key for key, peer in self._peers.items() if peer.is_stale]
        for key in stale:
            del self._peers[key]
        return bool(stale)

    def _notify(self) -> None:
        if self._on_change:
            with contextlib.suppress(Exception):
                self._on_change()

    # -- queries -----------------------------------------------------------

    def peers(self) -> List[DiscoveredPeer]:
        return sorted(
            (p for p in self._peers.values() if not p.is_stale),
            key=lambda p: p.device_name.lower(),
        )

    def get(self, device_id: str) -> Optional[DiscoveredPeer]:
        peer = self._peers.get(device_id)
        return peer if peer and not peer.is_stale else None

    def refresh(self) -> None:
        """Ask everyone to announce themselves right now."""
        self.send(MSG_QUERY)
