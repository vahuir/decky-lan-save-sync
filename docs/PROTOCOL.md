# Wire protocol

Version 3. Both devices run an identical server and client, so either side can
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
  "version": "0.7.0",
  "protocol": 3
}
```

`type` is `announce`, `query` (asks everyone to announce immediately; receivers
also reply directly to the sender) or `goodbye` (sent on shutdown). Peers are
forgotten after 20 seconds without a sighting.

`kind` is `handheld`, `computer` or `storage`, and only decides the icon. Paired devices take over the
name, platform and kind of each other's announcements.

Announcements contain no secrets, and prove nothing: anyone can send one in another
device's name. All it achieves is a connection attempt that ends as soon as the certificate
turns out not to be the paired one.

## Encryption

Everything on TCP 42137 (42140 on the storage) is TLS 1.3, and there is no unencrypted way in.

Each device makes itself an ECDSA P-256 key and a self-signed certificate the first time it
starts, in `device.pem` beside `state.json` (`tls.py`). No authority vouches for it, and its
dates and name mean nothing. What identifies a device is the SHA-256 of its certificate, its
**fingerprint**, which pairing exchanges. A client compares it once the connection is made and
before sending its request. If it is not the paired one, it sends nothing.

## Pairing

Both ways end with the two devices holding the other's fingerprint and the same 32-byte token,
derived on each side and never sent. Each device is identified by `<fingerprint>:<device_id>`. With
someone in between, each device sees another certificate than the one the other has, so the
identities differ, and with them everything that follows.

### Accepting the same number

Between devices with a screen (`matching.py`).

1. B, the one that starts, connects to A, notes its certificate and reads its `device_id` from
   `/info`. It picks 32 random bytes, Nb, and posts `{"device_id", "fingerprint", "device_name",
   "platform", "kind", "port", "commitment"}` to `/match`. The commitment is a hash of B's
   identity and Nb.
2. A answers `{"exchange", "nonce"}`, with 32 random bytes of its own, Na.
3. B posts `{"exchange", "nonce"}` with Nb to `/match/reveal`. A checks it against the commitment.
4. Both show a 6-digit number, a hash of both identities, Nb and Na, and ask whether the other one
   shows the same.
5. B posts `{"exchange", "accept"}` to `/match/answer` every second, and as soon as its user
   answers. `accept` is `true`, `false`, or `null` for no answer yet, and A answers with its own.
   Each one stores the other once both are `true`.

The commitment is what makes six digits enough: nobody can try values until the numbers agree, so
someone in between has one chance in a million. Both users have to accept, because whoever is in
between could claim that the other one did.

A device takes one request at a time. It waits 10 seconds for step 3 and 120 for the answers, and
refuses for 30 seconds an address it declined. The hashes are SHA-256 over
`LAN Save Sync matching 3`, what they are for, and the values, each preceded by its length in 4
bytes. The token is the HMAC-SHA-256 of both identities, with Nb and Na as the key.

### With a code, for a storage

A storage has no screen to show a number on, so whoever runs it adds each device there. It refuses
`/match`, and never opens a window for `/pair` itself.

The code is short enough to try every one, so it is never sent, nor anything it could be tested
against. Both prove that they know it with SPAKE2 (RFC 9382, P-256, SHA-256, HKDF and HMAC;
`pake.py`).

1. Device A opens a pairing window and displays a 6-digit code, valid for 180 seconds and 5
   attempts. Meanwhile its `/info` has `"pairing_open": true`.
2. The code is typed on the storage, B, which connects to A, notes its certificate and reads its
   `device_id` from `/info`.
3. B posts `{"device_id", "fingerprint", "share"}` to `/pair`, with its own fingerprint and its
   share in hexadecimal. A answers `{"exchange", "share"}`. This uses up one attempt.
4. B posts `{"exchange", "proof", "device_name", "platform", "kind", "port"}` to
   `/pair/confirm`. A checks the proof and answers with its own, `{"proof"}`, which B checks.

B is the party that starts (A in the RFC). Someone in between has one guess in a million per
attempt. The secret scalar is the SHA-512 of the context and the code, modulo the group order, and
the context is `LAN Save Sync pairing 3`. A rejected attempt is delayed by a second before
answering.

## HTTPS API — TCP 42137

All endpoints except `/info` and those of `/match` and `/pair` require `Authorization: Bearer <token>`.
Tokens are per-peer, so unpairing one device does not affect the others.

| Method | Path | Purpose |
|--------|------|---------|
| `GET`  | `/api/v1/info` | Handshake: identity, version, protocol. Unauthenticated. |
| `POST` | `/api/v1/match` | Ask to pair by accepting the same number. Unauthenticated. |
| `POST` | `/api/v1/match/reveal` | Reveal the value committed to. Unauthenticated. |
| `POST` | `/api/v1/match/answer` | Exchange what the users answered. Unauthenticated. |
| `POST` | `/api/v1/pair` | Start pairing with a code. Unauthenticated. |
| `POST` | `/api/v1/pair/confirm` | Prove knowledge of the code. Unauthenticated. |
| `POST` | `/api/v1/unpair` | Forget the calling device. |
| `GET`  | `/api/v1/games` | Games this device can sync, with resolved save folders. |
| `POST` | `/api/v1/rules` | Settle which files each game leaves out. |
| `GET`  | `/api/v1/games/{key}/manifest` | Hash manifest of one save folder. |
| `GET`  | `/api/v1/games/{key}/archive` | Stream the save folder as `.tar.gz`. |
| `POST` | `/api/v1/games/{key}/archive` | Upload a `.tar.gz` and apply it here. |

`{key}` is `<account>.<game>` (`identity.py`), and equal keys are how two devices match a
save up. `<account>` is the 32-bit number of the Steam account. `<game>` is `steam-<app id>`,
or `shortcut-<slugified name>` for a non-Steam shortcut. A user can link a game with one from
another source, and the device then uses that one's `<game>`.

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
the sync goes one way. If neither or both are, it is a conflict.

## Before anything moves

A sync first asks every reachable device two things, and only then decides.

1. `GET /api/v1/running` returns `{"running": ["<game key>", …]}`, the games open there.
   A game open on any device is not synced with any of them. The manifest repeats it as `running`, and the archive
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

The rules for which files of a game to skip (`rules.py`) are the same on every device.
Before comparing any save, the initiating device sends its own to `POST /api/v1/rules`:

```json
{"rules": {"<key>": [["Settings.json", 1, true], ["*.ini", 2, false]]}}
```

Each entry is a rule, how many times it was added or removed, and whether it applies. The
answer has the merged list of each game the peer has. For each rule the highest number wins,
and on a tie it applies. A storage deletes the files that a rule matches, after a backup.

Changing the rules changes the digest of every version, so each device works out again those
in its history. A file that stops being left out where it exists clears that history instead,
since no past version included it.

If the rules could not be settled, those of both devices are used together:

- The manifest response carries the serving device's rules in `excludes`, and its
  `files` already omit what they match.
- The initiating device filters both manifests by the combined rules before
  comparing them.
- Both archive endpoints accept the combined rules in `X-SaveSync-Rules`, a JSON list
  of ASCII-escaped strings. The receiver neither overwrites nor deletes a file that
  matches them, and records its digest without those files.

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
