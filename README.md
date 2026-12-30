# Local Saves Sync

Sync the save files of **non-Steam games**, and of **Steam games without Steam
Cloud**, between a SteamOS/Linux handheld and a Windows PC, over your local network.

Steam Cloud already does this for the Steam games that support it. It does nothing for the Epic, GOG,
itch.io and emulator titles you added to Steam as non-Steam shortcuts,
nor for Steam games whose developer never enabled it — those saves stay on whichever device you happened to play on. This project fills that
gap, and tries to feel like Steam Cloud while doing it: pair once, then your
saves follow you between the couch and the desk, with a conflict dialog when
both sides changed.

```
┌──────────────────────────┐          same LAN          ┌──────────────────────────┐
│  Steam Deck / handheld   │◄──────────────────────────►│      Windows PC          │
│  Decky plugin            │   discovery  (UDP 42138)   │  SaveSync.exe (tray)     │
│                          │   sync API   (TCP 42137)   │                          │
│  compatdata/<id>/pfx/    │                            │  %APPDATA%, Documents,   │
│    drive_c/users/        │                            │  Saved Games, ...        │
│      steamuser/...       │                            │                          │
└──────────────────────────┘                            └──────────────────────────┘
```

## How it works

A non-Steam game on Linux runs under Proton, which gives it a Windows-shaped
home inside its own prefix:

```
steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser/AppData/Roaming/Balatro
```

On Windows the same game writes to:

```
C:\Users\<you>\AppData\Roaming\Balatro
```

Those are the *same path* relative to a user profile. So the save database ships
a single entry per game, written with Windows placeholders, and each device
resolves it against its own idea of a profile:

```json
"balatro": { "name": "Balatro", "saves": [{ "path": "<winAppData>/Balatro" }] }
```

Games that are not in the database are found by scanning the prefix for a folder
matching the shortcut's name, skipping caches, logs and crash dumps. Anything
still unresolved can be pointed at the right folder by hand.

## Steam games without Steam Cloud

Installed Steam games are checked against the metadata the Steam client keeps on
disk. A game is included only when that metadata says it has no cloud storage at
all; a game with Steam Cloud, or one Steam has no information about, is left
alone. That also leaves out the few games that have cloud storage but do not
advertise it on their store page.

The game must be installed on both devices. Games running their native Linux version save outside
Proton, so their folder has to be picked by hand. The save folder is often a
guess, and for online games it may hold only settings or caches, so check it and
turn off *Sync this game* where there is nothing worth syncing. The whole feature
can be turned off with *Include Steam games without Steam Cloud*.

## Which saves belong together

A save is matched across devices by **Steam user and game**. Steam games go by their Steam
id, and non-Steam shortcuts by name, since the id Steam gives those differs on each device.

If one device has a game from Steam and another has it as a shortcut, match them by hand:
*Link…* on the PC, or *Same game on another device* in its options on the handheld. Doing it
on one of the two is enough.

Steam users who share a device usually share the save folder too. The save there counts as
belonging to whoever **played the game there last**, and it is left alone while somebody else
is signed in. When another user starts playing over it, it is not taken for a newer version
of their own save: if they already have one elsewhere, you are asked which to keep.

## A receiver that is always on

Two devices only sync while both are on. To avoid that, run the
[receiver](receiver/README.md) on a computer that stays on, with Linux, macOS or Windows. It
needs no games installed: it keeps the newest version of every save, plus the last 30, and
hands them out as devices connect. Pair each device with it like with any other.

## Games the database has never heard of

