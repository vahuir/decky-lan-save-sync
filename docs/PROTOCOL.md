# Wire protocol

Version 2. Both devices run an identical server and client, so either side can
initiate. A mismatch in `protocol` causes the client to refuse rather than risk
misreading a save.

## Discovery — UDP 42138

Every device multicasts a JSON announcement to `239.255.42.99:42138` every 4
seconds, and to each interface's directed broadcast address as a fallback (some
Wi-Fi drivers and routers drop multicast).

```json
{
  "magic": "savesync/1",
  "type": "announce",
  "device_id": "…",
  "device_name": "Steam Deck",
  "platform": "linux",
  "kind": "handheld",
  "port": 42137,
  "version": "0.6.1",
  "protocol": 2
}
```

`type` is `announce`, `query` (asks everyone to announce immediately; receivers
also reply directly to the sender) or `goodbye` (sent on shutdown). Peers are
forgotten after 20 seconds without a sighting.

`kind` is `handheld`, `computer` or `storage`, and only decides the icon. `/info` and
`/pair` carry it too. Versions up to 0.6.0 do not send it. Paired devices take over the
name, platform and kind of each other's announcements.

Announcements contain no secrets — being discovered grants nothing. Everything
that touches saves requires a token from pairing.

## Pairing

1. Device A opens a pairing window and displays a 6-digit code, valid for 180
   seconds and burned after 5 failed attempts.
2. Device B posts the code to A.
3. A generates a 32-byte token, stores it against B's device id, and returns it
   along with its own identity. Both sides now hold the same token.

Codes are compared with `secrets.compare_digest`, and a rejected attempt is
delayed by a second before answering.

## HTTP API — TCP 42137

All endpoints except `/info` and `/pair` require `Authorization: Bearer <token>`.
Tokens are per-peer, so unpairing one device does not affect the others.

| Method | Path | Purpose |
|--------|------|---------|
| `GET`  | `/api/v1/info` | Handshake: identity, version, protocol. Unauthenticated. |
| `POST` | `/api/v1/pair` | Submit a pairing code, receive a token. Unauthenticated. |
| `POST` | `/api/v1/unpair` | Forget the calling device. |
| `GET`  | `/api/v1/games` | Games this device can sync, with resolved save folders. |
| `GET`  | `/api/v1/games/{key}/manifest` | Hash manifest of one save folder. |
| `GET`  | `/api/v1/games/{key}/archive` | Stream the save folder as `.tar.gz`. |
| `POST` | `/api/v1/games/{key}/archive` | Upload a `.tar.gz` and apply it here. |

`{key}` is `<account>.<game>` (`identity.py`), and equal keys are how two devices match a
save up. `<account>` is the 32-bit number of the Steam account. `<game>` is `steam-<app id>`,
or `shortcut-<slugified name>` for a non-Steam shortcut. A user can link a game with one from
another source, and the device then uses that one's `<game>`. Version 1 used the slugified
name alone.

An upload can carry `X-SaveSync-Names`, JSON with the readable names of the `game` and the
`user`, for a peer that has no Steam to ask.

## The storage

The storage speaks this same protocol, on TCP 42140. It answers the manifest of any valid key
it does not know with an empty one rather than `404`, so that devices upload the game. It
refuses any other key: keys become folder names there. About ten seconds after a save
arrives, it starts a sync of that game with every device that is on.

A game whose user turned sync off on the serving device answers `404` with
`"disabled": true` on the manifest and archive endpoints, so neither side can sync it.

## Manifests

```json
{
  "files": { "profiles/slot1.sav": { "size": 4096, "mtime": 1757280000.0, "sha256": "…" } },
  "digest": "…",
  "file_count": 1,
  "total_size": 4096,
  "newest_mtime": 1757280000.0
}
```

`digest` hashes the sorted `(relative path, sha256)` pairs. It deliberately
excludes mtimes: transferring a save changes timestamps on the receiving side,
and that must not read as a modification on the next comparison.

## More than two devices

The manifest response also carries `held`, digests of the versions the serving device
has had, oldest first, and `agreed`, the one it last agreed on with the requester (or
null). `forgotten` is true when the save was replaced by one that does not continue what
the two last agreed on, such as another Steam user's; both sides then compare as if they had
never synced. Two devices can reach the same version through a third without comparing it,
which would later look like both had changed. If one side's current digest is among the
versions the other has had since their last agreement, that side is merely behind and
the sync goes one way. If neither or both are, it is a conflict. Versions before 0.5.0
send neither field, which counts as no history.

## Before anything moves

A sync first asks every reachable device two things, and only then decides.

1. `GET /api/v1/running` returns `{"running": ["<game key>", …]}`, the games open there.
   A game open on any device is not synced with any of them. Versions before 0.5.1 answer
   404, which counts as none. The manifest repeats it as `running`, and the archive
   endpoints answer `409` for an open game, in case it was opened after asking.
2. The manifests, from all devices at once. One version wins if it is the same as, or
   continues, every other. If none does, the game is a conflict and no device is touched.

The winner is then downloaded, if it is not already here, and uploaded to the devices that
are behind. Each step is dropped if that device's version is no longer the one the decision
was based on. The archive endpoints also answer `409` while the save is in another transfer.

The manifest's `auto_sync` is false for games the serving device only syncs by hand.
Syncs nobody asked for skip those. When two paired devices discover each other, the one
with the lower `device_id` starts; the other checks again 45 seconds later.

## Leaving files out

Each device can hold rules for which files of a game to skip (`rules.py`). A sync
uses the rules of both devices together:

- The manifest response carries the serving device's rules in `excludes`, and its
  `files` already omit what they match. The field is present even when empty; its
  absence means a version that predates rules.
- The initiating device filters both manifests by the combined rules before
  comparing them.
- Both archive endpoints accept the combined rules in `X-SaveSync-Rules`, a JSON list
  of ASCII-escaped strings. The receiver neither overwrites nor deletes a file that
  matches them, and records its digest without those files.

A device with rules must not upload to a peer without `excludes`: that peer would
take the skipped files for deleted ones and delete its own.

## Sync decision

Given the local manifest, the remote manifest and the digest recorded at the
last successful sync (the common ancestor):

| Condition | State |
|-----------|-------|
| both empty | `empty` |
| digests equal | `in_sync` |
| local empty | `remote_only` |
| remote empty | `local_only` |
| no ancestor, both populated | `conflict` |
| only local differs from ancestor | `upload` |
| only remote differs from ancestor | `download` |
| both differ from ancestor | `conflict` |

A `conflict` writes nothing. The user resolves it by choosing a side, which
re-runs the sync as a forced `upload` or `download`.

## Applying an archive

Received archives are treated as untrusted:

1. Unpacked to a staging directory beside the target, never over it.
2. Every member validated before a byte is written — no absolute paths, no `..`,
   no symlinks or hard links, no device nodes, nothing resolving outside the
   destination. Where the interpreter supports it, tarfile's own `data` filter
   is applied as well.
3. The current save folder is archived to `backups/<game>/<timestamp>.tar.gz`.
4. Files are moved into place; files absent from the archive are removed if
   *Mirror deletions* is on. Files matching the sync rules, and the caches and logs
   that never sync, are left alone.
5. The resulting manifest digest is recorded as the new common ancestor.

A rejected archive leaves the live save exactly as it was.
