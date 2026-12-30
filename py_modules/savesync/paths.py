"""Platform abstraction for Steam roots, Proton prefixes and save-path roots.

The key idea that makes one game database serve both devices: every save
location is expressed with *Windows* placeholders (``<winAppData>`` and
friends). On Windows they expand to the real user profile. On Linux they expand
to the same location *inside the game's Proton prefix*, because Proton lays out
``drive_c/users/steamuser`` exactly like a Windows profile.

So a single DB entry::

    <winAppData>/Balatro

resolves to::

    C:/Users/dan/AppData/Roaming/Balatro                        (Windows)
    .../compatdata/2379780800/pfx/drive_c/users/steamuser/AppData/Roaming/Balatro

macOS has no prefixes: games run natively, and most ports put in
``~/Library/Application Support`` what they keep in ``AppData`` on Windows. That
only holds for some, so there a location counts only once it exists.
"""

from __future__ import annotations

import os
import platform
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional

IS_WINDOWS = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"

# Placeholders understood in gamedb save-location templates.
PLACEHOLDER_RE = re.compile(r"<([a-zA-Z]+)>")


def is_windows() -> bool:
    return IS_WINDOWS


def is_mac() -> bool:
    return IS_MAC


def uses_prefixes() -> bool:
    """Whether games run under Proton here, each with a profile of its own."""
    return not (IS_WINDOWS or IS_MAC)


def platform_name() -> str:
    """What this device calls its platform to the others."""
    return "windows" if IS_WINDOWS else "mac" if IS_MAC else "linux"


# --------------------------------------------------------------------------
# Steam installation discovery
# --------------------------------------------------------------------------


def _windows_steam_roots() -> List[Path]:
    roots: List[Path] = []
    try:
        import winreg  # type: ignore

        for hive, key in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
        ):
            try:
                with winreg.OpenKey(hive, key) as handle:
                    for value_name in ("SteamPath", "InstallPath"):
                        try:
                            value, _ = winreg.QueryValueEx(handle, value_name)
                            roots.append(Path(value))
                        except OSError:
                            continue
            except OSError:
                continue
    except ImportError:
        pass

    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    roots.append(Path(program_files_x86) / "Steam")
    roots.append(Path(program_files) / "Steam")
    return roots


def _linux_steam_roots() -> List[Path]:
    home = Path.home()
    return [
        home / ".steam" / "steam",
        home / ".steam" / "root",
        home / ".local" / "share" / "Steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
        Path("/home/deck/.local/share/Steam"),
    ]


def _mac_steam_roots() -> List[Path]:
    return [Path.home() / "Library" / "Application Support" / "Steam"]


def find_steam_root() -> Optional[Path]:
    """Locate the active Steam installation."""
    override = os.environ.get("SAVESYNC_STEAM_ROOT")
    candidates = [Path(override)] if override else []
    if IS_WINDOWS:
        candidates += _windows_steam_roots()
    elif IS_MAC:
        candidates += _mac_steam_roots()
    else:
        candidates += _linux_steam_roots()

    for candidate in candidates:
        try:
            if (candidate / "steamapps").is_dir() or (candidate / "userdata").is_dir():
                return candidate.resolve()
        except OSError:
            continue
    return None


def find_library_folders(steam_root: Path) -> List[Path]:
    """Every Steam library root, including the Deck's SD card.

    ``compatdata`` for a non-Steam shortcut lives in whichever library the user
    pointed the shortcut's compat tool at, so we have to search all of them.
    """
    libraries: List[Path] = [steam_root]

    manifest = steam_root / "steamapps" / "libraryfolders.vdf"
    if not manifest.is_file():
        manifest = steam_root / "config" / "libraryfolders.vdf"

    if manifest.is_file():
        try:
            from . import vdf

            parsed = vdf.load_text(manifest)
            block = parsed.get("libraryfolders") or parsed.get("LibraryFolders") or {}
            for key, entry in block.items():
                if not key.isdigit():
                    continue
                path_value = entry.get("path") if isinstance(entry, dict) else entry
                if isinstance(path_value, str) and path_value:
                    libraries.append(Path(path_value))
        except Exception:
            # A malformed libraryfolders.vdf must not take the whole plugin down.
            pass

    # SteamOS mounts removable media here; include it even if Steam has not
    # written it into libraryfolders.vdf yet.
    if uses_prefixes():
        for media_root in (Path("/run/media"), Path("/media")):
            if not media_root.is_dir():
                continue
            try:
                for child in media_root.iterdir():
                    if (child / "steamapps").is_dir():
                        libraries.append(child)
                    elif child.is_dir():
                        for grandchild in child.iterdir():
                            if (grandchild / "steamapps").is_dir():
                                libraries.append(grandchild)
            except OSError:
                continue

    seen = set()
    unique: List[Path] = []
    for library in libraries:
        try:
            resolved = library.resolve()
        except OSError:
            continue
        if resolved not in seen and (resolved / "steamapps").is_dir():
            seen.add(resolved)
            unique.append(resolved)
    return unique


def find_compat_prefix(app_id: int, steam_root: Optional[Path] = None) -> Optional[Path]:
    """Return ``compatdata/<app_id>/pfx`` for a non-Steam shortcut, if it exists."""
    if not uses_prefixes():
        return None
    steam_root = steam_root or find_steam_root()
    if steam_root is None:
        return None
    for library in find_library_folders(steam_root):
        prefix = library / "steamapps" / "compatdata" / str(app_id) / "pfx"
        if prefix.is_dir():
            return prefix
    return None