No hand-written list keeps up with what people actually play, so a game that
resolves to nothing gets looked up on [PCGamingWiki](https://www.pcgamingwiki.com)
and cached on the device that asked. The wiki's save locations are translated
into the same placeholders the shipped database uses, so a looked-up game
resolves on both sides exactly like a curated one.

Per-account and wildcard folders (`.../Steam/76561198.../SaveGames`) are trimmed
back to the game's own folder, and a path that would expand to a whole profile
directory is refused outright — syncing all of `AppData` is never the answer.

Lookups stay out of the way: resolution itself only ever reads the cache, so the
plugin is exactly as fast and as offline-capable as before. Fetching happens in
the background at startup, once before auto-syncing a game nothing could place,
and on demand from a game's options. Turn it off in the settings if you would
rather stay entirely offline.

Nothing fetched is redistributed — the cache lives on your device, and
`data/gamedb.json` stays hand-written.

## Choosing the folder and the files

A game's options on the handheld let you **choose the save folder** when the
detected one is missing or wrong. On the PC, use *Change folder…* next to the game. A
folder shared by many games, such as your home folder or all of `AppData`, is
refused.

**Choose what to sync** (*Choose files…* on the PC) goes further and leaves out single files, whole folders, or
names such as `*.ini` — handy to keep different graphics settings on each device.
What you leave out stays as it is on both: it is not compared, sent, overwritten or
deleted. The rules of both devices are added together, so setting them on
either one is enough. Both devices need version 0.4.0 or later for this. After
changing the rules, the next sync may ask once which save to keep.

## Conflict handling

Every sync records the manifest of what both devices agreed on. Next time, the
current state of each side is compared against that common ancestor:

| Local | Remote | Result |
|-------|--------|--------|
| unchanged | unchanged | already in sync |
| changed | unchanged | upload |
| unchanged | changed | download |
| **changed** | **changed** | **conflict — you choose** |

A conflict shows both saves side by side with their timestamps and file counts,
marks the newer one, and writes nothing until you pick. The losing side is
archived first, so the choice is reversible from the backups list.

Content is compared by hash, not timestamp, so copying a save between devices
does not by itself register as a change.

## Install

Grab both files from the [latest release](https://github.com/vahuir/decky-local-saves-sync/releases/latest):

**Handheld** — install `decky-local-saves-sync.zip` through Decky Loader
(*Developer → Install Plugin from ZIP*). Requires [Decky Loader](https://decky.xyz).

**Windows PC** — run `SaveSync.exe`. No installer; it sits in the system tray.
Allow it through the firewall on **private** networks when prompted. To have it always
running, turn on *Start with Windows* in its settings.

**Mac** — `SaveSync.app` does the same from the menu bar. See [On a Mac](#on-a-mac).

Then pair them: on the handheld tap **Show pairing code for this device**, and
enter the 6-digit code on the PC (or the other way round). Both devices must be
on the same network.

## On a Mac

Download `SaveSync-mac-arm64.zip` from the
[latest release](https://github.com/vahuir/decky-local-saves-sync/releases/latest), unzip it
and move `SaveSync.app` to *Applications*. It is for Macs with Apple silicon and macOS 11 or
later; the receiver is `savesync-receiver-mac-arm64.zip`.

- When macOS asks, **allow access to the local network**. Without it the other devices are
  not found. It can be changed in *System Settings → Privacy & Security → Local Network*.
- The app is not signed by a registered developer, so macOS refuses to open it at first.
  Allow it in *System Settings → Privacy & Security*.
- Games run natively on a Mac and not all of them save where the Windows version would, so a
  save folder is only used once it exists. Play the game once, or use *Change folder…*. That
  is also the way for games inside CrossOver and the like.
- Some games write different saves on each system. Try one you can afford to lose first.

Its data is in `~/Library/Application Support/LocalSavesSync`.

To build both on a Mac, also an Intel one, with Python 3.11 or later:

```bash
python3 -m venv .venv
.venv/bin/pip install -r windows/requirements-build.txt
PYTHON=.venv/bin/python scripts/package_mac.sh     # leaves the zips in out/
```

## Using it

Once paired, the plugin syncs a game's save when you close it and pulls the
newest save before you launch it, mirroring Steam Cloud. You can also sync any
game — or everything — by hand from either device.

When a paired device appears on the network, both are brought up to date on their own.
You only have to step in for conflicts. Turn off *Sync when a device connects* to keep it
manual.

Before moving anything, every device reports which games it has open and which version of
each save it has. A game open on any of them waits until it is closed. The newest version
then goes to all the others, and if the versions contradict each other nothing changes on
any device until you choose. On Windows and macOS, a game counts as open while a program from its
install folder is running.

All devices need the same version up to the second number: 0.6 does not sync with 0.5.

With more than two devices, pair each one with the others, or all of them with a receiver. Every sync covers all the
paired devices that are on, and passes the newest save on to the rest. A device that is
off catches up the next time one syncs with it.

These settings can be turned off if you would rather sync only on demand. To do that
for a single game, turn off *Sync automatically* in its options on the handheld, or
*Auto* on the PC; it is still included when you sync by hand or use *Sync everything*. Turning off *Sync
this game*, on either device, stops it from being synced at all.

## Safety

- **Backups before every write.** The files a sync can change are archived before
  anything overwrites them, and the last 10 snapshots (configurable) are kept per game.
  Restore any of them from the game's options.
- **Pairing is explicit.** A short-lived, rate-limited 6-digit code establishes a
  per-device token. Nothing is readable without one.
- **Archives are treated as hostile.** Incoming data is unpacked to a staging
  directory and rejected if any member escapes it, is a symlink, or is a device
  node — the live save is never touched by an archive that fails validation.
- **LAN only.** Traffic is plain HTTP on your local network, not encrypted, and
  nothing is sent to any server. Don't use it on a network you don't trust.

## Ports

| Port      | Bound to  | Purpose                                       |
|-----------|-----------|-----------------------------------------------|
| 42137/tcp | all       | Sync API — token required                     |
| 42138/udp | all       | Peer discovery (multicast + broadcast)        |
| 42140/tcp | all       | Sync API of the receiver — token required     |
| 42139/tcp | localhost | The Windows interface — never network-facing  |

## Repository layout

```
main.py                  Decky plugin backend
src/                     Decky plugin frontend (TypeScript + React)
py_modules/savesync/     shared core, used unchanged by BOTH devices
data/gamedb.json         curated save locations
py_modules/savesync/wikidb.py   PCGamingWiki fallback and its on-device cache
windows/savesync_win/    Windows and Mac companion (tray + local web interface)
windows/SaveSync.spec    PyInstaller build
receiver/                the always-on receiver (Linux, macOS, Windows)
tests/                   test suite
docs/PROTOCOL.md         wire protocol
```

The `savesync` package is the whole point of the layout: the Decky backend
imports it from `py_modules`, and PyInstaller pulls it from the same directory
when building the `.exe`, so the two devices cannot drift apart on protocol.

## Development

```bash
pnpm install
pnpm run build              # build the frontend
pnpm run watch              # rebuild on change

python -m pip install aiohttp
python -m unittest discover -s tests -v
```

The test suite covers manifest and conflict logic, archive safety, pairing,
discovery packet handling, the shipped database's format, and an end-to-end
suite that pairs two live servers over loopback and moves real saves between
them.

To run the Windows companion from source (from the repository root, so
`py_modules` is importable):

```bash
python -m savesync_win --console
```

## Contributing a game

Add an entry to [`data/gamedb.json`](data/gamedb.json), keyed by the slugified
game name, with paths written using the placeholders listed at the top of that
file. Keep the keys alphabetical — `tests/test_gamedb.py` enforces the format.

## Support

This plugin is free and open source, and it will stay that way. If it saved your
run because you left the save on the other device, you can buy me a coffee — it is
genuinely appreciated and it keeps the updates coming ☕

Starring the repo, reporting a bug or adding a game to the save database helps just
as much — and costs nothing.

## License

BSD 3-Clause — see [LICENSE](LICENSE). Built on the [Decky plugin template](https://github.com/SteamDeckHomebrew/decky-plugin-template).
