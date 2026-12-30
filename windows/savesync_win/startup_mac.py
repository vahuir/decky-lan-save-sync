"""Starting SaveSync when the user logs in to a Mac, with a launch agent."""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path
from typing import List

LABEL = "io.github.vahuir.savesync"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
#: Why it cannot be turned on, when command() is empty.
UNAVAILABLE = "Only available in LAN Save Sync.app, once it is in the Applications folder."


def command() -> List[str]:
    """What macOS should run, or nothing when that would not last.

    A downloaded app that was not moved yet runs from a temporary copy.
    """
    if not getattr(sys, "frozen", False) or "/AppTranslocation/" in sys.executable:
        return []
    return [sys.executable, "--no-browser"]


def _read() -> List[str]:
    try:
        with open(AGENT, "rb") as handle:
            return list(plistlib.load(handle).get("ProgramArguments") or [])
    except (OSError, ValueError, plistlib.InvalidFileException):
        return []


def is_enabled() -> bool:
    return bool(command() and _read())


def set_enabled(enabled: bool) -> None:
    # Only the file: loading the agent now would start a second copy.
    if not enabled:
        AGENT.unlink(missing_ok=True)
        return
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    with open(AGENT, "wb") as handle:
        plistlib.dump(
            {
                "Label": LABEL,
                "ProgramArguments": command(),
                "RunAtLoad": True,
                # The name shown in System Settings.
                "AssociatedBundleIdentifiers": [LABEL],
            },
            handle,
        )


def follow_moved_exe() -> None:
    """Keep starting the right app after it is moved."""
    if is_enabled() and _read() != command():
        set_enabled(True)
