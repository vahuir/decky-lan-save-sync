"""Starting SaveSync when the user signs in to Windows."""

from __future__ import annotations

import contextlib
import sys
from typing import Optional

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
#: Where the Task Manager notes the startup apps that were turned off in it.
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE = "LocalSavesSync"
#: Why it cannot be turned on, when command() is empty.
UNAVAILABLE = "Only available in LANSaveSync.exe."


def command() -> str:
    """What Windows should run, or "" when running from source: only the exe can."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return ""
    return f'"{sys.executable}" --no-browser'


def _read(path: str) -> Optional[object]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, VALUE)[0]
    except OSError:
        return None


def is_enabled() -> bool:
    if not command() or not _read(RUN_KEY):
        return False
    approved = _read(APPROVED_KEY)
    # An odd first byte means turned off.
    return not (isinstance(approved, bytes) and approved and approved[0] & 1)


def set_enabled(enabled: bool) -> None:
    import winreg

    if enabled:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, VALUE, 0, winreg.REG_SZ, command())
        clear = (APPROVED_KEY,)
    else:
        clear = (RUN_KEY, APPROVED_KEY)
    for path in clear:
        with contextlib.suppress(FileNotFoundError):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, VALUE)


def follow_moved_exe() -> None:
    """Keep starting the right file after it is moved or replaced by a new version."""
    if is_enabled() and _read(RUN_KEY) != command():
        set_enabled(True)
