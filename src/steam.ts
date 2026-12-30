/**
 * Thin, defensive access to the Steam client globals.
 *
 * These are not a public API, so every lookup is guarded: if Valve moves
 * something, auto-sync quietly stops working rather than taking the whole
 * plugin down with it.
 */

import { Router } from "@decky/ui";

/** Steam's app_type bitmask values: a regular game, and a non-Steam shortcut. */
const APP_TYPE_GAME = 1;
const APP_TYPE_SHORTCUT = 1073741824;

interface AppOverview {
  appid: number;
  display_name: string;
  app_type: number;
}

interface LifetimeUpdate {
  unAppID: number;
  bRunning: boolean;
}

declare const appStore: { GetAppOverviewByAppID?: (id: number) => AppOverview | undefined } | undefined;
declare const SteamClient: {
  GameSessions?: {
    RegisterForAppLifetimeNotifications?: (
      cb: (update: LifetimeUpdate) => void,
    ) => { unregister: () => void };
  };
} | undefined;

function appOverview(appId: number): AppOverview | undefined {
  try {
    return typeof appStore !== "undefined"
      ? appStore?.GetAppOverviewByAppID?.(appId)
      : undefined;
  } catch {
    return undefined;
  }
}

declare const App: { m_CurrentUser?: { strSteamID?: string } } | undefined;

/** The Steam id of the signed-in user, or "" if Steam does not say. */
export function currentUser(): string {
  try {
    return (typeof App !== "undefined" && App?.m_CurrentUser?.strSteamID) || "";
  } catch {
    return "";
  }
}

/** The name and Steam id of a game, or nothing for tools, music and the like. */
function identify(overview: AppOverview | undefined) {
  const isShortcut = overview?.app_type === APP_TYPE_SHORTCUT;
  const name = overview?.display_name?.trim();
  if (!overview || !name || (!isShortcut && overview.app_type !== APP_TYPE_GAME)) return undefined;
  return { name, steam_app_id: isShortcut ? 0 : overview.appid };
}

/** The games open right now, or undefined if Steam does not say. */
export function runningGames() {
  try {
    const apps = Router?.RunningApps as unknown as AppOverview[] | undefined;
    if (!Array.isArray(apps)) return undefined;
    return apps.map(identify).filter((game) => game !== undefined);
  } catch {
    return undefined;
  }
}

/**
 * Subscribe to games starting and stopping.
 *
 * Steam games are reported with their app id, and the backend decides whether
 * Steam Cloud already covers them. Shortcuts are reported with 0, since their
 * id differs per device and only the name identifies them.
 */
export function registerGameLifetime(
  handler: (appName: string, running: boolean, steamAppId: number) => void,
): () => void {
  try {
    const registration =
      typeof SteamClient !== "undefined"
        ? SteamClient?.GameSessions?.RegisterForAppLifetimeNotifications?.((update) => {
            const game = identify(appOverview(update.unAppID));
            if (game) handler(game.name, update.bRunning, game.steam_app_id);
          })
        : undefined;

    return () => {
      try {
        registration?.unregister();
      } catch {
        /* already gone */
      }
    };
  } catch (error) {
    console.error("[savesync] could not hook game lifetime notifications", error);
    return () => undefined;
  }
}
