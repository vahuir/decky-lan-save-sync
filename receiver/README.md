# Local Saves Sync — receiver

Keeps the newest save of every game for your other devices, so they never need to be on
at the same time. It runs on Linux, macOS and Windows and needs no games and no Steam.

It takes any game a paired device sends, and brings each device that connects up to date.
When a save arrives, it also goes to the other devices that are on. If two devices have
versions that contradict each other, the receiver keeps its own and you choose on the
handheld or the PC, as usual.

## Start it

**Windows** — run `savesync-receiver.exe` from a terminal, or double-click it.

**macOS** — unzip `savesync-receiver-mac-arm64.zip` and run `savesync-receiver` from a
terminal, or double-click it. See [On a Mac](../README.md#on-a-mac) for the permissions.

**Linux and macOS** — with Python 3.11 or later, from the unpacked `savesync-receiver.zip`
or from this repository:

```bash
python3 -m venv .venv
.venv/bin/pip install -r receiver/requirements.txt
.venv/bin/python receiver/savesync_receiver run
```

**Docker, on Linux** — also from the root of either one:

```bash
docker build -f receiver/Dockerfile -t savesync-receiver .
docker run -d --name savesync --restart unless-stopped --network host \
  -v /srv/saves:/data savesync-receiver
docker exec savesync python -m savesync_receiver pair
```

`--network host` is needed: devices find each other with broadcasts, which do not reach a
container's own network. Docker Desktop on Windows and macOS does not pass them on, so
use one of the other ways there.

## Commands

| Command | What it does |
|---------|--------------|
| `run` | Start it. The default. `--name` and `--port` are remembered. |
| `pair` | Show a code. Enter it on the other device, under the receiver's name. |
| `status` | The paired devices, and where the saves are. |
| `games` | What it is keeping. |
| `versions GAME` | The older versions of a game. |
| `restore GAME VERSION` | Bring one back, here and on every device as it connects. |
| `forget DEVICE` | Unpair a device. |

`GAME` is a name or, if several users have it, the key that `games` shows. All commands but
`run` need the receiver to be running.

## The folder

`SaveSyncReceiver` in your home folder, unless you say otherwise with `--data FOLDER`
**before the command**, or with the variable `SAVESYNC_RECEIVER_DATA`:

```
saves/<Steam account>/<game>/     the newest version, as plain files
backups/<Steam account>.<game>/   the last 30 versions it replaced
state.json                        paired devices and sync history
```

`state.json` holds the keys of the paired devices, so do not share it.

## Start with the computer

**Linux**, as `~/.config/systemd/user/savesync-receiver.service`. Then run
`systemctl --user enable --now savesync-receiver` and `loginctl enable-linger`:

```ini
[Service]
ExecStart=/path/to/.venv/bin/python /path/to/receiver/savesync_receiver run
Restart=on-failure

[Install]
WantedBy=default.target
```

**macOS**, as `~/Library/LaunchAgents/savesync-receiver.plist`. Then run
`launchctl load ~/Library/LaunchAgents/savesync-receiver.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>Label</key><string>savesync-receiver</string>
  <key>ProgramArguments</key><array>
    <string>/path/to/.venv/bin/python</string>
    <string>/path/to/receiver/savesync_receiver</string>
    <string>run</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
```

With the executable, `ProgramArguments` is just `/path/to/savesync-receiver` and `run`. macOS
may ask to allow it on the local network.

**Windows** — press Win+R, open `shell:startup`, and put a shortcut to
`savesync-receiver.exe` there.

## Network

It uses TCP 42140 for syncing and UDP 42138 to be found, and can share a computer with
`SaveSync.exe`. Allow both through the firewall on **private** networks. Traffic is not
encrypted: keep it on your own network, and do not open these ports to the Internet.

Any paired device can read the saves of every Steam user kept here. Accounts keep saves
from mixing; they are not a lock.
