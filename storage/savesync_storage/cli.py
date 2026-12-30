"""Commands of the storage.

    run                       start it (the default)
    pair                      show a code to pair a device
    status                    devices, and where the saves are
    games                     what it is keeping
    versions GAME             older versions of a game
    restore GAME VERSION      bring one back, on every device
    forget DEVICE             unpair a device

Everything but ``run`` talks to the storage already running with the same folder.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from savesync.util import human_size
from savesync.version import VERSION

from .app import CONTROL_FILE, StorageApp

# From when it was called receiver, up to 0.6.0.
OLD_VARIABLE = "SAVESYNC_RECEIVER_DATA"
OLD_FOLDER = "SaveSyncReceiver"


def default_data() -> Path:
    chosen = os.environ.get("SAVESYNC_STORAGE_DATA") or os.environ.get(OLD_VARIABLE)
    if chosen:
        return Path(chosen)
    folder, old = Path.home() / "LANSaveSync-storage", Path.home() / OLD_FOLDER
    return old if old.is_dir() and not folder.exists() else folder


class CommandError(Exception):
    pass


def ask(data: Path, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Send a command to the storage that is running with this folder."""
    try:
        control = json.loads((data / CONTROL_FILE).read_text())
        request = urllib.request.Request(
            f"http://127.0.0.1:{int(control['port'])}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-Control-Key": control["key"], "Content-Type": "application/json"},
        )
        # No proxies: this never leaves the computer.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=120) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise CommandError(json.load(exc).get("error", str(exc))) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise CommandError(f"the storage is not running with the folder {data}") from exc


def when(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch)) if epoch else "never"


async def serve(args) -> None:
    app = StorageApp(args.data, args.name, args.port)
    stop = asyncio.Event()
    for name in ("SIGINT", "SIGTERM"):
        try:
            asyncio.get_running_loop().add_signal_handler(getattr(signal, name), stop.set)
        except NotImplementedError:
            pass  # Windows: Ctrl+C arrives as KeyboardInterrupt instead.
    try:
        await app.start()
        await stop.wait()
    finally:
        await app.stop()


def run(args) -> None:
    try:
        ask(args.data, "/status")
    except CommandError:
        pass
    else:
        raise CommandError(f"the storage is already running with the folder {args.data}")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    try:
        asyncio.run(serve(args))
    except KeyboardInterrupt:
        pass


def pair(args) -> None:
    answer = ask(args.data, "/pair", {})
    print(f"Code: {answer['code']}   (valid for {answer['seconds']} seconds)")
    print(f"On the other device, choose \"{answer['name']}\" and enter it.")


def status(args) -> None:
    answer = ask(args.data, "/status")
    print(f"{answer['name']} · version {answer['version']} · port {answer['port']}")
    print(f"Saves: {answer['saves']}")
    for device in answer["devices"]:
        seen = "online" if device["online"] else f"last seen {when(device['last_seen'])}"
        print(f"  {device['name']}: {seen}")
    if not answer["devices"]:
        print("No paired devices yet: use the pair command.")


def games(args) -> None:
    found = ask(args.data, "/games")["games"]
    for game in found:
        print(f"{game['name']}  ({game['user']})")
        print(
            f"  {game['key']} · {game['files']} files · {human_size(game['size'])}"
            f" · changed {when(game['changed'])} · {game['versions']} older versions"
        )
    if not found:
        print("Nothing received yet.")


def versions(args) -> None:
    answer = ask(args.data, "/versions", {"game": args.game})
    print(f"{answer['name']}  ({answer['key']})")
    for version in answer["versions"]:
        print(f"  {version['name']} · {human_size(version['size'])}")
    if not answer["versions"]:
        print("  No older versions.")


def restore(args) -> None:
    answer = ask(args.data, "/restore", {"game": args.game, "version": args.version})
    print(f"Restored {answer['name']}. The other devices get it as they connect.")


def forget(args) -> None:
    print(f"Unpaired {ask(args.data, '/forget', {'device': args.device})['name']}.")


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="LANSaveSync-storage",
        description="Keeps the newest save of every game for your other devices.",
    )
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument(
        "--data", type=Path, default=default_data(),
        help="folder for the saves (default: %(default)s, or SAVESYNC_STORAGE_DATA)",
    )
    parser.set_defaults(action=run, name="", port=0)
    commands = parser.add_subparsers(metavar="COMMAND")

    def command(action, text):
        sub = commands.add_parser(action.__name__, help=text)
        sub.set_defaults(action=action)
        return sub

    sub = command(run, "start the storage (the default)")
    sub.add_argument("--name", default="", help="name shown on the other devices")
    sub.add_argument("--port", type=int, default=0, help="TCP port for syncing")
    command(pair, "show a code to pair a device")
    command(status, "show the devices and where the saves are")
    command(games, "list the games it is keeping")
    command(versions, "list the older versions of a game").add_argument("game")
    sub = command(restore, "bring an older version back, on every device")
    sub.add_argument("game")
    sub.add_argument("version", help="as shown by the versions command")
    command(forget, "unpair a device").add_argument("device")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parse_args(argv)
    args.data = args.data.expanduser().resolve()
    try:
        args.action(args)
    except CommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
