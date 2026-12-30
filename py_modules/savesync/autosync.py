"""Syncing on its own when a paired device shows up.

Both devices notice each other at about the same moment. The one with the lower
id starts at once; the other waits, then checks in case the first one could not
see it. Conflicts are left for the user, as in any other sync.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

#: Lets a device that has just woken up finish connecting.
SETTLE_DELAY = 2.0
#: Head start for the device whose turn it is.
SECOND_TURN_DELAY = 45.0
#: Shortest time between syncs caused by the same device coming and going.
MIN_INTERVAL = 60.0
RETRY_DELAY = 20.0


class AutoSync:
    def __init__(
        self,
        store,
        engine,
        online: Callable[[], Set[str]],
        peers: Callable[[], List[Dict[str, Any]]],
        report: Callable[[Dict[str, Any]], Awaitable[None]],
        logger: Optional[Callable[[str], None]] = None,
    ):
        self.store = store
        self.engine = engine
        self._online = online
        self._peers = peers
        self._report = report
        self._logger = logger
        self._present: Set[str] = set()
        self._tasks: Dict[str, asyncio.Task] = {}
        self._last: Dict[str, float] = {}
        self._turn = asyncio.Lock()

    def _log(self, message: str) -> None:
        if self._logger:
            self._logger(f"[auto] {message}")

    def _paired_online(self) -> Set[str]:
        return self._online() & set(self.store.peers)

    def peers_changed(self) -> None:
        """Call whenever a device appears, leaves or gets paired."""
        present = self._paired_online()
        arrived, self._present = present - self._present, present
        for device_id in arrived:
            task = self._tasks.get(device_id)
            if task is None or task.done():
                self._tasks[device_id] = asyncio.create_task(self._connected(device_id))

    async def stop(self) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def _connected(self, device_id: str) -> None:
        delay = SETTLE_DELAY
        if self.store.device_id > device_id:
            delay += SECOND_TURN_DELAY
        if device_id in self._last:
            delay = max(delay, self._last[device_id] + MIN_INTERVAL - time.monotonic())
        await asyncio.sleep(delay)

        for retry in (False, True):
            if not self.store.get_setting("auto_sync_on_connect", True):
                return
            async with self._turn:
                online = self._paired_online()
                if device_id not in online:
                    return
                # Everyone who is around, so what one brings reaches the rest.
                peers = [peer for peer in self._peers() if peer["device_id"] in online]
                try:
                    summary = await self.engine.sync_all(peers, automatic=True)
                    await self._report(summary)
                except Exception as exc:
                    self._log(f"sync on connect failed: {exc!r}")
                    summary = {"failures": [str(exc)]}
                self._last[device_id] = time.monotonic()
            if retry or not summary["failures"]:
                return
            # Most often the save was busy syncing with a third device.
            await asyncio.sleep(RETRY_DELAY)
