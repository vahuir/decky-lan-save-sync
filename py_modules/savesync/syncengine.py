"""Orchestration: decide what a game needs, then do it.

Kept separate from the transport so the decision logic stays testable without a
network, and so both the automatic (game-close) and manual (button) paths go
through exactly the same code.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import manifest as mf
from . import paths
from . import protocol
from .protocol import PeerUnavailable, ProtocolError
from .rules import combine, normalise

# What the user picked in the conflict dialog.
KEEP_LOCAL = "local"
KEEP_REMOTE = "remote"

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
                "a non-Steam shortcut or an installed Steam game without Steam Cloud.",
                "needs_user_choice": False,
                "local_files": local.file_count,
                "local_size": local.total_size,
            }

        # Both devices' rules apply, so it is enough to set them on either one.
        rules = self.provider.rules_for(game_key)
        try:
            peer_rules = normalise(remote_meta.get("excludes") or [])
        except ValueError as exc:
            raise ProtocolError(f"the other device sent invalid sync rules: {exc}") from exc
        shared = combine(rules, peer_rules)
        local, remote = local.without(shared), remote.without(shared)

        ancestor = self.store.last_sync_digest(game_key, peer["device_id"])
        decision = mf.decide(local, remote, ancestor)
        if decision.state == mf.CONFLICT:
            decision = self._settle(decision, local, remote, game_key, peer, remote_meta)

        payload = decision.to_dict()
        payload["game_key"] = game_key
        payload["app_name"] = local_entry.app_name
        payload["save_path"] = local_entry.save_path
        payload["prefix"] = local_entry.prefix
        payload["prefix_source"] = local_entry.prefix_source
        payload["save_source"] = local_entry.save_source
        payload["local_platform"] = "windows" if paths.is_windows() else "linux"
        # Where the *other* device keeps this save, so each side can show both.
        payload["remote_save_path"] = remote_meta.get("save_path", "")
        payload["remote_save_source"] = remote_meta.get("save_source", "")
        payload["remote_prefix"] = remote_meta.get("prefix", "")
        payload["remote_prefix_source"] = remote_meta.get("prefix_source", "")
        payload["remote_platform"] = remote_meta.get("platform", "")
        payload["rules"] = list(rules)
        payload["peer_rules"] = list(peer_rules)
        payload["peer_supports_rules"] = "excludes" in remote_meta
        payload["peer_id"] = peer["device_id"]
        payload["peer_name"] = peer.get("name", "")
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

        async def answers(peer: Dict[str, Any]) -> bool:
            if not peer.get("address"):
                return False
            try:
                await self.client.probe(peer["address"], int(peer.get("port") or 0))
            except PeerUnavailable:
                return False
            except ProtocolError:
                pass  # It is there; the sync itself will say what is wrong.
            return True

        up = await asyncio.gather(*(answers(peer) for peer in peers))
        return (
            [peer for peer, ok in zip(peers, up) if ok],
            [peer for peer, ok in zip(peers, up) if not ok],
        )

    async def status_all(self, peers: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Status of every enabled, resolved game against each device."""
        reachable, offline = await self._split_reachable(peers)
        # One sweep for the whole batch; each status() then reuses the cache.
        games = await asyncio.to_thread(self.provider.list_games, True) if reachable else []
        statuses: List[Dict[str, Any]] = []

        async def compare(peer: Dict[str, Any], entry, local: mf.Manifest) -> Dict[str, Any]:
            try:
                status = await self.status(peer, entry.game_key, refresh=False, local=local)
            except (PeerUnavailable, ProtocolError) as exc:
                status = {
                    "game_key": entry.game_key,
                    "app_name": entry.app_name,
                    "state": "error",
                    "reason": str(exc),
                    "needs_user_choice": False,
                }
            return self._with_peer(status, peer)

        for entry in games:
            if not entry.enabled or not entry.is_resolved:
                continue
            local = await asyncio.to_thread(self.provider.manifest, entry.game_key, False)
            statuses += await asyncio.gather(*(compare(p, entry, local) for p in reachable))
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
    ) -> Dict[str, Any]:
        """Sync one game.

        ``resolution`` is the user's answer to a conflict: ``"local"`` to keep
        this device's save, ``"remote"`` to keep the peer's. Without it, a
        conflict is reported and nothing is written.
        """
        async with self._lock_for(game_key):
            started = time.time()
            status = await self.status(peer, game_key, refresh=refresh)
            state = status.get("state")

            if state in ("unavailable", "remote_missing", "error"):
                return {**status, "action": "none", "ok": False}

            if resolution == KEEP_LOCAL:
                action = protocol.DIRECTION_UPLOAD
            elif resolution == KEEP_REMOTE:
                action = protocol.DIRECTION_DOWNLOAD
            elif state == mf.CONFLICT:
                self._log(f"{game_key}: conflict, waiting for the user to choose")
                return {**status, "action": "none", "ok": False}
            elif state in (mf.UPLOAD, mf.LOCAL_ONLY):
                action = protocol.DIRECTION_UPLOAD
            elif state in (mf.DOWNLOAD, mf.REMOTE_ONLY):
                action = protocol.DIRECTION_DOWNLOAD
            else:
                # Already in sync, or nothing anywhere: record the agreed state
                # so the next comparison has an ancestor to reason about.
                if state == mf.IN_SYNC and status.get("local_digest"):
                    self.store.record_sync(
                        game_key,
                        peer["device_id"],
                        status["local_digest"],
                        "none",
                    )
                return {**status, "action": "none", "ok": True}

            peer_rules = tuple(status.get("peer_rules") or ())
            if (
                action == protocol.DIRECTION_UPLOAD
                and status.get("rules")
                and not status.get("peer_supports_rules")
            ):
                # An older version would take the files we leave out for deleted
                # ones, and delete its own copies.
                raise ProtocolError(
                    f"Update Local Saves Sync on {peer.get('name') or 'the other device'}: "
                    "its version cannot leave files out of a sync."
                )

            self._log(f"{game_key}: {action} to/from {peer.get('name')}")
            if action == protocol.DIRECTION_UPLOAD:
                result = await self.client.upload(peer, game_key, peer_rules)
            else:
                result = await self.client.download(peer, game_key, peer_rules)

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
    ) -> List[Dict[str, Any]]:
        """Sync one game with every device, so that all end up on the same save.

        ``resolution`` answers the conflict with ``resolution_peer`` only; that
        device goes first so the rest receive whatever was chosen. Returns one
        outcome per device, with state ``offline`` for those that do not answer.
        """
        reachable, offline = await self._split_reachable(peers)
        outcomes = await self._sync_with(
            reachable, game_key, resolution, resolution_peer, refresh=True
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
    ) -> List[Dict[str, Any]]:
        outcomes: Dict[str, Dict[str, Any]] = {}

        async def sync(peer: Dict[str, Any], answer: Optional[str], sweep: bool) -> Dict[str, Any]:
            try:
                outcome = await self.sync_game(peer, game_key, answer, refresh=sweep)
            except Exception as exc:  # One device's trouble must not stop the rest.
                self._log(f"{game_key}: failed with {peer.get('name')}: {exc!r}")
                outcome = {
                    "game_key": game_key,
                    "state": "error",
                    "reason": str(exc) or type(exc).__name__,
                    "unreachable": isinstance(exc, PeerUnavailable),
                    "needs_user_choice": False,
                    "action": "none",
                    "ok": False,
                }
            return self._with_peer(outcome, peer)

        ordered = sorted(peers, key=lambda peer: peer["device_id"] != resolution_peer)
        behind: List[Dict[str, Any]] = []
        for index, peer in enumerate(ordered):
            answer = resolution if peer["device_id"] == resolution_peer else None
            outcome = await sync(peer, answer, refresh and index == 0)
            outcomes[peer["device_id"]] = outcome
            if outcome["action"] == protocol.DIRECTION_DOWNLOAD:
                # The devices already visited have not seen this version.
                behind = [
                    earlier
                    for earlier in ordered[:index]
                    if outcomes[earlier["device_id"]]["state"] not in ("error", "remote_missing")
                ]

        for peer in behind:
            outcome = await sync(peer, None, False)
            # "Already up to date" would hide what the first visit did.
            if outcome["action"] != "none" or not outcome["ok"]:
                outcomes[peer["device_id"]] = outcome
        return list(outcomes.values())

    async def sync_all(self, peers: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Sync every game with every device, leaving conflicts for the user."""
        reachable, offline = await self._split_reachable(peers)
        games = await asyncio.to_thread(self.provider.list_games, True) if reachable else []
        synced: List[Dict[str, Any]] = []
        conflicts: List[Dict[str, Any]] = []
        failures: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []

        for entry in games:
            if not entry.enabled:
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

            outcomes = await self._sync_with(reachable, entry.game_key)
            for outcome in outcomes:
                if outcome["state"] == "error":
                    failures.append(
                        {**name, "error": outcome["reason"], "peer_name": outcome["peer_name"]}
                    )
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
            f"{len(skipped)} skipped, {len(offline)} device(s) offline"
        )
        return {
            "synced": synced,
            "conflicts": conflicts,
            "failures": failures,
            "skipped": skipped,
            "offline": [peer.get("name", "") for peer in offline],
        }
