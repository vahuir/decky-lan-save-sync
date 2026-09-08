"""Fall back to PCGamingWiki for games the curated database does not cover.

The shipped ``data/gamedb.json`` will always trail the games people actually
play. When a shortcut resolves to nothing, this module asks PCGamingWiki where
that game keeps its saves, translates the answer into our own placeholder
templates, and stores it in a per-device cache.

Two rules shape the design:

* **Nothing fetched is ever redistributed.** The cache lives on the device that
  fetched it; ``data/gamedb.json`` stays hand-written. PCGamingWiki's text is
  CC BY-NC-SA, and a local cache is not a republication of it.
* **The network is never in the hot path.** Resolution reads the cache only, so
  ``list_games`` stays fast and works offline. Fetching happens in explicit,
  rate-limited passes the caller schedules off the critical path.

PCGamingWiki writes save locations as wiki templates::

    {{Game data/saves|Windows|{{P|localappdata}}\\Kena\\Saved\\SaveGames\\}}

which becomes ``<winLocalAppData>/Kena/Saved/SaveGames`` here - the same
placeholder form the curated database uses, so both resolve identically inside a
Proton prefix and on native Windows.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from .gamedb import GameDB
from .util import slugify
from .version import VERSION

API_URL = "https://www.pcgamingwiki.com/w/api.php"
USER_AGENT = (
    f"decky-local-saves-sync/{VERSION} "
    "(+https://github.com/danielcamilo1/decky-local-saves-sync)"
)

#: How long a successful lookup is trusted before we would refetch it.
HIT_TTL = 60 * 60 * 24 * 30
#: Misses are remembered too, so an unknown game is not looked up every sweep.
MISS_TTL = 60 * 60 * 24 * 7
#: Minimum gap between requests; we are a guest on someone else's wiki.
MIN_REQUEST_INTERVAL = 1.0
REQUEST_TIMEOUT = 12.0

#: Platform columns worth reading. Linux and OS X rows describe native builds,
#: which do not exist inside a Proton prefix; Microsoft Store rows point into
#: containerised ``Packages\...\wgs`` storage that cannot be synced as a folder.
ACCEPTED_SYSTEMS = {
    "windows", "steam", "gog.com", "epic games launcher", "epic games store",
    "ubisoft connect", "uplay", "ea app", "origin", "itch.io", "amazon games",
}

#: PCGamingWiki path variable -> our placeholder.
PLACEHOLDERS: Dict[str, str] = {
    "appdata": "<winAppData>",
    "localappdata": "<winLocalAppData>",
    "userprofile": "<winProfile>",
    "userprofile/documents": "<winDocuments>",
    "userprofile/appdata/roaming": "<winAppData>",
    "userprofile/appdata/local": "<winLocalAppData>",
    "userprofile/appdata/locallow": "<winLocalAppDataLow>",
    "userprofile/saved games": "<winSavedGames>",
    "public": "<winPublic>",
    "programdata": "<winProgramData>",
    "allusersprofile": "<winProgramData>",
    "game": "<game>",
}

#: Rewrites that put a path on the most specific placeholder we have, so a wiki
#: entry and a hand-written one for the same game come out identical.
NORMALISERS: Tuple[Tuple[str, str], ...] = (
    ("<winprofile>/appdata/roaming/", "<winAppData>/"),
    ("<winprofile>/appdata/locallow/", "<winLocalAppDataLow>/"),
    ("<winprofile>/appdata/local/", "<winLocalAppData>/"),
    ("<winprofile>/saved games/", "<winSavedGames>/"),
    ("<winprofile>/documents/", "<winDocuments>/"),
    ("<windocuments>/my games/", "<winMyGames>/"),
)

#: A trailing folder named after a storefront: the wiki documents the Steam
#: build, but the whole point of this plugin is the copy that is *not* from
#: Steam, and that one writes to a sibling folder. Offer the parent as well.
STORE_SEGMENTS = {
    "steam", "epic games store", "epic games launcher", "epic", "gog",
    "gog.com", "gog galaxy", "xbox", "microsoft store", "windows store",
    "ea app", "origin", "ubisoft connect", "uplay", "itch.io", "amazon",
}

#: A segment holding any of these is per-user or a wildcard, so the path is cut
#: short and its parent synced instead. ``{{P|uid}}`` is the common case: the
#: account id differs between a Steam build and an Epic one, and the folder
#: above it is the game's own.
UNRESOLVABLE = ("<?>", "*", "?", "#", "{", "}")


# --------------------------------------------------------------------------
# Wikitext parsing
# --------------------------------------------------------------------------


def _find_templates(wikitext: str, name: str) -> List[str]:
    """Return the body of every ``{{name|...}}`` template, braces balanced.

    A plain regex cannot do this: save paths embed ``{{P|...}}`` templates of
    their own, and a non-greedy match stops at the first inner ``}}``.
    """
    bodies: List[str] = []
    needle = "{{" + name
    index = 0
    while True:
        start = wikitext.find(needle, index)
        if start < 0:
            return bodies
        depth = 0
        cursor = start
        while cursor < len(wikitext):
            if wikitext.startswith("{{", cursor):
                depth += 1
                cursor += 2
            elif wikitext.startswith("}}", cursor):
                depth -= 1
                cursor += 2
                if depth == 0:
                    break
            else:
                cursor += 1
        else:  # unterminated template; the page is malformed, give up on it
            return bodies
        bodies.append(wikitext[start + 2:cursor - 2])
        index = cursor


def _split_params(body: str) -> List[str]:
    """Split a template body on top-level ``|`` only."""
    parts: List[str] = []
    depth = 0
    current: List[str] = []
    cursor = 0
    while cursor < len(body):
        if body.startswith("{{", cursor) or body.startswith("[[", cursor):
            depth += 1
            current.append(body[cursor:cursor + 2])
            cursor += 2
        elif body.startswith("}}", cursor) or body.startswith("]]", cursor):
            depth = max(0, depth - 1)
            current.append(body[cursor:cursor + 2])
            cursor += 2
        elif body[cursor] == "|" and depth == 0:
            parts.append("".join(current))
            current = []
            cursor += 1
        else:
            current.append(body[cursor])
            cursor += 1
    parts.append("".join(current))
    return parts


def _substitute_placeholders(raw: str) -> str:
    """Replace ``{{P|localappdata}}`` with ``<winLocalAppData>``.

    Variables we cannot resolve become ``<?>``, which later truncates the path.
    """

    def replace(match: "re.Match[str]") -> str:
        variable = match.group(1).strip().replace("\\", "/").lower()
        variable = re.sub(r"\s+", " ", variable).strip("/")
        return PLACEHOLDERS.get(variable, "<?>")

    return re.sub(r"\{\{[Pp]\|([^{}]*)\}\}", replace, raw)


def _clean(raw: str) -> str:
    """Strip the wiki markup that decorates a path parameter."""
    text = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    text = re.sub(r"<ref[^>]*>.*?</ref>", "", text, flags=re.S)
    text = re.sub(r"<ref[^>]*/>", "", text)
    text = re.sub(r"</?(?:code|nowiki|small|br\s*/?)>", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]|]*)\]\]", r"\1", text)
    text = text.replace("'''", "").replace("''", "")
    return text.strip()


def template_to_path(raw: str) -> Optional[str]:
    """Turn one wiki path parameter into one of our templates.

    Returns ``None`` when the parameter is prose, uses a variable we cannot
    resolve at its root, or would expand to a whole profile directory.
    """
    text = _substitute_placeholders(_clean(raw))
    if not text.startswith("<") or text.startswith("<?>"):
        # Notes, footnotes and registry keys all fail here, which is the point.
        return None

    text = text.replace("\\", "/")
    text = re.sub(r"/{2,}", "/", text).strip().rstrip("/")

    segments = text.split("/")
    root, rest = segments[0], segments[1:]
    if root not in PLACEHOLDERS.values():
        return None

    kept: List[str] = []
    for segment in rest:
        if any(token in segment for token in UNRESOLVABLE):
            # Per-user or wildcard segment: stop here and sync the parent, which
            # is still the game's own folder.
            break
        kept.append(segment)

    if not kept:
        # Nothing but a profile root - syncing that would sweep up every game on
        # the device, so treat it as no answer at all.
        return None

    path = root + "/" + "/".join(kept)
    lowered = path.lower()
    for prefix, replacement in NORMALISERS:
        if lowered.startswith(prefix):
            path = replacement + path[len(prefix):]
            break
    return path


def _store_parent(path: str) -> Optional[str]:
    """The parent of a path whose last segment just names a storefront."""
    head, _, tail = path.rpartition("/")
    if not head or "/" not in head or tail.lower() not in STORE_SEGMENTS:
        return None
    return head


def parse_saves(wikitext: str, limit: int = 6) -> List[str]:
    """Every syncable Windows save path a PCGamingWiki page lists."""
    found: List[str] = []
    seen = set()
    for body in _find_templates(wikitext, "Game data/saves"):
        # params[0] is the template name itself, [1] the platform column and
        # everything after it a path.
        params = _split_params(body)
        if len(params) < 3:
            continue
        system = _clean(params[1]).lower()
        if system not in ACCEPTED_SYSTEMS:
            continue
        for raw in params[2:]:
            path = template_to_path(raw)
            if path is None:
                continue
            key = path.lower()
            if key in seen:
                continue
            seen.add(key)
            found.append(path)
            parent = _store_parent(path)
            if parent and parent.lower() not in seen:
                seen.add(parent.lower())
                found.append(parent)
            if len(found) >= limit:
                return found[:limit]
    return found


# --------------------------------------------------------------------------
# The wiki client
# --------------------------------------------------------------------------


class WikiClient:
    """Minimal read-only MediaWiki client, rate limited by hand."""

    def __init__(self, api_url: str = API_URL, timeout: float = REQUEST_TIMEOUT):
        self.api_url = api_url
        self.timeout = timeout
        self._last_request = 0.0
        self._lock = threading.Lock()

    def _get(self, params: Dict[str, str]) -> Optional[dict]:
        with self._lock:
            gap = time.time() - self._last_request
            if gap < MIN_REQUEST_INTERVAL:
                time.sleep(MIN_REQUEST_INTERVAL - gap)
            self._last_request = time.time()

        url = self.api_url + "?" + urllib.parse.urlencode({**params, "format": "json"})
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError):
            # Offline, blocked, rate limited or the wiki changed its mind about
            # JSON. A lookup failure is never fatal; the heuristic still runs.
            return None

    def page_wikitext(self, title: str) -> Optional[Tuple[str, str]]:
        """``(resolved title, wikitext)`` for a page, following redirects."""
        payload = self._get(
            {"action": "parse", "page": title, "prop": "wikitext", "redirects": "1"}
        )
        if not payload or "parse" not in payload:
            return None
        parse = payload["parse"]
        text = (parse.get("wikitext") or {}).get("*")
        return (parse.get("title", title), text) if text else None

    def search_titles(self, query: str, limit: int = 5) -> List[str]:
        payload = self._get(
            {"action": "query", "list": "search", "srsearch": query, "srlimit": str(limit)}
        )
        if not payload:
            return []
        results = (payload.get("query") or {}).get("search") or []
        return [row["title"] for row in results if row.get("title")]

    def find_saves(self, game_name: str) -> Optional[Tuple[str, List[str]]]:
        """``(page title, save paths)`` for a game name, or ``None``.

        Tries the title verbatim first - most games are one request - and only
        falls back to search when that misses.
        """
        direct = self.page_wikitext(game_name)
        if direct is not None:
            paths = parse_saves(direct[1])
            if paths:
                return direct[0], paths

        wanted = slugify(game_name)
        for title in self.search_titles(game_name):
            # Only trust a search hit whose title really is this game; the wiki
            # happily returns "Balatro" for a search that mentions it in passing.
            if slugify(title) != wanted and not slugify(title).startswith(wanted + "-"):
                continue
            page = self.page_wikitext(title)
            if page is None:
                continue
            paths = parse_saves(page[1])
            if paths:
                return page[0], paths
        return None


# --------------------------------------------------------------------------
# The on-device cache
# --------------------------------------------------------------------------


class WikiCache:
    """Games looked up online, stored in the same shape as the curated DB.

    Misses are cached as well: a game the wiki has never heard of must not cost
    a request on every single sweep.
    """

    def __init__(
        self,
        path: Path,
        client: Optional[WikiClient] = None,
        logger: Optional[Callable[[str], None]] = None,
    ):
        self.path = Path(path)
        self.client = client or WikiClient()
        self._logger = logger
        self._lock = threading.RLock()
        self._entries: Dict[str, dict] = {}
        self.load()

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(f"[wiki] {message}")

    # -- persistence -------------------------------------------------------

    def load(self) -> None:
        with self._lock:
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
                self._entries = dict(payload.get("games") or {})
            except (OSError, json.JSONDecodeError, AttributeError):
                self._entries = {}

    def save(self) -> None:
        """Write atomically; a half-written cache would read as corrupt."""
        with self._lock:
            payload = {
                "version": 1,
                "source": "pcgamingwiki.com",
                "note": (
                    "Looked up on this device from PCGamingWiki (CC BY-NC-SA). "
                    "Local cache only - not part of the shipped database."
                ),
                "games": self._entries,
            }
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                handle = tempfile.NamedTemporaryFile(
                    "w", encoding="utf-8", dir=str(self.path.parent),
                    prefix=".wikicache-", suffix=".tmp", delete=False,
                )
                with handle:
                    json.dump(payload, handle, indent=2, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(handle.name, self.path)
            except OSError as exc:
                self._log(f"could not write the cache: {exc}")

    # -- reading -----------------------------------------------------------

    def entry(self, game_key: str) -> Optional[dict]:
        """The cached DB-shaped entry for a game, if we have a live hit."""
        with self._lock:
            cached = self._entries.get(game_key)
        if not cached or not cached.get("saves"):
            return None
        if time.time() - float(cached.get("fetched", 0)) > HIT_TTL:
            return None
        return cached

    def as_db(self) -> GameDB:
        """The cache as a :class:`GameDB`, for the resolution chain."""
        with self._lock:
            games = {
                key: value
                for key, value in self._entries.items()
                if value.get("saves") and time.time() - float(value.get("fetched", 0)) <= HIT_TTL
            }
        return GameDB({"version": 1, "games": games})

    def should_try(self, game_key: str) -> bool:
        """Is it worth spending a request on this game right now?"""
        with self._lock:
            cached = self._entries.get(game_key)
        if not cached:
            return True
        age = time.time() - float(cached.get("fetched", 0))
        return age > (HIT_TTL if cached.get("saves") else MISS_TTL)

    def __len__(self) -> int:
        with self._lock:
            return len([e for e in self._entries.values() if e.get("saves")])

    # -- fetching ----------------------------------------------------------

    def fetch(self, game_key: str, game_name: str) -> Optional[dict]:
        """Look one game up online and cache whatever came back.

        A miss is cached too, as an entry with no save paths.
        """
        found = self.client.find_saves(game_name)
        entry = {
            "name": game_name,
            "saves": [{"path": path} for path in (found[1] if found else [])],
            "fetched": time.time(),
            "source": "pcgamingwiki",
            "page": found[0] if found else "",
        }
        with self._lock:
            self._entries[game_key] = entry
        self.save()

        if found:
            self._log(f"{game_name!r}: {len(found[1])} path(s) from {found[0]!r}")
            return entry
        self._log(f"{game_name!r}: nothing usable on the wiki")
        return None

    def forget(self, game_key: str) -> None:
        with self._lock:
            self._entries.pop(game_key, None)
        self.save()
