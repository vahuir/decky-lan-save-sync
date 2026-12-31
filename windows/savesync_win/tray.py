"""System tray icon.

Optional: if pystray/Pillow are unavailable the app still runs headless and the
user reaches it at http://127.0.0.1:42139/.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from typing import Optional

LOG = logging.getLogger("savesync.tray")


def make_image(scale: int = 1):
    from PIL import Image, ImageDraw

    size = 64 * scale
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    # A cloud with an up/down arrow: "saves moving between devices".
    green, white = (76, 158, 87, 255), (255, 255, 255, 255)

    def at(*points):
        return [point * scale for point in points]

    draw.ellipse(at(6, 26, 34, 50), fill=green)
    draw.ellipse(at(22, 18, 52, 48), fill=green)
    draw.rectangle(at(16, 36, 50, 50), fill=green)
    draw.polygon(at(32, 20, 24, 32, 40, 32), fill=white)
    draw.rectangle(at(29, 32, 35, 44), fill=white)
    return image


class Tray:
    """Runs pystray on its own thread, calling back into the asyncio loop."""

    def __init__(self, app, loop: asyncio.AbstractEventLoop):
        self.app = app
        self.loop = loop
        self._icon = None
        self._thread: Optional[threading.Thread] = None

    def create(self) -> bool:
        try:
            import pystray
        except ImportError:
            LOG.info("pystray not available; running without a tray icon")
            return False

        menu = pystray.Menu(
            pystray.MenuItem("Open LAN Save Sync", self._open, default=True),
            pystray.MenuItem("Sync everything now", self._sync_all),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self._quit),
        )
        try:
            self._icon = pystray.Icon("LANSaveSync", make_image(), "LAN Save Sync", menu)
        except Exception as exc:
            LOG.warning("could not create the tray icon: %s", exc)
            return False
        self.app.notify = self._notify
        return True

    def start(self) -> bool:
        if not self.create():
            return False
        self._thread = threading.Thread(target=self._icon.run, name="tray", daemon=True)
        self._thread.start()
        return True

    def run_mac(self) -> None:
        """Show the icon until it is stopped. macOS only allows it on the main thread."""
        import AppKit

        tray = self

        class AppDelegate(AppKit.NSObject):
            def applicationShouldHandleReopen_hasVisibleWindows_(self, _app, _visible):
                # Opening the app again does not start a second copy.
                tray._open()
                return False

            def applicationWillTerminate_(self, _notification):
                # Logging out, or quitting from the Activity Monitor.
                try:
                    asyncio.run_coroutine_threadsafe(tray.app.stop(), tray.loop).result(5)
                except Exception as exc:
                    LOG.warning("did not shut down cleanly: %r", exc)

        delegate = AppDelegate.alloc().init()  # The application does not keep it alive.
        AppKit.NSApplication.sharedApplication().setDelegate_(delegate)
        self._icon.visible = True
        # By default pystray shows the icon from another thread.
        self._icon.run(setup=lambda _icon: None)

    def stop(self) -> None:
        if self._icon is not None:
            try:
                if sys.platform == "darwin":
                    from PyObjCTools import AppHelper

                    AppHelper.callAfter(self._icon.stop)
                else:
                    self._icon.stop()
            except Exception:
                pass

    def _notify(self, text: str) -> None:
        try:
            self._icon.notify(text, "LAN Save Sync")
        except Exception as exc:  # Not every system can. The interface asks as well.
            LOG.info("could not show a notification: %s", exc)

    # -- menu actions ------------------------------------------------------

    def _open(self, *_args) -> None:
        self.app.open_ui()

    def _sync_all(self, *_args) -> None:
        async def run():
            try:
                await self.app.engine.sync_all(self.app._live_peers())
            except Exception as exc:
                LOG.warning("tray sync failed: %s", exc)

        asyncio.run_coroutine_threadsafe(run(), self.loop)

    def _quit(self, *_args) -> None:
        self.stop()
        asyncio.run_coroutine_threadsafe(self.app.stop(), self.loop)
