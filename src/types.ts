/** Shapes returned by the Python backend. Keep in sync with py_modules/savesync. */

export interface SaveCandidate {
  path: string;
  source: "manual" | "db" | "wiki" | "heuristic";
  confidence: number;
  label: string;
  exists: boolean;
  file_count: number;
  total_size: number;
  newest_mtime: number;
}

export interface Game {
  game_key: string;
  app_name: string;
  app_id: number;
  /** The game this one was matched with by hand, or "". */
  link: string;
  user_id: string;
  user_name: string;
  /** The save here belongs to another Steam user, so it is left alone. */
  other_user: boolean;
  /** "steam" is an installed Steam game that has no Steam Cloud support. */
  origin: "shortcut" | "steam";
  save_path: string;
  save_source: string;
  confidence: number;
  prefix: string;
  /** How the prefix was located: "default", "launch_options" or "none". */
  prefix_source: string;
  /** Why nothing resolved, phrased for the user. */
  unresolved_reason: string;
  install_dir: string;
  enabled: boolean;
  /** Sync when the game starts and stops; off still allows syncing by hand. */
  auto_sync: boolean;
  exists: boolean;
  file_count: number;
  total_size: number;
  newest_mtime: number;
  last_play_time: number;
  is_resolved: boolean;
  candidates: SaveCandidate[];
}

/** A game on other devices that this one could be. */
export interface LinkOption {
  game: string;
  app_name: string;
  devices: string[];
}

/** One file or folder inside a save folder. */
export interface SaveItem {
  name: string;
  /** Relative to the save folder, with forward slashes. */
  path: string;
  is_folder: boolean;
  file_count: number;
  size: number;
  /** The rule that leaves this item out of syncs, or "". */
  rule: string;
}

export interface SaveListing {
  /** Relative to the save folder; "" is the save folder itself. */
  folder: string;
  items: SaveItem[];
  rules: string[];
}

export interface Peer {
  device_id: string;
  name: string;
  platform: string;
  /** "handheld", "computer" or "storage". */
  kind?: string;
  address: string;
  port: number;
  paired_at: number;
  last_seen: number;
}

export interface DiscoveredPeer {
  device_id: string;
  device_name: string;
  platform: string;
  /** "handheld", "computer" or "storage". */
  kind?: string;
  address: string;
  port: number;
  version: string;
  protocol: number;
  last_seen: number;
  is_stale: boolean;
  seconds_since_seen: number;
  is_paired: boolean;
}

export interface PairingSession {
  code: string;
  expires_at: number;
  seconds_remaining: number;
  attempts_remaining: number;
  expired: boolean;
}

/** Pairing with another device: both show the number, and both have to accept it. */
export interface Match {
  id: number;
  number: string;
  device_name: string;
  platform: string;
  kind: string;
  /** Whether it was started here. */
  outgoing: boolean;
  accepted_here: boolean;
  state: "waiting" | "accepted" | "declined" | "expired";
  seconds_remaining: number;
}

export interface Settings {
  port: number;
  auto_sync_on_game_close: boolean;
  auto_sync_on_game_launch: boolean;
  auto_sync_on_connect: boolean;
  discovery_enabled: boolean;
  wiki_lookup_enabled: boolean;
  steam_games_enabled: boolean;
  backup_keep: number;
  delete_extraneous: boolean;
  notify_on_sync: boolean;
}

export interface Status {
  ok: boolean;
  version: string;
  device_id: string;
  device_name: string;
  platform: string;
  port: number;
  settings: Settings;
  peers: Peer[];
  discovered: DiscoveredPeer[];
  pairing: PairingSession | null;
  match: Match | null;
  database_size: number;
  /** Games looked up on PCGamingWiki and cached on this device. */
  wiki_cache_size: number;
}

/** A game as Steam names it; steam_app_id is 0 for a non-Steam shortcut. */
export interface SteamGame {
  name: string;
  steam_app_id: number;
}

/** Whether a game that is about to start has its newest save. */
export interface LaunchState {
  state: "ready" | "conflict" | "open" | "behind" | "error";
  reason: string;
  devices?: string;
  /** When the save this device lacks was written, in seconds. */
  newest?: number;
}

/** Mirrors savesync.manifest state constants. */
export type SyncState =
  | "in_sync"
  | "upload"
  | "download"
  | "conflict"
  | "local_only"
  | "remote_only"
  | "empty"
  | "remote_missing"
  | "unavailable"
  | "offline"
  | "open"
  | "error";

export interface SyncStatus {
  game_key: string;
  app_name?: string;
  state: SyncState;
  reason: string;
  needs_user_choice: boolean;
  newer_side?: "local" | "remote" | "equal";
  local_digest?: string;
  remote_digest?: string;
  local_newest?: number;
  remote_newest?: number;
  local_files?: number;
  remote_files?: number;
  local_size?: number;
  remote_size?: number;
  save_path?: string;
  save_source?: string;
  prefix?: string;
  prefix_source?: string;
  local_platform?: string;
  /** Where the other device keeps this save, so both folders can be shown. */
  remote_save_path?: string;
  remote_save_source?: string;
  remote_prefix?: string;
  remote_prefix_source?: string;
  remote_platform?: string;
  remote_disabled?: boolean;
  peer_id?: string;
  peer_name?: string;
  diff?: { added: string[]; removed: string[]; modified: string[]; total: number };
}

export interface SyncResult extends SyncStatus {
  action: "upload" | "download" | "none";
  ok: boolean;
  resolution?: string;
  elapsed?: number;
  result?: { written: number; deleted: number; backup: string; digest: string };
}

export interface SyncSummary {
  synced: SyncResult[];
  conflicts: SyncResult[];
  failures: { game_key: string; app_name: string; error: string; peer_name: string }[];
  skipped: { game_key: string; app_name: string; reason: string }[];
  /** Left alone because the game is open on some device. */
  open: { game_key: string; app_name: string; reason: string }[];
  /** Names of the paired devices that did not answer. */
  offline: string[];
}

export interface Backup {
  path: string;
  name: string;
  size: number;
  created: number;
}

export type Result<T> = ({ ok: true } & T) | { ok: false; error: string; error_type?: string };
