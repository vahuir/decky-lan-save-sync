# LAN Save Sync for Windows

The PC half of [decky-lan-save-sync](../README.md). It finds your Steam Deck
(or any Linux handheld running the Decky plugin) on your local network and syncs
the save files of non-Steam games, and of Steam games without Steam Cloud, between
the two.

## Install

Download `LANSaveSync.exe` from the
[latest release](https://github.com/vahuir/decky-lan-save-sync/releases/latest)
and run it. There is no installer and nothing is written outside
`%LOCALAPPDATA%\LocalSavesSync`.

The app lives in your system tray. Double-click the tray icon to open the
interface at <http://127.0.0.1:42139/>.

To have it start on its own when you sign in, turn on *Start with Windows* in its settings.
It then starts in the tray, without opening the interface. Opening `LANSaveSync.exe` again
while it is running only opens the interface of the one already running, so quit it before
switching to a new version.

## Usage

```
LANSaveSync.exe                 start in the tray and open the interface
LANSaveSync.exe --no-browser    start without opening a browser window
LANSaveSync.exe --console       run headless with logs in the terminal
LANSaveSync.exe --verbose       verbose logging
```

## Networking

| Port        | Bound to    | Purpose                                        |
|-------------|-------------|------------------------------------------------|
| 42137/tcp   | all         | Sync API — requires a paired device's token     |
| 42138/udp   | all         | Peer discovery (multicast + broadcast)          |
| 42139/tcp   | 127.0.0.1   | Local interface — never exposed to the network  |

Windows Firewall will prompt on first run; allow it on **private** networks.
Both devices must be on the same subnet.

## Where things live

```
%LOCALAPPDATA%\LocalSavesSync\
├── state.json          device identity, paired devices, per-game sync records
├── wikicache.json      save locations looked up on PCGamingWiki
├── savesync.log        rolling log
└── runtime\
    └── backups\        pre-sync snapshots, one folder per game
```

## Running from source

```powershell
py -3.11 -m venv .venv
.venv\Scripts\pip install -r windows\requirements.txt
cd windows
..\.venv\Scripts\python -m savesync_win --console
```

Run it from the `windows` folder, where the package is.

## Building the executable

```powershell
.venv\Scripts\pip install -r windows\requirements-build.txt
.venv\Scripts\pyinstaller windows\SaveSync.spec --noconfirm
```

The result is `dist\LANSaveSync.exe`. CI builds this on every tagged release and
attaches it alongside the Decky plugin zip.
