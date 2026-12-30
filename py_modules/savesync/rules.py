"""Per-game rules for which files of a save folder are left out of a sync.

A rule is a path relative to the save folder, always with forward slashes:

* ``Config/settings.ini`` - that one file
* ``Shaders/``            - that folder and everything in it
* ``*.ini``               - any file with a matching name, in any folder
* ``Saves/*/thumb.png``   - with a slash, a wildcard matches the whole path

Matching ignores case and never depends on the platform, because both devices
have to reach the same answer: a sync uses the rules of both sides together, and
a file only one of them skipped would read as a difference for ever.

A file that is left out is not compared, sent, overwritten or deleted.
"""

from __future__ import annotations

import fnmatch
import json
import re
from functools import lru_cache
from typing import Any, Iterable, List, Pattern, Tuple

Rules = Tuple[str, ...]

#: Rules travel in a request header, which the server caps at 8 KiB for the
#: rules of both devices together.
MAX_RULES_LENGTH = 3500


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
    # The header carries both devices' rules, so it may exceed the limit for one.
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        raise ValueError("rules must be a list")
    return combine(*(normalise([rule]) for rule in parsed))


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
