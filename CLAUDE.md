# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

LAN Save Sync: a Decky Loader plugin (SteamOS/Linux handheld), a tray companion for Windows and
macOS, and an always-on storage program, that sync
saves over the LAN for the games Steam Cloud does not cover: **non-Steam shortcuts** and
**installed Steam games without Steam Cloud**.

## Commands

```bash
# Frontend (Decky panel)
pnpm install
pnpm run build          # rollup -> dist/index.js
pnpm run watch
pnpm run typecheck      # tsc --noEmit

# Python (both devices share the same core)
python -m pip install aiohttp
python -m unittest discover -s tests -v
python -m unittest tests.test_manifest -v                        # one module
python -m unittest tests.test_manifest.DecisionTests.test_fast_forward_upload  # one test

# Package the Decky zip (needs dist/index.js built first) -> out/decky-lan-save-sync.zip
scripts/package_plugin.sh

# Windows and Mac companion from source
(cd windows && python -m savesync_win --console)

# Storage (Linux, macOS, Windows), and its source for Python or Docker
python storage/savesync_storage run
python scripts/package_storage.py
pyinstaller storage/Storage.spec --noconfirm

# Build LANSaveSync.app and the storage (Mac only) -> out/*-mac-<arch>.tar.gz
PYTHON=.venv/bin/python scripts/package_mac.sh

# Build LANSaveSync.exe (Windows only)
pip install -r windows/requirements-build.txt
pyinstaller windows/SaveSync.spec --noconfirm --clean
```

CI additionally runs `python -m compileall -q main.py py_modules windows storage` and tests against
Python 3.11 (SteamOS) and 3.12 (the Windows build). Keep the code working on both.

## Architecture

### The shared core is load-bearing

`py_modules/savesync/` is imported **verbatim** by both sides: `main.py` (Decky backend) adds
`py_modules` to `sys.path`, and `windows/SaveSync.spec` pulls the same directory into the
executable. This is deliberate — the two devices cannot drift apart on protocol. Never add a
Decky-specific or Windows-specific import to `savesync/` at import time; platform differences
belong behind `savesync/paths.py`.

Both devices run the *same* `SyncServer` and `SyncClient`, so either side can initiate a sync.

### The placeholder trick

Proton's `drive_c/users/steamuser` mirrors a Windows user profile. So one `data/gamedb.json`
entry written with Windows placeholders (`<winAppData>/Balatro`) resolves on **both** platforms:
against the real profile on Windows, against the prefix on Linux. `paths.windows_profile_roots()`
and `paths.prefix_profile_roots()` are the two halves of that table; `expand_template()` applies it.
Understanding this makes the rest of the codebase read easily.

### macOS

The companion in `windows/savesync_win/` also runs on a Mac (`SaveSync.spec` builds both).
Games are native there, so `paths.mac_profile_roots()` maps the placeholders to
`~/Library/Application Support`, but only as a hint: the provider drops locations that do not
exist. Ask `paths.uses_prefixes()`, not `not is_windows()`, before assuming Proton. The menu bar
icon must own the main thread, so asyncio runs on another (`__main__._run_mac`). Until the user
allows local network access, resolving our own host name blocks: never do it on a Mac.

### Resolution chain (how a game becomes a syncable folder)

`shortcuts.py` (parse `shortcuts.vdf`, locate the Proton prefix, honouring `STEAM_COMPAT_DATA_PATH`
in launch options) and `steamapps.py` (installed Steam games without cloud) → `gamedb.py` (curated DB first, then a heuristic scan of the standard save roots)
→ `provider.py` (`GameEntry` list, 30s cache). Everything downstream — server, client, engine —
works with `GameEntry` and never branches on platform again.

Games are matched across devices by `game_key` = `<account>.steam-<app id>` or
`<account>.shortcut-<slug>` (`identity.py`; `name_key` is the bare slug, for the databases only).
`game_id` is the part after the dot before a manual link is applied. The same shortcut name
on both devices must produce the same key; that is the whole matching mechanism.

