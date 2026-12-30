"""Entry point for the companion.

    LANSaveSync.exe                 start in the tray and open the interface
    LANSaveSync.exe --no-browser    start without opening a browser window
    LANSaveSync.exe --console       run headless, logging to the terminal

On a Mac the program is LAN Save Sync.app/Contents/MacOS/LANSaveSync.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
import threading
import webbrowser
from pathlib import Path

# When frozen by PyInstaller the shared core is bundled; in a source checkout it
# lives in ../py_modules.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_PY_MODULES = _REPO_ROOT / "py_modules"
if _PY_MODULES.is_dir():
    sys.path.insert(0, str(_PY_MODULES))

from savesync_win.app import (  # noqa: E402
    UI_PORT, SaveSyncApp, already_running, configure_logging,
)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="LANSaveSync", description="Sync non-Steam game saves with a Steam Deck or handheld."
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open the interface")
    parser.add_argument("--console", action="store_true", help="run without a tray icon")
    parser.add_argument("--verbose", action="store_true", help="verbose logging")
    return parser.parse_args(argv)


async def _run(args) -> int:
    app = SaveSyncApp()
    tray = None

    await app.start()

    if not args.console:
        from savesync_win.tray import Tray

        tray = Tray(app, asyncio.get_running_loop())
        if not tray.start():
            tray = None

    if not args.no_browser:
        app.open_ui()

    try:
        await app._stopping.wait()
    except asyncio.CancelledError:
        pass
    finally:
        if tray:
            tray.stop()
        with contextlib.suppress(Exception):
            await app.stop()
    return 0


def _run_mac(args) -> int:
    """Like :func:`_run`, with the icon on the main thread and the rest on another."""
    from savesync_win.tray import Tray

    app = SaveSyncApp()
    loop = asyncio.new_event_loop()
    tray = Tray(app, loop)
    if not tray.create():
        args.console = True
        return asyncio.run(_run(args))

    async def serve():
        await app.start()
        if not args.no_browser:
            app.open_ui()
        await app._stopping.wait()

    failed = []

    def work():
        try:
            loop.run_until_complete(serve())
        except Exception:
            logging.getLogger("savesync").exception("stopped by an error")
            failed.append(True)
        finally:
            tray.stop()

    worker = threading.Thread(target=work, name="savesync", daemon=True)
    worker.start()
    tray.run_mac()
    worker.join(10)
    return 1 if failed else 0


def main(argv=None) -> int:
    args = parse_args(argv)
    if already_running():
        if not args.no_browser:
            webbrowser.open(f"http://127.0.0.1:{UI_PORT}/")
        return 0
    configure_logging(args.verbose)

    if os.name == "nt":
        # Selector policy keeps aiohttp's behaviour consistent across Windows
        # versions and avoids Proactor's noisy shutdown warnings.
        with contextlib.suppress(AttributeError):
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    try:
        if sys.platform == "darwin" and not args.console:
            return _run_mac(args)
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
