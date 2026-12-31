# LAN Save Sync — storage

Keeps the newest save of every game for your other devices, so they never need to be on
at the same time. It runs on Linux, macOS and Windows and needs no games and no Steam.

It takes any game a paired device sends, and brings each device that connects up to date.
When a save arrives, it also goes to the other devices that are on. If two devices have
versions that contradict each other, the storage keeps its own and you choose on the
handheld or the PC, as usual.

## Start it

**Windows** — run `LANSaveSync-storage.exe` from a terminal, or double-click it.

**macOS** — unpack `LANSaveSync-storage-mac-arm64.tar.gz` and run `LANSaveSync-storage` from a
terminal, or double-click it. See [Mac](../README.md#mac) for the permissions.

**Linux and macOS** — with Python 3.11 or later, from the unpacked `LANSaveSync-storage.tar.gz`
or from this repository:

```bash
python3 -m venv .venv
.venv/bin/pip install -r storage/requirements.txt
.venv/bin/python storage/savesync_storage run
```

**Docker, on Linux** — also from the root of either one:

```bash
docker build -f storage/Dockerfile -t lansavesync-storage .
docker run -d --name savesync --restart unless-stopped --network host \
  -v /srv/saves:/data lansavesync-storage
```

To add a device, with the code that it shows:

```bash
docker exec savesync python -m savesync_storage pair 123456
```

`--network host` is needed: devices find each other with broadcasts, which do not reach a
container's own network. Docker Desktop on Windows and macOS does not pass them on, so
use one of the other ways there.

## Add your devices

Devices can only be added from here, so nobody else on the network can get in:

1. On the device, open LAN Save Sync and choose the storage in the list, or *Show a code for a
   storage*.
2. Here, with the storage running, run `LANSaveSync-storage pair` followed by that code.

## Commands

| Command | What it does |
|---------|--------------|
| `run` | Start it. The default. `--name` and `--port` are remembered. |
| `pair CODE` | Add the device that is showing this code. If the storage does not find it, add `--address` and its IP. |
| `status` | The paired devices, and where the saves are. |
| `games` | What it is keeping. |
| `versions GAME` | The older versions of a game. |
| `restore GAME VERSION` | Bring one back, here and on every device as it connects. |
| `forget DEVICE` | Unpair a device. |

`GAME` is a name or, if several users have it, the key that `games` shows. All commands but
`run` need the storage to be running.

## The folder

`LANSaveSync-storage` in your home folder, unless you say otherwise with `--data FOLDER`
**before the command**, or with the variable `SAVESYNC_STORAGE_DATA`:

```
saves/<Steam account>/<game>/     the newest version, as plain files
backups/<Steam account>.<game>/   the last 30 versions it replaced
state.json                        paired devices and sync history
device.pem                        what proves to them that this is your storage
```

Do not share the last two. Without `device.pem` you have to pair your devices again.

## Start with the computer

**Linux**, as `~/.config/systemd/user/LANSaveSync-storage.service`. Then run
`systemctl --user enable --now LANSaveSync-storage` and `loginctl enable-linger`:

```ini
[Service]
ExecStart=/path/to/.venv/bin/python /path/to/storage/savesync_storage run
Restart=on-failure

[Install]
WantedBy=default.target
```

**macOS**, as `~/Library/LaunchAgents/LANSaveSync-storage.plist`. Then run
`launchctl load ~/Library/LaunchAgents/LANSaveSync-storage.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>Label</key><string>LANSaveSync-storage</string>
  <key>ProgramArguments</key><array>
    <string>/path/to/.venv/bin/python</string>
    <string>/path/to/storage/savesync_storage</string>
    <string>run</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
```

With the executable, `ProgramArguments` is just `/path/to/LANSaveSync-storage` and `run`. macOS
may ask to allow it on the local network.

**Windows** — press Win+R, open `shell:startup`, and put a shortcut to
`LANSaveSync-storage.exe` there.

## Network

It uses TCP 42140 for syncing and UDP 42138 to be found, and can share a computer with
`LANSaveSync.exe`. Allow both through the firewall on **private** networks. Traffic is not
encrypted: keep it on your own network, and do not open these ports to the Internet.

Any paired device can read the saves of every Steam user kept here. Accounts keep saves
from mixing; they are not a lock.
