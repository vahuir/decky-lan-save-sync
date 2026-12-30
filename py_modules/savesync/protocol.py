"""Wire protocol constants shared by the server and the client."""

from __future__ import annotations

from .version import PROTOCOL_VERSION, VERSION

SERVICE_TYPE = "_savesync._tcp.local."
API_PREFIX = "/api/v1"

# Endpoints.
EP_INFO = f"{API_PREFIX}/info"
EP_PAIR = f"{API_PREFIX}/pair"
EP_UNPAIR = f"{API_PREFIX}/unpair"
EP_GAMES = f"{API_PREFIX}/games"
EP_RUNNING = "/api/v1/running"
EP_MANIFEST = f"{API_PREFIX}/games/{{game_key}}/manifest"
EP_ARCHIVE = f"{API_PREFIX}/games/{{game_key}}/archive"

HEADER_TOKEN = "Authorization"
HEADER_DEVICE = "X-SaveSync-Device"
HEADER_PROTOCOL = "X-SaveSync-Protocol"
#: JSON list of the sync rules in force, see :mod:`savesync.rules`.
HEADER_RULES = "X-SaveSync-Rules"

#: JSON with the readable names of the game and the Steam user.
HEADER_NAMES = "X-SaveSync-Names"

# Sync directions.
DIRECTION_UPLOAD = "upload"
DIRECTION_DOWNLOAD = "download"

#: Refuse to move a single save folder larger than this without confirmation.
SOFT_SIZE_LIMIT = 512 * 1024 * 1024


def info_payload(store, game_count: int = 0) -> dict:
    """The unauthenticated handshake body advertised at ``/info``."""
    return {
        "device_id": store.device_id,
        "device_name": store.device_name,
        "platform": store.platform,
        "kind": store.kind,
        "version": VERSION,
        "protocol": PROTOCOL_VERSION,
        "game_count": game_count,
    }


class ProtocolError(Exception):
    """Raised when a peer speaks an incompatible or malformed protocol."""


class AuthError(Exception):
    """Raised when a request is unauthenticated or the token is unknown."""


class PeerUnavailable(Exception):
    """Raised when a peer cannot be reached on the network."""
