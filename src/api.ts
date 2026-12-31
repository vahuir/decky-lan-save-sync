/** Typed wrappers around the Python backend methods. */

import { callable } from "@decky/api";
import type {
  Backup,
  Game,
  LaunchState,
  LinkOption,
  Match,
  Result,
  SaveListing,
  Settings,
  Status,
  SteamGame,
  SyncResult,
  SyncStatus,
  SyncSummary,
} from "./types";

export const getStatus = callable<[], Result<Status>>("get_status");
export const getGames = callable<[refresh: boolean], Result<{ games: Game[] }>>("get_games");

export const setDeviceName =
  callable<[name: string], Result<{ device_name: string }>>("set_device_name");
export const updateSettings =
  callable<[values: Partial<Settings>], Result<{ settings: Settings }>>("update_settings");

export const setManualPath =
  callable<[game_key: string, path: string], Result<{ path: string }>>("set_manual_path");
export const setGameEnabled =
  callable<[game_key: string, enabled: boolean], Result<{ enabled: boolean }>>("set_game_enabled");
export const setGameAutoSync = callable<
  [game_key: string, auto_sync: boolean],
  Result<{ auto_sync: boolean }>
>("set_game_auto_sync");
export const browseSave =
  callable<[game_key: string, folder: string], Result<SaveListing>>("browse_save");
/** Replaces every rule for which files are left out of a game's syncs. */
export const setSyncRules =
  callable<[game_key: string, rules: string[]], Result<{ rules: string[] }>>("set_sync_rules");
/** Look one game up on PCGamingWiki, or every unresolved game when key is "". */
export const lookupOnline =
  callable<[game_key: string], Result<{ resolved: string[] }>>("lookup_online");

/** Shows a code, for a storage to add this device with it. */
export const startPairing = callable<[], Result<{ pairing: Status["pairing"]; port: number }>>(
  "start_pairing",
);
export const cancelPairing = callable<[], Result<{}>>("cancel_pairing");
/** Asks a device to pair. Both then show a number that has to be accepted. */
export const requestPairing =
  callable<[address: string, port: number], Result<{ match: Match }>>("request_pairing");
export const answerPairing = callable<[accept: boolean], Result<{}>>("answer_pairing");
export const unpair = callable<[device_id: string], Result<{}>>("unpair");
export const refreshPeers = callable<[], Result<{}>>("refresh_peers");

export const getSyncStatus =
  callable<[device_id: string, game_key: string], Result<{ status: SyncStatus }>>(
    "get_sync_status",
  );
export const getAllSyncStatus =
  callable<[], Result<{ statuses: SyncStatus[] }>>("get_all_sync_status");
/** Syncs with every device. A resolution keeps the version here, or device_id's. */
export const syncGame = callable<
  [game_key: string, resolution: string, device_id: string],
  Result<{ results: SyncResult[] }>
>("sync_game");
export const syncAll =
  callable<[], Result<{ summary: SyncSummary }>>("sync_all");

export const getBackups =
  callable<[game_key: string], Result<{ backups: Backup[] }>>("get_backups");
export const restoreBackup =
  callable<[game_key: string, backup_path: string], Result<{ written: number }>>("restore_backup");

export const getLinkOptions =
  callable<[game_key: string], Result<{ options: LinkOption[] }>>("get_link_options");
/** Treats a game as the same as another; "" removes the link. */
export const setGameLink = callable<[game_key: string, target: string], Result<{}>>("set_game_link");

/** The 64-bit Steam id of whoever is signed in. */
export const setSteamUser = callable<[steam_id: string], Result<{}>>("set_steam_user");

/** Replaces what the backend believes is open. */
export const setRunningGames = callable<
  [games: { name: string; steam_app_id: number }[]],
  Result<{}>
>("set_running_games");

/** The games whose launch has to wait for their newest save. */
export const getLaunchGames = callable<[], Result<{ games: SteamGame[] }>>("get_launch_games");
export const prepareLaunch =
  callable<[app_name: string, steam_app_id: number], Result<LaunchState>>("prepare_launch");

/** steam_app_id is 0 for a non-Steam shortcut. */
export const onGameEvent = callable<
  [app_name: string, running: boolean, steam_app_id: number],
  Result<{}>
>("on_game_event");
