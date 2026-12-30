"""Which games are open on this computer, judging by the folder each program runs from."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Dict, List, Set

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def program_paths() -> List[str]:
    """Full path of every running program this user may see."""
    if sys.platform == "darwin":
        return _program_paths_mac()
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]

    pids = (wintypes.DWORD * 8192)()
    used = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
        return []

    found = []
    for pid in pids[: used.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            continue
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(buffer))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                found.append(buffer.value)
        finally:
            kernel32.CloseHandle(handle)
    return found


def _program_paths_mac() -> List[str]:
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    pids = (ctypes.c_int * 16384)()
    count = libproc.proc_listallpids(pids, ctypes.sizeof(pids))
    buffer = ctypes.create_string_buffer(4096)  # PROC_PIDPATHINFO_MAXSIZE
    found = []
    for pid in pids[: max(count, 0)]:
        length = libproc.proc_pidpath(pid, buffer, ctypes.sizeof(buffer))
        if length > 0:
            found.append(os.fsdecode(buffer.raw[:length]))
    return found


def _normal(path: str) -> str:
    path = os.path.normcase(os.path.normpath(path))
    # Mac disks ignore case, though normcase does not know.
    return path.casefold() if sys.platform == "darwin" else path


def _is_shared(folder: str) -> bool:
    """Whether a folder holds programs of all kinds, not just one game's."""
    path = Path(folder)
    if path.parent == path:
        return True
    return sys.platform == "darwin" and path in (
        Path("/Applications"), Path.home() / "Applications", Path.home(), Path("/usr/bin")
    )


def running_games(install_dirs: Dict[str, str], programs: List[str]) -> Set[str]:
    """The keys of the games with a program running from their folder."""
    programs = [_normal(program) for program in programs]
    running = set()
    for game_key, folder in install_dirs.items():
        if not folder or _is_shared(folder):
            continue
        prefix = _normal(folder) + os.sep
        if any(program.startswith(prefix) for program in programs):
            running.add(game_key)
    return running
