# LAN Save Sync

Play on your Steam Deck, carry on from your PC, and find your game where you left it. LAN Save
Sync copies saves between your devices over your home network (LAN), for the games Steam Cloud
does not cover:

- **Non-Steam games** you added to Steam: Epic, GOG, itch.io, emulators…
- **Steam games without Steam Cloud**, because their developer never enabled it.

It works on the Steam Deck and other Linux handhelds, on Windows and on Mac. There is no account,
and your saves never leave your network.

> This project was called **Local Saves Sync** up to version 0.6.0.
> See [Coming from Local Saves Sync](#coming-from-local-saves-sync).

## How it works

Every device you play on runs LAN Save Sync, and you pair them once. From then on:

1. **You close a game**, and its save goes to the other devices that are on.
2. **A device that was off is turned on**, and it gets what it missed, from any device that is on
   and has it.
3. **If two devices played separately**, so neither save continues the other, nothing is
   overwritten. You choose which one to keep.

For a save to travel, the device that has it and the one that needs it must be on at the same
time. If yours rarely are, add the optional **storage**: a small program for a computer that is
always on. It plays nothing. It keeps the newest version of every save and hands it to each
device as it connects.

```
Without storage                       With storage

Steam Deck <------> PC                Steam Deck ---+
                                                    |
Both have to be on                    PC -----------+---> storage (always on)
at the same time.                                   |
                                      Mac ----------+

                                      Each one syncs when it is on.
```

**On the handheld, pressing Play gets the newest save first** and then starts the game. It warns you
before starting if the game is open on another device, if there is a conflict, or if it knows of
a newer save that it could not get. On Windows and Mac games start right away, so on a
computer you have just turned on, wait about a minute or press *Sync everything* first.

## What to install

One program on each device, and the storage only if you want it:

| Where | What it is | Download |
|-------|------------|----------|
| Steam Deck / Linux handheld | A plugin for [Decky Loader](https://decky.xyz) | `decky-lan-save-sync.zip` |
| Windows PC | An app in the system tray | `LANSaveSync.exe` |
| Mac with Apple silicon, macOS 11 or later | An app in the menu bar | `LANSaveSync-mac-arm64.tar.gz` |
| A computer that is always on (optional) | The [storage](#storage-that-is-always-on), for Windows, Mac, Linux or Docker | `LANSaveSync-storage…` |

Download them from the [latest release](https://github.com/vahuir/decky-lan-save-sync/releases/latest).
`SHA256SUMS.txt` has their checksums.

All your devices have to be on the same network, and all of them on version 0.6 or later: it does
not sync with earlier ones.

### Steam Deck / Linux handheld

In Decky Loader, turn on developer mode and choose *Developer → Install Plugin from ZIP*.

### Windows

Run `LANSaveSync.exe`. There is no installer. Allow it through the firewall on **private**
networks when asked. Double-click its tray icon to open the interface.

To have it always running, turn on *Start with Windows* in its settings.
[More about the Windows app](windows/README.md).

### Mac

Double-click `LANSaveSync-mac-arm64.tar.gz` to unpack it, move `LANSaveSync.app` to *Applications* and open it.

- The app is not signed by a registered developer, so macOS refuses to open it at first. Allow
  it in *System Settings → Privacy & Security*.
- When macOS asks, **allow access to the local network**. Without it no other device is found.
  You can change it in *System Settings → Privacy & Security → Local Network*.

To have it always running, turn on *Start when you sign in* in its settings.

## Pair your devices

1. On one device, choose **Show pairing code**. On the handheld it is *Show pairing code for
   this device*.
2. On the other, pick the first one from the list and enter the 6-digit code. It is valid for
   3 minutes.

With more than two devices:

- **Without storage**, pair each one with all the others.
- **With storage**, pairing each one with the storage is enough. It shows its code with
  `LANSaveSync-storage pair`.

The first time two devices meet, a game that already has a different save on each is a
[conflict](#conflicts): choose the one to keep.

## Syncing in detail

Saves sync on their own at these moments:

| When | Setting |
|------|---------|
| You press Play, before the game starts (handheld only) | *Sync before a game starts* |
| You close a game | *Sync when a game closes* |
| A paired device appears on the network | *Sync when a device connects* |

Each can be turned off, and for a single game with *Sync automatically* on the handheld or *Auto*
on the PC or Mac. You can always sync one game, or everything, by hand. Turning off *Sync this
game* on a device leaves that game out of every sync with it.

Every sync covers all the paired devices that are on. First each one reports which games it
has open and which version of each save it has. A game that is open anywhere waits until it is
closed. Then the newest version goes to all the others.

When you press Play on the handheld, a window appears if the sync takes more than a moment, and you
can play without waiting. A device that is off cannot say that it has a newer save: you are only
warned of one if this device had already seen it, or if the storage has it.

On Windows and Mac, a game counts as open while a program from its install folder is running.

### Conflicts

"Newest" does not mean the latest date. Each device remembers the version it last agreed on
with every other, and compares contents, not timestamps:

| This device | The other | Result |
|-------------|-----------|--------|
| unchanged | unchanged | already in sync |
| changed | unchanged | sent to the other |
| unchanged | changed | received from the other |
| **changed** | **changed** | **conflict: you choose** |

In a conflict nothing changes on any device until you pick a version. You see them side by
side, with their dates and number of files.

## Which games are found

- **Non-Steam games** you added to Steam as shortcuts. They are matched by name, so use the
  same name on every device.
- **Installed Steam games without Steam Cloud**, matched by their Steam id. A game that has
  Steam Cloud, or that Steam has no information about, is left alone: two systems writing the
  same save would be worse. Turn this off with *Include Steam games without Steam Cloud*.

The game has to be on each device you want its save on, except on the storage.

If one device has a game from Steam and another has it as a shortcut, match them by hand: *Same
game on another device* in the game's options on the handheld, or *Link…* on the PC or Mac. Doing it
on one of the two is enough.

### Where the saves are

On Linux, a Windows game runs under Proton, in a folder that imitates a Windows user profile.
That is why one entry in the save database works on both systems:

```
<winAppData>/Balatro

Windows   C:\Users\<you>\AppData\Roaming\Balatro
Linux     steamapps/compatdata/<appid>/pfx/drive_c/users/steamuser/AppData/Roaming/Balatro
```

The save folder of each game is looked for in this order:

1. The folder you chose by hand.
2. The [save database](data/gamedb.json) that comes with the project.
3. What [PCGamingWiki](https://www.pcgamingwiki.com) says. Only the names of games that could
   not be found are sent. The answer is kept on your device. On the handheld you can turn this
   off with *Look up unknown games online*.
4. A folder that looks like the name of the game, in the usual places.

The last one is a guess, so **check the folder shown for each game**. If it is wrong or missing,
use *Choose the save folder…* on the handheld or *Change folder…* on the PC or Mac. Folders shared by
many games, such as your home folder or all of `AppData`, are refused.

Two cases often need it:

- **Native Linux versions** save outside Proton, so their folder has to be chosen by hand.
- **On a Mac**, games are native and many save elsewhere than on Windows. A known folder is used
  only once it exists, so play the game once, or choose its folder. Do that too for games inside
  CrossOver and the like. Some games write different saves on each system: try one you can
  afford to lose first.

### Leaving files out

*Choose what to sync…* on the handheld, or *Choose files…* on the PC or Mac, leaves out single files,
folders, or names such as `*.ini`. It is handy to keep different graphics settings on each device.
Those files stay as they are everywhere: they are not compared, sent, overwritten or deleted.

The rules of both devices are added together, so setting them on one is enough. The next sync
after changing them may ask which save to keep. Caches, logs and temporary files are always
left out.

### Several Steam users on one device

They usually share the save folder of a game. The save in it counts as belonging to whoever
**played there last**, and is left alone while somebody else is signed in. If another user starts
playing over it, it is never taken for a newer version of their own save.

## Storage that is always on

With the storage, your devices no longer need to be on at the same time. Run it on a computer that
stays on, with Linux, macOS, Windows or Docker. It needs no games and no Steam. It keeps the
newest version of every save, plus the last 30, and hands the newest out as devices connect.

Pair each device with it like with any other: `LANSaveSync-storage pair` shows the code.
[How to install and use it](storage/README.md).

## Safety

- **Backups.** Before a sync writes over a save, the files it can change are archived. The last
  10 are kept per game, and more or fewer on the handheld with *Backups kept per game*. Restore
  them from the game's options on the handheld, or with the storage's `restore` command.
  The PC and Mac app keeps them too, but has no button to restore them yet: they are `.tar.gz` files in
  `runtime/backups`, inside its [data folder](#where-the-data-is).
- **Deletions are mirrored.** A file deleted on one device is deleted on the others. Turn it off
  with *Mirror deletions*.
- **Only paired devices can read or write saves.** The code expires and allows a few attempts.
- **What arrives is checked** before the save is touched. An archive that tries to write outside
  the save folder, or that contains links, is rejected.
- **Traffic is not encrypted.** It stays on your network. Do not use this on a network you do not
  trust, and do not open its ports to the Internet.

## Ports

| Port | Open to | Used for |
|------|---------|----------|
| 42137/tcp | the network | Syncing, with a paired device's key |
| 42138/udp | the network | Finding other devices |
| 42139/tcp | this computer only | The interface of the PC and Mac app |
| 42140/tcp | the network | Syncing with the storage |

## If something does not work

- **A device does not appear.** Check that both are on the same network, that it is not a guest
  Wi-Fi, and that the firewall (Windows) or the local network permission (Mac) allows it.
- **A game always waits because it is open.** Close it on every device. If the handheld still
  says it is open, open the plugin's panel: it asks Steam again.
- **A game is not listed.** It may have Steam Cloud, or not be added to Steam. Use *Rescan games*.
- **The save folder is not found.** Play the game once on that device, or choose the folder.

### Where the data is

| Device | Folder |
|--------|--------|
| Handheld | `~/homebrew/settings/LAN Save Sync` and `~/homebrew/data/LAN Save Sync` |
| Windows | `%LOCALAPPDATA%\LocalSavesSync` |
| Mac | `~/Library/Application Support/LocalSavesSync` |
| Storage | `~/LANSaveSync-storage`, unless you chose another |

`state.json` holds the keys of the paired devices, so do not share it.

## Coming from Local Saves Sync

Only the name changed, to make clear that saves travel between devices on your network. All of
them can keep talking to each other, whatever name they have.

**On the handheld**, Decky takes the new name for another plugin. Uninstall *Local Saves Sync*
and install *LAN Save Sync*, in any order. The new one waits until the old one is gone, and then
takes over its paired devices, history and backups.

**On Windows and Mac**, quit `SaveSync` from its icon, open the new program and delete the old one.
Paired devices and history are kept, and if it started on its own, the new one will too.

**The receiver** is now called *storage*. Stop it, replace `savesync-receiver` with
`LANSaveSync-storage`, and put the new name wherever you start it from. It keeps using its
`SaveSyncReceiver` folder if you have one.

## Development

```
main.py                  backend of the Decky plugin
src/                     its interface (TypeScript and React)
py_modules/savesync/     the shared core, used unchanged by every device
data/gamedb.json         the save database
windows/                 the app for Windows and Mac
storage/                 the storage
scripts/                 packaging
tests/                   tests
docs/PROTOCOL.md         how devices talk to each other
```

Tests need Python 3.11 or later:

```bash
python -m pip install aiohttp
python -m unittest discover -s tests -v
```

The plugin, which ends up in `out/`:

```bash
pnpm install
pnpm run build
scripts/package_plugin.sh
```

The app for Windows and Mac, from source:

```bash
python -m pip install -r windows/requirements.txt
cd windows
python -m savesync_win --console
```

The programs for Windows (run it on Windows; they end up in `dist/`):

```bash
python -m pip install -r windows/requirements-build.txt
pyinstaller windows/SaveSync.spec --noconfirm
pyinstaller storage/Storage.spec --noconfirm
```

The programs for Mac, for the kind of processor of the Mac that builds them (in `out/`):

```bash
python3 -m venv .venv
.venv/bin/pip install -r windows/requirements-build.txt
PYTHON=.venv/bin/python scripts/package_mac.sh
```

### Adding a game

Add it to [`data/gamedb.json`](data/gamedb.json), under its name in lowercase with dashes and in
alphabetical order. Write the paths with the placeholders listed at the top of the file, and pick
the narrowest folder that holds the saves. The tests check the format.

## License

BSD 3-Clause. See [LICENSE](LICENSE).

## Original work

LAN Save Sync is a fork of
[**decky-local-saves-sync**](https://github.com/danielcamilo1/decky-local-saves-sync), created by
[danielcamilo1](https://github.com/danielcamilo1), who wrote the original Decky plugin and its
Windows companion. This project exists thanks to that work.

It is built on the
[Decky plugin template](https://github.com/SteamDeckHomebrew/decky-plugin-template), and save
locations looked up online come from [PCGamingWiki](https://www.pcgamingwiki.com).
