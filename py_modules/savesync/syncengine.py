"""Orchestration: decide what a game needs, then do it.

Kept separate from the transport so the decision logic stays testable without a
network, and so both the automatic (game-close) and manual (button) paths go
through exactly the same code.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import exclusions
from . import manifest as mf
from . import paths
from . import protocol
from .protocol import PeerUnavailable, ProtocolError
from .rules import accept, combine
from .state import SaveBusy

# What the user picked in the conflict dialog.
KEEP_LOCAL = "local"
KEEP_REMOTE = "remote"

# The game is being played on some device; wait until it closes.
OPEN = "open"

# States in which there was nothing to compare or move.
NOT_SYNCED = (mf.EMPTY, "unavailable", "remote_missing")


def _split_at(held: List[str], agreed: List[str]) -> Tuple[List[str], List[str]]:
    """Split a device's past versions at the last one both devices agreed on.

    The agreed version opens the second list. Without any agreement nothing can
    be concluded, so that list is empty.
    """
    if not agreed:
        return held, []
    at = max((held.index(digest) for digest in agreed if digest in held), default=None)
    return (held[:at], held[at:]) if at is not None else ([], agreed)


class SyncEngine:
    def __init__(self, store, provider, client, logger: Optional[Callable[[str], None]] = None):
        self.store = store
        self.provider = provider
        self.client = client
        self._logger = logger
        self._locks: Dict[str, asyncio.Lock] = {}
        #: The versions last shown to the user in a conflict, per game and peer.
        self._asked: Dict[str, Dict[str, Tuple[str, str]]] = {}

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(f"[sync] {message}")

    def _lock_for(self, game_key: str) -> asyncio.Lock:
        # One sync per game at a time: the auto-on-close path and a manual tap
        # can otherwise race and interleave writes into the same folder.
        if game_key not in self._locks:
            self._locks[game_key] = asyncio.Lock()
        return self._locks[game_key]

    # -- status ------------------------------------------------------------

    async def status(
        self,
        peer: Dict[str, Any],
        game_key: str,
        refresh: bool = True,
        local: Optional[mf.Manifest] = None,
    ) -> Dict[str, Any]:
        """Compare both sides and report what a sync would do.

        See ``_compare`` for the arguments. ``refresh`` also settles the rules
        first, which callers looping over many games do once for all.
        """
        if refresh:
            await self.settle_rules([peer], [game_key])
        payload = await self._compare(peer, game_key, refresh, local)
        return self._public(payload)

    @staticmethod
    def _public(payload: Dict[str, Any]) -> Dict[str, Any]:
        return {key: value for key, value in payload.items() if not key.startswith("_")}

    async def _compare(
        self,
        peer: Dict[str, Any],
        game_key: str,
        refresh: bool = True,
        local: Optional[mf.Manifest] = None,
    ) -> Dict[str, Any]:
        """``status``, plus what is needed to compare the peers with each other.

        ``refresh`` re-enumerates this device's games first. Callers looping over
        many games should refresh once themselves and pass ``False``: a rescan
        re-parses shortcuts.vdf and re-runs the heuristic folder search for
        *every* game, so doing it per game is quadratic. ``local`` spares hashing
        the save again when comparing it with several devices.
        """
        local_entry = await asyncio.to_thread(self.provider.get, game_key, refresh)
        if local_entry is None or not local_entry.save_path:
            # Prefer the provider's specific explanation (a redirected
            # compatdata path that does not exist, say) over the generic one.
            reason = getattr(local_entry, "unresolved_reason", "") if local_entry else ""
            return {
                "game_key": game_key,
                "app_name": getattr(local_entry, "app_name", "") if local_entry else "",
                "state": "unavailable",
                "reason": reason or "No save folder resolved on this device.",
                "needs_user_choice": False,
            }

        if not local_entry.enabled:
            return {
                "game_key": game_key,
                "app_name": local_entry.app_name,
                "state": "unavailable",
                "reason": "Sync is turned off for this game on this device.",
                "needs_user_choice": False,
            }

        # The provider was refreshed just above (or deliberately not), so the
        # manifest must not trigger another sweep of its own.
        if local is None:
            local = await asyncio.to_thread(self.provider.manifest, game_key, False)
        detail = await self.client.remote_manifest_detail(peer, game_key)
        remote, remote_meta = detail if detail else (None, {})

        if remote is None and remote_meta.get("disabled"):
            return {
                "game_key": game_key,
                "app_name": local_entry.app_name,
                "state": "remote_missing",
                "remote_disabled": True,
                "reason": f"Sync is turned off for this game on {peer.get('name') or 'the other device'}.",
                "needs_user_choice": False,
                "local_files": local.file_count,
                "local_size": local.total_size,
            }

        if remote is None:
            return {
                "game_key": game_key,
                "app_name": local_entry.app_name,
                "state": "remote_missing",
                "reason": "The other device does not have this game in its list. It needs to be "
                "a non-Steam shortcut or an installed Steam game without Steam Cloud, of the same "
                "Steam user. If it is there from another source, link the two.",
                "needs_user_choice": False,
                "local_files": local.file_count,
                "local_size": local.total_size,
            }

        # Settled before, so normally the same. If that failed, the rules of
        # either one still protect its files.
        rules = self.provider.rules_for(game_key)
        try:
            peer_rules = accept(remote_meta.get("excludes") or [])
        except ValueError as exc:
            raise ProtocolError(f"the other device sent invalid sync rules: {exc}") from exc
        shared = combine(rules, peer_rules)
        local, remote = local.without(shared), remote.without(shared)
        self.store.saw_version(game_key, local)
        self.store.saw_version(game_key, remote)

        ancestor = self.store.last_sync_digest(game_key, peer["device_id"])
        # Either save may have been replaced by an unrelated one, such as another
        # Steam user's. What was agreed before then proves nothing.
        forgotten = bool(remote_meta.get("forgotten")) or self.store.history_forgotten(
            game_key, peer["device_id"]
        )
        if forgotten:
            ancestor = None
        decision = mf.decide(local, remote, ancestor)
        if decision.state == mf.CONFLICT and not forgotten:
            decision = self._settle(decision, local, remote, game_key, peer, remote_meta)

        payload = decision.to_dict()
        payload["game_key"] = game_key
        payload["app_name"] = local_entry.app_name
        payload["save_path"] = local_entry.save_path
        payload["prefix"] = local_entry.prefix
        payload["prefix_source"] = local_entry.prefix_source
        payload["save_source"] = local_entry.save_source
        payload["local_platform"] = paths.platform_name()
        # Where the *other* device keeps this save, so each side can show both.
        payload["remote_save_path"] = remote_meta.get("save_path", "")
        payload["remote_save_source"] = remote_meta.get("save_source", "")
        payload["remote_prefix"] = remote_meta.get("prefix", "")
        payload["remote_prefix_source"] = remote_meta.get("prefix_source", "")
        payload["remote_platform"] = remote_meta.get("platform", "")
        payload["rules"] = list(rules)
        payload["peer_rules"] = list(peer_rules)
        payload["peer_auto_sync"] = remote_meta.get("auto_sync") is not False
        payload["peer_running"] = bool(remote_meta.get("running"))
        payload["peer_id"] = peer["device_id"]
        payload["peer_name"] = peer.get("name", "")
        held = remote_meta.get("held")
        payload["_held"] = held if isinstance(held, list) else []
        payload["_remote"] = remote
        payload["diff"] = mf.diff_manifests(remote, local).to_dict()
        return payload

    def _settle(
        self,
        decision: mf.SyncDecision,
        local: mf.Manifest,
        remote: mf.Manifest,
        game_key: str,
        peer: Dict[str, Any],
        remote_meta: Dict[str, Any],
    ) -> mf.SyncDecision:
        """Clear up a conflict when one side is just behind the other.

        Both may have moved on through a third device since these two last
        synced. If one still has a version the other had after that, the other's
        is a continuation of it and nothing is lost by taking it.
        """
        # Only the device that starts a sync always learns how it ended, so
        # either one may be the one that remembers the last agreement.
        agreed = [
            digest
            for digest in (
                self.store.last_sync_digest(game_key, peer["device_id"]),
                remote_meta.get("agreed"),
            )
            if digest
        ]
        sent = remote_meta.get("held")
        before, ours = _split_at(self.store.held_versions(game_key), agreed)
        _, theirs = _split_at(sent if isinstance(sent, list) else [], agreed)
        peer_is_behind = remote.digest in ours
        # A version from before the last agreement was brought back on purpose.
        we_are_behind = local.digest in theirs and local.digest not in before
        if peer_is_behind == we_are_behind:
            return decision
        return mf.decide(local, remote, remote.digest if peer_is_behind else local.digest)

    async def _split_reachable(
        self, peers: List[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Tell the devices that answer from the ones that are off, all at once."""

        problems: Dict[str, str] = {}

        async def answers(peer: Dict[str, Any]) -> bool:
            if not peer.get("address"):
                return False
            try:
                await self.client.probe(peer)
            except PeerUnavailable:
                return False
            except ProtocolError as exc:
                problems[peer["device_id"]] = str(exc)
            return True

        up = await asyncio.gather(*(answers(peer) for peer in peers))
        return (
            [
                {**peer, "problem": problems.get(peer["device_id"], "")}
                for peer, ok in zip(peers, up)
                if ok
            ],
            [peer for peer, ok in zip(peers, up) if not ok],
        )

    async def settle_rules(self, peers: List[Dict[str, Any]], game_keys: List[str]) -> None:
        """Agree with every device on which files each game leaves out.

        Done before comparing any save: with other rules it would be another one.
        """
        if not game_keys:
            return

        async def tell(peer: Dict[str, Any]) -> bool:
            """Whether the peer may still have to hear of rules from the others."""
            try:
                books = {key: self.store.rule_book(key) for key in game_keys}
                answer = await self.client.settle_rules(peer, books)
                for game_key, book in answer.items():
                    await asyncio.to_thread(
                        exclusions.learn, self.store, self.provider, game_key, book
                    )
                heard[peer["device_id"]] = answer
                return True
            except (PeerUnavailable, ProtocolError, ValueError) as exc:
                self._log(f"could not settle the rules with {peer.get('name')}: {exc}")
                return False

        heard: Dict[str, Dict[str, Any]] = {}
        # Twice is enough: the second time everyone hears what the others said.
        for _ in range(2):
            told = await asyncio.gather(*(tell(peer) for peer in peers))
            peers = [
                peer
                for peer, ok in zip(peers, told)
                if ok
                and any(
                    self.store.rule_book(key) != book
                    for key, book in heard[peer["device_id"]].items()
                )
            ]
            if not peers:
                return

    async def _ask_open_games(self, peers: List[Dict[str, Any]]) -> Dict[str, List[str]]:
        """Which games are open, and on which devices, this one included.

        Asked before every sync. A game open anywhere is not synced with anyone:
        its save is about to change, or would change under the player's feet.
        """

        async def ask(peer: Dict[str, Any]):
            try:
                return await self.client.running_games(peer)
            except (PeerUnavailable, ProtocolError) as exc:
                # The sync itself will run into the same trouble and report it.
                self._log(f"could not ask {peer.get('name')} for its open games: {exc}")
                return set()

        answers = await asyncio.gather(*(ask(peer) for peer in peers))
        opened: Dict[str, List[str]] = {}
        for game_key in self.store.running_games:
            opened.setdefault(game_key, []).append("this device")
        for peer, games in zip(peers, answers):
            for game_key in games:
                opened.setdefault(game_key, []).append(peer.get("name") or "another device")
        return opened

    @staticmethod
    def _open_status(devices: List[str]) -> Dict[str, Any]:
        return {
            "state": OPEN,
            "reason": f"Open on {' and '.join(devices)}. It can sync once it is closed.",
            "needs_user_choice": False,
        }

    def _note_ahead(self, peer: Dict[str, Any], game_key: str, status: Dict[str, Any]) -> None:
        if status["state"] == "unavailable":
            return
        ahead = status["state"] in (mf.DOWNLOAD, mf.REMOTE_ONLY, mf.CONFLICT)
        self.store.note_ahead(
            game_key,
            peer["device_id"],
            status["remote_digest"] if ahead else "",
            status.get("remote_newest") or 0,
        )

    def _forget_overtaken(self, game_key: str, status: Dict[str, Any]) -> None:
        """Drop the notes on versions that the one just agreed with a peer continues."""
        for peer_id, note in self.store.ahead(game_key).items():
            if self._had(status, note["digest"]):
                self.store.note_ahead(game_key, peer_id, "")

    async def _compare_all(
        self, peers: List[Dict[str, Any]], game_key: str, refresh: bool = False
    ) -> List[Dict[str, Any]]:
        """Which version of a game each device has, next to ours. Writes nothing."""
        entry = await asyncio.to_thread(self.provider.get, game_key, refresh)
        local = await asyncio.to_thread(self.provider.manifest, game_key, False)

        async def compare(peer: Dict[str, Any]) -> Dict[str, Any]:
            try:
                if peer.get("problem"):
                    raise ProtocolError(peer["problem"])
                status = await self._compare(peer, game_key, refresh=False, local=local)
                self._note_ahead(peer, game_key, status)
            except Exception as exc:  # One device's trouble must not stop the rest.
                status = self._failure(game_key, exc)
                status["app_name"] = getattr(entry, "app_name", "")
            return self._with_peer(status, peer)

        return list(await asyncio.gather(*(compare(peer) for peer in peers)))

    def _failure(self, game_key: str, exc: Exception) -> Dict[str, Any]:
        self._log(f"{game_key}: {exc!r}")
        return {
            "game_key": game_key,
            "state": "error",
            "reason": str(exc) or type(exc).__name__,
            "unreachable": isinstance(exc, PeerUnavailable),
            "needs_user_choice": False,
            "action": "none",
            "ok": False,
        }

    @staticmethod
    def _had(status: Dict[str, Any], digest: str) -> bool:
        """Whether a peer had this version before the one it has now."""
        held, current = status["_held"], status["remote_digest"]
        return digest in held and (current not in held or held.index(digest) < held.index(current))

    @classmethod
    def _continues(cls, one: Dict[str, Any], other: Dict[str, Any]) -> bool:
        """Whether a peer's version is the same as another's, or came after it."""
        shared = combine(
            combine(tuple(one["rules"]), tuple(one["peer_rules"])), tuple(other["peer_rules"])
        )
        if one["_remote"].without(shared).digest == other["_remote"].without(shared).digest:
            return True

        # Back on an old version of its own: somebody restored it on purpose.
        went_back = other["remote_digest"] in other["_held"][:-1]
        return (
            cls._had(one, other["remote_digest"])
            and not cls._had(other, one["remote_digest"])
            and not went_back
        )

    def _decide(self, found: List[Dict[str, Any]]) -> Optional[str]:
        """Which device has the newest version: a peer's id, or "" for this one.

        ``None`` if nobody can tell. The rival versions are then marked as a
        conflict, also when it is two peers that disagree and not us.
        """
        newer = [s for s in found if s["state"] in (mf.DOWNLOAD, mf.REMOTE_ONLY)]
        rivals = newer + [s for s in found if s["state"] == mf.CONFLICT]
        if not rivals:
            return ""
        for candidate in newer:
            if all(self._continues(candidate, rival) for rival in rivals):
                return candidate["peer_id"]
        for status in newer:
            status["state"] = mf.CONFLICT
            status["needs_user_choice"] = True
            status["reason"] = "Several devices have newer versions that differ from each other."
        return None

    async def status_all(self, peers: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Status of every enabled, resolved game against each device."""
        reachable, offline = await self._split_reachable(peers)
        # One sweep for the whole batch; each status() then reuses the cache.
        games = await asyncio.to_thread(self.provider.list_games, True) if reachable else []
        await self.settle_rules(reachable, [entry.game_key for entry in games if entry.enabled])
        opened = await self._ask_open_games(reachable)
        statuses: List[Dict[str, Any]] = []

        for entry in games:
            if not entry.enabled or not entry.is_resolved:
                continue
            found = await self._compare_all(reachable, entry.game_key)
            self._decide(found)
            for status in found:
                if entry.game_key in opened and status["state"] not in NOT_SYNCED:
                    status.update(self._open_status(opened[entry.game_key]))
                statuses.append(self._public(status))
        return {"statuses": statuses, "offline": [peer["device_id"] for peer in offline]}

    @staticmethod
    def _with_peer(outcome: Dict[str, Any], peer: Dict[str, Any]) -> Dict[str, Any]:
        return {**outcome, "peer_id": peer["device_id"], "peer_name": peer.get("name", "")}

    # -- acting ------------------------------------------------------------

    async def sync_game(
        self,
        peer: Dict[str, Any],
        game_key: str,
        resolution: Optional[str] = None,
        refresh: bool = True,
        automatic: bool = False,
        expect: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Sync one game with one device.

        ``resolution`` is the user's answer to a conflict: ``"local"`` to keep
        this device's save, ``"remote"`` to keep the peer's. Without it, a
        conflict is reported and nothing is written.

        ``expect`` is the peer's version the decision was based on; if it has
        another one by now, nothing is written either.

        An ``automatic`` sync respects the peer's wish not to have any for this
        game.
        """
        async with self._lock_for(game_key):
            started = time.time()
            status = await self.status(peer, game_key, refresh=refresh)
            state = status.get("state")

            if state in ("unavailable", "remote_missing", "error"):
                return {**status, "action": "none", "ok": False}

            if status.get("peer_running"):
                return {
                    **status,
                    **self._open_status([peer.get("name") or "the other device"]),
                    "action": "none",
                    "ok": False,
                }
            if automatic and not status.get("peer_auto_sync", True):
                self._log(f"{game_key}: {peer.get('name')} only syncs it by hand")
                return {**status, "needs_user_choice": False, "action": "none", "ok": True}

            if expect is not None and status["remote_digest"] != expect:
                raise ProtocolError(
                    f"the save on {peer.get('name') or 'the other device'} changed meanwhile; "
                    "sync again"
                )

            if state in (mf.IN_SYNC, mf.EMPTY):
                # Nothing to move: record the agreed state so the next
                # comparison has an ancestor to reason about.
                if state == mf.IN_SYNC and status.get("local_digest"):
                    self.store.record_sync(
                        game_key, peer["device_id"], status["local_digest"], "none"
                    )
                return {**status, "action": "none", "ok": True}

            if resolution == KEEP_LOCAL:
                action = protocol.DIRECTION_UPLOAD
            elif resolution == KEEP_REMOTE:
                action = protocol.DIRECTION_DOWNLOAD
            elif state == mf.CONFLICT:
                self._log(f"{game_key}: conflict, waiting for the user to choose")
                return {**status, "action": "none", "ok": False}
            elif state in (mf.UPLOAD, mf.LOCAL_ONLY):
                action = protocol.DIRECTION_UPLOAD
            else:
                action = protocol.DIRECTION_DOWNLOAD

            peer_rules = tuple(status.get("peer_rules") or ())
            self._log(f"{game_key}: {action} to/from {peer.get('name')}")
            uploading = action == protocol.DIRECTION_UPLOAD
            transfer = self.client.upload if uploading else self.client.download
            try:
                with self.store.transferring(game_key, writing=not uploading):
                    result = await transfer(peer, game_key, peer_rules)
            except SaveBusy as exc:
                raise ProtocolError(str(exc)) from exc

            # The version just replaced is part of this device's history. So is one
            # the user turned down: other devices holding it are behind too, and
            # asking again for each would be noise. Only noted once done, because
            # a failed transfer has to ask again.
            turned_down = [status["remote_digest"]] if resolution else []
            self.store.note_held(
                game_key, *turned_down, status["local_digest"], result["digest"]
            )

            return {
                **status,
                "action": action,
                "ok": True,
                "resolution": resolution or "",
                "result": result,
                "elapsed": round(time.time() - started, 2),
            }

    async def sync_everywhere(
        self,
        peers: List[Dict[str, Any]],
        game_key: str,
        resolution: Optional[str] = None,
        resolution_peer: str = "",
        automatic: bool = False,
    ) -> List[Dict[str, Any]]:
        """Sync one game with every device, so that all end up on the same save.

        ``resolution`` answers a conflict for all of them: keep this device's
        version, or the one ``resolution_peer`` has. Returns one
        outcome per device, with state ``offline`` for those that do not answer.

        Nothing happens while the game is open somewhere.
        """
        reachable, offline = await self._split_reachable(peers)
        await self.settle_rules(reachable, [game_key])
        opened = (await self._ask_open_games(reachable)).get(game_key, [])
        if opened:
            held = {"game_key": game_key, **self._open_status(opened), "action": "none", "ok": False}
            outcomes = [self._with_peer(held, peer) for peer in reachable]
        else:
            outcomes = await self._sync_with(
                reachable, game_key, resolution, resolution_peer, refresh=True, automatic=automatic
            )
        return outcomes + [
            self._with_peer(
                {
                    "game_key": game_key,
                    "state": "offline",
                    "reason": f"{peer.get('name') or 'That device'} is not on the network.",
                    "needs_user_choice": False,
                    "action": "none",
                    "ok": False,
                },
                peer,
            )
            for peer in offline
        ]

    async def _sync_with(
        self,
        peers: List[Dict[str, Any]],
        game_key: str,
        resolution: Optional[str] = None,
        resolution_peer: str = "",
        refresh: bool = False,
        automatic: bool = False,
    ) -> List[Dict[str, Any]]:
        """Compare everyone's version, settle which one wins, and only then move it.

        With a conflict nothing is written on any device.
        """
        found = await self._compare_all(peers, game_key, refresh)
        outcomes = {
            status["peer_id"]: {**self._public(status), "action": "none", "ok": False}
            for status in found
        }
        for status in found:
            if status.get("peer_running"):
                held = self._open_status([status["peer_name"]])
                return [{**outcome, **held} for outcome in outcomes.values()]

        taking_part = [
            status
            for status in found
            if status["state"] not in ("error", "unavailable", "remote_missing")
            and (not automatic or status["peer_auto_sync"])
        ]
        winner = self._decide(taking_part)
        versions = {
            s["peer_id"]: (s["local_digest"], s["remote_digest"]) for s in taking_part
        }
        if resolution and self._asked.get(game_key) == versions:
            # Only for the versions the user was shown. Any other is asked again.
            winner = resolution_peer if resolution == KEEP_REMOTE else ""
        if winner is None:
            self._log(f"{game_key}: conflict, waiting for the user to choose")
            self._asked[game_key] = versions
            for status in taking_part:
                outcomes[status["peer_id"]].update(self._public(status))
            return list(outcomes.values())

        by_id = {peer["device_id"]: peer for peer in peers}
        expected = {s["peer_id"]: s["remote_digest"] for s in taking_part}

        async def move(peer_id: str, keep: str) -> bool:
            try:
                outcome = await self.sync_game(
                    by_id[peer_id], game_key, keep, False, automatic, expected[peer_id]
                )
            except Exception as exc:
                outcome = self._failure(game_key, exc)
            outcomes[peer_id] = self._with_peer(outcome, by_id[peer_id])
            return outcome["ok"]

        if winner and not await move(winner, KEEP_REMOTE):
            return list(outcomes.values())  # Without it there is nothing to pass on.
        for status in taking_part:
            peer_id = status["peer_id"]
            if peer_id == winner or status["state"] == mf.IN_SYNC:
                self._forget_overtaken(game_key, status)
            if peer_id == winner:
                continue
            if not winner and status["state"] in (mf.IN_SYNC, mf.EMPTY):
                if status["state"] == mf.IN_SYNC:
                    self.store.record_sync(game_key, peer_id, status["local_digest"], "none")
                outcomes[peer_id]["ok"] = True
            else:
                await move(peer_id, KEEP_LOCAL)
        self._asked.pop(game_key, None)
        return list(outcomes.values())

    async def sync_all(
        self, peers: List[Dict[str, Any]], automatic: bool = False
    ) -> Dict[str, Any]:
        """Sync every game with every device, leaving conflicts for the user.

        Games open on some device are left out, and in an ``automatic`` run also
        those set to sync by hand only.
        """
        reachable, offline = await self._split_reachable(peers)
        games = await asyncio.to_thread(self.provider.list_games, True) if reachable else []
        await self.settle_rules(reachable, [entry.game_key for entry in games if entry.enabled])
        opened = await self._ask_open_games(reachable)
        waiting: List[Dict[str, Any]] = []
        synced: List[Dict[str, Any]] = []
        conflicts: List[Dict[str, Any]] = []
        failures: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []

        for entry in games:
            if not entry.enabled:
                continue
            if automatic and not entry.auto_sync:
                continue
            name = {"game_key": entry.game_key, "app_name": entry.app_name}
            if not entry.is_resolved:
                # Reported rather than dropped: a game whose save folder never
                # resolved is exactly the case that used to look like a clean
                # run with nothing to do.
                skipped.append(
                    {
                        **name,
                        "reason": entry.unresolved_reason
                        or "No save folder resolved on this device.",
                    }
                )
                continue

            devices = list(opened.get(entry.game_key, []))
            if entry.game_key in self.store.running_games and "this device" not in devices:
                devices.append("this device")  # Opened since this run began.
            if devices:
                waiting.append({**name, "reason": self._open_status(devices)["reason"]})
                continue

            outcomes = await self._sync_with(reachable, entry.game_key, automatic=automatic)
            for outcome in outcomes:
                if outcome["state"] == "error":
                    failures.append(
                        {**name, "error": outcome["reason"], "peer_name": outcome["peer_name"]}
                    )
                elif outcome["state"] == OPEN:
                    waiting.append({**name, "reason": outcome["reason"]})
                elif outcome["state"] == mf.CONFLICT and not outcome["ok"]:
                    conflicts.append(outcome)
                elif outcome["action"] != "none":
                    synced.append(outcome)
            if outcomes and all(outcome["state"] in NOT_SYNCED for outcome in outcomes):
                skipped.append({**name, "reason": outcomes[0].get("reason", "")})

            # A device that dropped off the network: stop hammering it.
            gone = {o["peer_id"] for o in outcomes if o.get("unreachable")}
            if gone:
                offline += [peer for peer in reachable if peer["device_id"] in gone]
                reachable = [peer for peer in reachable if peer["device_id"] not in gone]
                if not reachable:
                    self._log("no device left to sync with, stopping")
                    break

        self._log(
            f"sync-all finished: {len(synced)} synced, "
            f"{len(conflicts)} conflict(s), {len(failures)} failure(s), "
            f"{len(skipped)} skipped, {len(waiting)} open, {len(offline)} device(s) offline"
        )
        return {
            "synced": synced,
            "conflicts": conflicts,
            "failures": failures,
            "skipped": skipped,
            "open": waiting,
            "offline": [peer.get("name", "") for peer in offline],
        }
