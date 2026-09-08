"""Shared sync core for decky-local-saves-sync.

This package is imported by BOTH sides of the sync:

* the Decky plugin backend running on SteamOS/Linux (``main.py``), and
* the Windows companion app (``windows/savesync_win``).

Nothing in here may import Decky-specific or Windows-specific modules at import
time; platform differences are isolated behind :mod:`savesync.paths`.
"""

from .version import PROTOCOL_VERSION, VERSION

__all__ = ["VERSION", "PROTOCOL_VERSION"]