# --------------------------------------------------------------------------
# Save-root resolution
# --------------------------------------------------------------------------


def windows_profile_roots() -> Dict[str, Path]:
    """Placeholder -> real directory on a native Windows install."""
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    documents = _windows_documents_dir(home)
    return {
        "home": home,
        "winProfile": home,
        "winAppData": appdata,
        "winLocalAppData": local,
        "winLocalAppDataLow": local.parent / "LocalLow",
        "winDocuments": documents,
        "winMyGames": documents / "My Games",
        "winSavedGames": home / "Saved Games",
        "winPublic": Path(os.environ.get("PUBLIC") or r"C:\Users\Public"),
        "winProgramData": Path(os.environ.get("ProgramData") or r"C:\ProgramData"),
    }


def _windows_documents_dir(home: Path) -> Path:
    """Resolve Documents, honouring OneDrive/localised folder redirection."""
    try:
        import ctypes
        import ctypes.wintypes  # type: ignore

        buffer = ctypes.create_unicode_buffer(ctypes.wintypes.MAX_PATH)
        # CSIDL_PERSONAL = 5, SHGFP_TYPE_CURRENT = 0
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buffer) == 0:
            resolved = Path(buffer.value)
            if resolved.is_dir():
                return resolved
    except Exception:
        pass
    return home / "Documents"


def mac_profile_roots() -> Dict[str, Path]:
    """Placeholder -> where a native Mac port usually keeps the same thing."""
    home = Path.home()
    support = home / "Library" / "Application Support"
    documents = home / "Documents"
    return {
        "home": home,
        "winProfile": home,
        "winAppData": support,
        "winLocalAppData": support,
        "winLocalAppDataLow": support,
        "winDocuments": documents,
        "winMyGames": documents / "My Games",
        "winSavedGames": home / "Saved Games",
        "winPublic": Path("/Users/Shared"),
        "winProgramData": Path("/Library/Application Support"),
    }


def native_profile_roots() -> Dict[str, Path]:
    """The placeholder table of a device where games run without a prefix."""
    return mac_profile_roots() if IS_MAC else windows_profile_roots()


def prefix_profile_roots(prefix: Path) -> Dict[str, Path]:
    """Placeholder -> directory inside a Proton prefix.

    Proton's ``drive_c/users/steamuser`` mirrors a Windows profile, which is why
    the same template works on both sides.
    """
    drive_c = prefix / "drive_c"
    user = drive_c / "users" / "steamuser"
    appdata = user / "AppData" / "Roaming"
    local = user / "AppData" / "Local"
    documents = user / "Documents"
    return {
        "home": user,
        "winProfile": user,
        "winAppData": appdata,
        "winLocalAppData": local,
        "winLocalAppDataLow": user / "AppData" / "LocalLow",
        "winDocuments": documents,
        "winMyGames": documents / "My Games",
        "winSavedGames": user / "Saved Games",
        "winPublic": drive_c / "users" / "Public",
        "winProgramData": drive_c / "ProgramData",
    }


def save_roots(prefix: Optional[Path] = None) -> Dict[str, Path]:
    """The placeholder table for the current device."""
    if not uses_prefixes():
        return native_profile_roots()
    if prefix is None:
        raise ValueError("a Proton prefix is required to resolve save roots on Linux")
    return prefix_profile_roots(prefix)


def is_too_broad(path: Path, roots: Iterable[Path] = ()) -> bool:
    """Whether a folder holds far more than one game's saves.

    Syncing a whole profile, home directory or Steam library would copy it to
    the other device and, with deletions mirrored, empty it there.
    """
    path = Path(path).resolve()
    if path.parent == path or (path / "steamapps").is_dir():
        return True

    homes = {Path.home()}
    # The Decky backend may run as another user than the one who plays.
    if len(path.parts) >= 3 and path.parts[1] == "home":
        homes.add(Path(*path.parts[:3]))
    protected = [Path(root) for root in roots]
    for home in homes:
        protected += [home, home / ".config", home / ".local" / "share", home / "Documents"]
        if IS_MAC:
            library = home / "Library"
            protected += [library / name for name in ("Containers", "Preferences")]

    def comparable(folder: Path) -> Path:
        # Mac disks ignore case, but resolve() keeps it as it was typed.
        return Path(str(folder).casefold()) if IS_MAC else folder

    path = comparable(path)
    for root in protected:
        root = comparable(root.resolve())
        if path == root or path in root.parents:
            return True
    return False


def expand_template(
    template: str,
    roots: Dict[str, Path],
    install_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Expand ``<winAppData>/Balatro`` into a concrete path.

    Returns ``None`` when the template uses a placeholder this device cannot
    resolve, so callers can skip the entry instead of building a bogus path.
    """
    template = template.replace("\\", "/").strip()
    if not template:
        return None

    match = PLACEHOLDER_RE.match(template)
    if match is None:
        # An absolute or already-expanded path.
        return Path(os.path.expandvars(os.path.expanduser(template)))

    name = match.group(1)
    remainder = template[match.end():].lstrip("/")

    if name == "game":
        base = install_dir
    else:
        base = roots.get(name)

    if base is None:
        return None
    return base / remainder if remainder else base


def contains_wildcard(template: str) -> bool:
    return any(token in template for token in ("*", "?", "<storeUserId>", "<steamUserId>"))