### Steam games without Steam Cloud

`steamapps.py` yields `SteamApp`, a `Shortcut` subclass, so prefix resolution is shared.
`appinfo.py` reads Steam's undocumented `appcache` metadata: the old single `appinfo.vdf` and
the sharded `appinfo/appinfo_XX.vdf` of late-2026 clients (layout reverse-engineered, see its
docstring). An app that cannot be read is **unknown, never cloudless**: syncing a game Steam
Cloud also handles means two writers on one save. For the same reason a `ufs` quota counts as
cloud even when the store does not advertise it. Game start/stop events identify Steam games by
app id, not by name.

### Whose save it is

Steam users of one device share save folders, so `provider._owner` attributes each folder to
the last user who played, and an entry whose owner is not signed in gets no `save_path`. When
the owner changes, `Store.set_player` marks the history as forgotten **on both sides** (the
manifest's `forgotten`): peers still remember the old agreement, and going by it would send
one user's save over another's.

### The storage

`storage/savesync_storage/` runs the same server, client and engine with its own provider,
whose games are the folders it holds. `StorageProvider.get` accepts any key `split_key`
accepts and nothing else, because keys come from the network and become paths.

### When the curated database misses

`wikidb.py` is the fallback: it reads PCGamingWiki's `{{Game data/saves|...}}`
templates and rewrites them into our own placeholders, so a looked-up game resolves
identically to a curated one. Three invariants hold it together, and each has a test:

- **The network is never in the resolution path.** `resolve_save_locations` reads only
  the cache (`WikiCache.as_db()`); fetching happens in `lookup_missing_online` /
  `lookup_online`, which callers run off the critical path via `asyncio.to_thread`.
- **A path that expands to a profile root is refused**, and per-user (`{{P|uid}}`) or
  wildcard segments truncate to the parent. Syncing all of `AppData` would be a disaster,
  and an account-id folder differs between builds.
- **Nothing fetched is redistributed.** The cache is per-device (`wikicache.json` beside
  `state.json`); `data/gamedb.json` stays hand-written. PCGamingWiki's text is CC BY-NC-SA,
  which is why the manifest was never vendored in the first place.

Misses are cached too (shorter TTL) so an obscure shortcut does not cost a request every
sweep. `template_to_path` is the function to read first.

### Sync decision

`manifest.py` builds a content hash manifest whose `digest` **deliberately excludes mtimes** (a
transfer rewrites timestamps on the receiving side and must not read as a change). `manifest.decide()`
compares local vs remote vs the ancestor digest recorded by `state.py` at the last successful sync,
yielding `in_sync` / `upload` / `download` / `conflict` / `local_only` / `remote_only` / `empty`.
A conflict writes nothing until the user picks a side, which re-runs as a forced upload/download.

`syncengine.py` owns orchestration and holds a per-game `asyncio.Lock` — the auto-on-close path and
a manual tap would otherwise interleave writes. Note the `refresh` flag: `list_games(refresh=True)`
re-parses shortcuts and re-runs the heuristic for every game, so batch callers sweep once and pass
`refresh=False` per game.

### Several devices

A sync has two phases, and must keep them apart. First it asks every reachable peer which
games are open (`_ask_open_games`) and which version it has (`_compare_all`), writing
nothing. `_decide` then picks the one version that continues all the others, or none, which
is a conflict that holds every device. Only then does `_sync_with` move data, and each step
carries the peer version it was decided on (`expect`).

`autosync.py` starts syncs when a peer appears. `Store.running_games` is what is open here:
Steam events on the Deck, processes on Windows (`savesync_win/running.py`).

On the handheld, `registerLaunchHold` (`src/steam.ts`) cancels a launch, runs `prepare_launch` and
starts the game again. Steam wants the cancellation at once, so the interface keeps the list of
games to hold (`get_launch_games`). Any failure has to start the game. `Store.ahead` remembers
the peers seen with a version this device lacks, to warn of it once they are off.

Ancestors are kept per peer, so versions that travelled
through a third device would look like conflicts; `SyncEngine._settle` clears those up
with the version history in `state.py` (`held`). It may only ever turn a conflict into a
one-way sync when one side provably had the other's version.

### Leaving files out of a sync

`rules.py` holds the per-game rules, one list for all devices (`rules` in `state.json`).
`SyncEngine.settle_rules` merges them before any comparison; change them only through
`exclusions.py`, which also renames the versions in the history (`versions.py`): a rule changes
every digest, and without that each change would end in a conflict. Leaving a file out never
deletes it from a device, only from the storage (`StorageProvider.drop_left_out`). A skipped file must stay out of the digest *and* be protected in `apply_archive`: with
deletions mirrored, a file merely missing from the archive gets deleted on the receiver. Matching
must not depend on the platform.

### Archive safety

`archive.py` treats incoming tarballs as hostile: unpack to a staging directory beside the target,
validate every member (no absolute paths, no `..`, no links, no device nodes), back up the live
save to `runtime/backups/<game>/<timestamp>.tar.gz`, then move into place. A rejected archive must
leave the live save untouched. Do not weaken this path.

### Encryption and pairing

Everything between devices is TLS 1.3 with self-signed certificates (`tls.py`), checked by
fingerprint. Discovery can be spoofed, so an address proves nothing: every request must go
through `SyncClient._request`, which refuses a peer without the paired fingerprint before sending
anything. Devices with a screen pair by
accepting the same number on both (`matching.py`); the commitment and the need for both answers are
what make it safe. A storage has no screen: the device shows a code and the storage is told it, never
the other way round. That code is only ever used in SPAKE2 (`pake.py`), with both fingerprints in it.
`p256.py` exists because Decky's Python has `ssl` but no way to create a key. Do not add
dependencies for it, and do not use it for anything but certificates and pairing.
`tests/test_tls.py` and `tests/test_matching.py` play the attacker.

### Wire protocol

Documented in [docs/PROTOCOL.md](docs/PROTOCOL.md) — keep it in sync with `protocol.py`, `server.py`
and `client.py`. UDP 42138 discovery, TCP 42137 authenticated sync API, TCP 42139 the Windows-only
local UI bound to 127.0.0.1 (never network-facing). Bump `PROTOCOL_VERSION` in
`py_modules/savesync/version.py` only for backwards-incompatible wire changes; peers refuse to sync
across a mismatch.

### Frontend

`src/index.tsx` renders the Decky panel; `src/api.ts` is the typed mirror of `main.py`'s `Plugin`
methods (add a backend method → add its `callable` here and its types in `src/types.ts`).
`src/steam.ts` touches undocumented Steam globals (`appStore`, `SteamClient`) to detect games
starting/stopping — every lookup there is guarded so a Valve change degrades auto-sync instead of
breaking the plugin. The backend pushes `savesync_peers_changed`, `savesync_sync_event`,
`savesync_conflict` and `savesync_match` events; the names are duplicated in `main.py` and `src/index.tsx`.

## Conventions

- `savesync` is the internal name.
- `data/gamedb.json`: keys are slugified game names, kept **alphabetical**, paths use forward
  slashes and start with a known placeholder. `tests/test_gamedb.py` enforces all of this.
- Tests are stdlib `unittest` (no pytest dependency) and each inserts `py_modules` on `sys.path`.
  `tests/test_integration.py` stands up two full devices over loopback and moves real saves.
- `scripts/package_plugin.sh` assembles the zip file-by-file rather than copying the repo; a new
  runtime file (data, module) must be added there or it will not ship.
- A release has exactly one `.zip`, the plugin. Decky Plugins Extended skips releases with more;
  everything else ships as `.exe` or `.tar.gz`.
- Version lives in `py_modules/savesync/version.py` and `package.json`; a `v*` tag triggers the
  release workflow, which publishes both the plugin zip and `LANSaveSync.exe`.
