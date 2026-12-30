"""Who uses Steam on this device, who is signed in, and who played what."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import paths, vdf
from .identity import account_id
from .shortcuts import _userdata_dirs
from .steamapps import UserApp, load_user_apps


def _active_user_windows() -> str:
    """The account Steam is running with right now. Zero when it is closed."""
    try:
        import winreg

        path = r"Software\Valve\Steam\ActiveProcess"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return account_id(winreg.QueryValueEx(key, "ActiveUser")[0])
    except (ImportError, OSError):
        return ""


class SteamUsers:
    def __init__(self) -> None:
        #: What Steam's own interface says, where we run inside it.
        self.reported = ""
        self._apps: Dict[Path, Tuple[Tuple[int, int], Dict[int, UserApp]]] = {}

    @staticmethod
    def known(steam_root: Optional[Path]) -> List[str]:
        """Every account that has signed in on this device."""
        if steam_root is None:
            return []
        return [user for user in (account_id(d.name) for d in _userdata_dirs(steam_root)) if user]

    @staticmethod
    def _logins(steam_root: Optional[Path]) -> Dict[str, Dict[str, Any]]:
        if steam_root is None:
            return {}
        try:
            parsed = vdf.load_text(steam_root / "config" / "loginusers.vdf")
        except (OSError, ValueError):
            return {}
        users = next((v for k, v in parsed.items() if k.lower() == "users"), None)
        logins = {}
        for steam_id, entry in (users.items() if isinstance(users, dict) else ()):
            user = account_id(steam_id)
            if user and isinstance(entry, dict):
                logins[user] = {str(k).lower(): v for k, v in entry.items()}
        return logins

    def name(self, steam_root: Optional[Path], user: str) -> str:
        login = self._logins(steam_root).get(user, {})
        return str(login.get("personaname") or login.get("accountname") or "")

    def current(self, steam_root: Optional[Path]) -> str:
        """The account signed in now, or last if Steam is closed. "" if unclear."""
        active = self.reported or (_active_user_windows() if paths.is_windows() else "")
        if active:
            return active
        logins = self._logins(steam_root)
        recent = [user for user, login in logins.items() if str(login.get("mostrecent")) == "1"]
        if len(recent) != 1:
            # Newer clients only leave the time of each login.
            times = {
                user: int(login["timestamp"])
                for user, login in logins.items()
                if str(login.get("timestamp")).isdigit()
            }
            recent = sorted(times, key=lambda user: times[user])[-1:]
        if recent:
            return recent[0]
        known = self.known(steam_root)
        return known[0] if len(known) == 1 else ""

    def apps(self, steam_root: Optional[Path]) -> Dict[str, Dict[int, UserApp]]:
        """When each account last played each Steam game."""
        result: Dict[str, Dict[int, UserApp]] = {}
        for user_dir in _userdata_dirs(steam_root) if steam_root else []:
            config = user_dir / "config" / "localconfig.vdf"
            try:
                stat = config.stat()
            except OSError:
                continue
            stamp = (stat.st_mtime_ns, stat.st_size)
            if self._apps.get(config, (None,))[0] != stamp:
                self._apps[config] = (stamp, load_user_apps(user_dir))
            result[account_id(user_dir.name)] = self._apps[config][1]
        result.pop("", None)
        return result
