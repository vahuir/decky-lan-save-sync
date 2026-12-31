"""Changing which files a game leaves out, here and on every device."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from . import rules as sync_rules
from .manifest import DEFAULT_EXCLUDES, is_excluded
from .rules import Book, Rules, is_left_out

#: Changes can come from the user and from several devices at once.
_changing = threading.Lock()


def _uncovers(folder: str, before: Rules, after: Rules) -> bool:
    """Whether some file here was left out and no longer is."""
    if not folder or set(before) <= set(after):
        return False
    root = Path(folder)
    for parent, _folders, names in os.walk(root):
        for name in names:
            relpath = (Path(parent) / name).relative_to(root).as_posix()
            if (
                is_left_out(relpath, before)
                and not is_left_out(relpath, after)
                and not is_excluded(relpath, DEFAULT_EXCLUDES)
            ):
                return True
    return False


def _change(store, provider, game_key: str, before: Book, after: Book) -> None:
    if after != before:
        entry = provider.get(game_key)
        old, new = sync_rules.in_force(before), sync_rules.in_force(after)
        store.set_rule_book(
            game_key, after, _uncovers(entry.save_path if entry else "", old, new)
        )
    provider.drop_left_out(game_key)


def choose(store, provider, game_key: str, wanted: Rules) -> None:
    """The user set the rules of a game on this device."""
    with _changing:
        book = store.rule_book(game_key)
        _change(store, provider, game_key, book, sync_rules.edited(book, wanted))


def learn(store, provider, game_key: str, theirs: Book) -> Book:
    """Take in the rules of another device. Returns those of both."""
    with _changing:
        book = store.rule_book(game_key)
        merged = sync_rules.merge(book, theirs)
        if len(merged) > sync_rules.MAX_BOOK:
            raise ValueError("too many rules")
        _change(store, provider, game_key, book, merged)
        return merged
