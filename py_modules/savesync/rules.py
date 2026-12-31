"""Per-game rules for which files of a save folder are left out of a sync.

A rule is a path relative to the save folder, always with forward slashes:

* ``Config/settings.ini`` - that one file
* ``Shaders/``            - that folder and everything in it
* ``*.ini``               - any file with a matching name, in any folder
* ``Saves/*/thumb.png``   - with a slash, a wildcard matches the whole path

Matching ignores case and never depends on the platform, because every device
has to reach the same answer.

A file that is left out is not compared, sent, overwritten or deleted. Only the
storage deletes it, as it is there to keep what the devices share.

The rules of a game are the same on all devices. Each keeps them in a *book*,
which also remembers the rules that were removed and how often each one changed.
Two books always merge into the same one, whoever meets whom first, so devices
that were changed apart lose neither change.
"""

from __future__ import annotations

import fnmatch
import json
import re
from functools import lru_cache
from typing import Any, Dict, Iterable, List, NamedTuple, Pattern, Tuple

Rules = Tuple[str, ...]


class Entry(NamedTuple):
    rule: str
    #: Goes up each time the rule is added or removed.
    revision: int
    active: bool


#: By rule in lower case.
Book = Dict[str, Entry]

#: Rules travel in a request header, which the server caps at 8 KiB for the
#: rules of both devices together.
MAX_RULES_LENGTH = 3500
#: Rules in a book, the removed ones included.
MAX_BOOK = 1000


def _encode(rules: Iterable[str]) -> str:
    return json.dumps(list(rules), separators=(",", ":"))


def normalise(raw: Any) -> Rules:
    """Clean up a list of rules. Raises ``ValueError`` on one that makes no sense."""
    if not isinstance(raw, (list, tuple)):
        raise ValueError("rules must be a list")
    rules: List[str] = []
    seen = set()
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("a rule must be text")
        rule = re.sub(r"/{2,}", "/", item.strip().replace("\\", "/"))
        while rule.startswith("./"):
            rule = rule[2:]
        rule = rule.lstrip("/")
        if not rule:
            continue
        if ".." in rule.split("/"):
            raise ValueError(f"a rule cannot leave the save folder: {item}")
        if not rule.strip("*?./"):
            raise ValueError(f"this rule would leave out everything: {item}")
        if rule.lower() not in seen:
            seen.add(rule.lower())
            rules.append(rule)
    if len(_encode(rules)) > MAX_RULES_LENGTH:
        raise ValueError("too many rules; leave out a whole folder or use a pattern instead")
    return tuple(rules)


def combine(*groups: Iterable[str]) -> Rules:
    """Every rule of every group, without repeats."""
    merged = {}
    for group in groups:
        for rule in group:
            merged.setdefault(rule.lower(), rule)
    return tuple(merged.values())


def to_header(rules: Iterable[str]) -> str:
    return _encode(rules)


def from_header(value: str) -> Rules:
    if not value:
        return ()
    return accept(json.loads(value))


def accept(raw: Any) -> Rules:
    """Rules another device sent. Merged ones may exceed the limit for one device."""
    if not isinstance(raw, list):
        raise ValueError("rules must be a list")
    return combine(*(normalise([rule]) for rule in raw))


def read_book(raw: Any) -> Book:
    """Check a book from another device, or from disk."""
    if not isinstance(raw, list) or len(raw) > MAX_BOOK:
        raise ValueError("invalid list of rules")
    book: Book = {}
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            raise ValueError("invalid list of rules")
        rule, revision, active = item
        if type(revision) is not int or not 0 < revision < 1 << 31 or type(active) is not bool:
            raise ValueError("invalid list of rules")
        for clean in normalise([rule]):
            book = merge(book, {clean.lower(): Entry(clean, revision, active)})
    return book


def write_book(book: Book) -> List[List[Any]]:
    return [list(book[key]) for key in sorted(book)]


def merge(one: Book, other: Book) -> Book:
    """The latest word on each rule. On a tie it stays, which never costs a file."""
    merged = dict(one)
    for key, entry in other.items():
        known = merged.get(key)
        if known is None or _weight(entry) > _weight(known):
            merged[key] = entry
    return merged


def _weight(entry: Entry) -> Tuple[int, bool, str]:
    return entry.revision, entry.active, entry.rule


def in_force(book: Book) -> Rules:
    return tuple(book[key].rule for key in sorted(book) if book[key].active)


def edited(book: Book, wanted: Rules) -> Book:
    """The book after the user changed the rules in force to these."""
    changed = dict(book)
    chosen = {rule.lower(): rule for rule in wanted}
    for key in chosen.keys() | book.keys():
        known = book.get(key)
        if (known is not None and known.active) != (key in chosen):
            changed[key] = Entry(
                chosen.get(key) or known.rule, known.revision + 1 if known else 1, key in chosen
            )
    if len(changed) > MAX_BOOK:
        raise ValueError("too many rules; use a pattern instead")
    return changed


@lru_cache(maxsize=512)
def _pattern(glob: str) -> Pattern[str]:
    # Only * and ? are special; "[" is common in real folder names.
    return re.compile(fnmatch.translate(glob.replace("[", "[[]")))


def _matches(path: str, is_folder: bool, rule: str) -> bool:
    wildcard = "*" in rule or "?" in rule
    if rule.endswith("/"):
        body = rule[:-1]
        parts = path.split("/")
        folders = parts if is_folder else parts[:-1]
        ancestors = ("/".join(folders[: i + 1]) for i in range(len(folders)))
        if wildcard:
            return any(_pattern(body).match(folder) for folder in ancestors)
        return body in ancestors
    if is_folder:
        return False
    if not wildcard:
        return path == rule
    return bool(_pattern(rule).match(path if "/" in rule else path.rsplit("/", 1)[-1]))


def matching_rule(relpath: str, rules: Iterable[str], is_folder: bool = False) -> str:
    """The first rule that leaves this path out, or an empty string."""
    path = relpath.lower()
    for rule in rules:
        if _matches(path, is_folder, rule.lower()):
            return rule
    return ""


def is_left_out(relpath: str, rules: Iterable[str]) -> bool:
    return bool(matching_rule(relpath, rules))
