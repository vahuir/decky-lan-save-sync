"""Orchestration: decide what a game needs, then do it.

Kept separate from the transport so the decision logic stays testable without a
network, and so both the automatic (game-close) and manual (button) paths go
through exactly the same code.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, List, Optional

from . import manifest as mf
from . import paths
from . import protocol
from .protocol import PeerUnavailable, ProtocolError
from .rules import combine, normalise

# What the user picked in the conflict dialog.
KEEP_LOCAL = "local"
KEEP_REMOTE = "remote"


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
    ) -> Dict[str, Any]:
        """Compare both sides and report what a sync would do.

        ``refresh`` re-enumerates this device's games first. Callers looping over
        many games should refresh once themselves and pass ``False``: a rescan
        re-parses shortcuts.vdf and re-runs the heuristic folder search for
        *every* game, so doing it per game is quadratic.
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

        # The provider was refreshed just above (or deliberately not), so the
        # manifest must not trigger another sweep of its own.
        local = await asyncio.to_thread(self.provider.manifest, game_key, False)
        detail = await self.client.remote_manifest_detail(peer, game_key)
        remote, remote_meta = detail if detail else (None, {})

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

    async def status_all(self, peer: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Status for every enabled, resolved game on this device."""
        # One sweep for the whole batch; each status() then reuses the cache.
        games = await asyncio.to_thread(self.provider.list_games, True)
        results: List[Dict[str, Any]] = []
        for entry in games:
            if not entry.enabled or not entry.is_resolved:
                continue
            try:
                results.append(await self.status(peer, entry.game_key, refresh=False))
            except (PeerUnavailable, ProtocolError) as exc:
                results.append(
                    {
                        "game_key": entry.game_key,
                        "app_name": entry.app_name,
                        "state": "error",
                        "reason": str(exc),
                        "needs_user_choice": False,
                    }
                )
        return results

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

            return {
                **status,
                "action": action,
                "ok": True,
                "resolution": resolution or "",
                "result": result,
                "elapsed": round(time.time() - started, 2),
            }

    async def sync_all(
        self,
        peer: Dict[str, Any],
        skip_conflicts: bool = True,
    ) -> Dict[str, Any]:
        """Sync every game that can be resolved without asking the user."""
        games = await asyncio.to_thread(self.provider.list_games, True)
        synced: List[Dict[str, Any]] = []
        conflicts: List[Dict[str, Any]] = []
        failures: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []

        for entry in games:
            if not entry.enabled:
                continue
            if not entry.is_resolved:
                # Reported rather than dropped: a game whose save folder never
                # resolved is exactly the case that used to look like a clean
                # run with nothing to do.
                skipped.append(
                    {
                        "game_key": entry.game_key,
                        "app_name": entry.app_name,
                        "reason": entry.unresolved_reason
                        or "No save folder resolved on this device.",
                    }
                )
                continue
            try:
                outcome = await self.sync_game(peer, entry.game_key, refresh=False)
            except (PeerUnavailable, ProtocolError) as exc:
                failures.append(
                    {"game_key": entry.game_key, "app_name": entry.app_name, "error": str(exc)}
                )
                if isinstance(exc, PeerUnavailable):
                    # The peer dropped off the network; stop hammering it.
                    self._log("peer unreachable, aborting sync-all")
                    break
                continue

            if outcome.get("state") == mf.CONFLICT and not outcome.get("ok"):
                conflicts.append(outcome)
            elif outcome.get("action") in (
                protocol.DIRECTION_UPLOAD,
                protocol.DIRECTION_DOWNLOAD,
            ):
                synced.append(outcome)
            elif outcome.get("state") in (mf.EMPTY, "unavailable", "remote_missing"):
                skipped.append(
                    {
                        "game_key": entry.game_key,
                        "app_name": entry.app_name,
                        "reason": outcome.get("reason", ""),
                    }
                )

        self._log(
            f"sync-all finished: {len(synced)} synced, "
            f"{len(conflicts)} conflict(s), {len(failures)} failure(s), "
            f"{len(skipped)} skipped"
        )
        return {
            "synced": synced,
            "conflicts": conflicts,
            "failures": failures,
            "skipped": skipped,
            "peer_name": peer.get("name", ""),
        }
