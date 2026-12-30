/**
 * Thin, defensive access to the Steam client globals.
 *
 * These are not a public API, so every lookup is guarded: if Valve moves
 * something, auto-sync quietly stops working rather than taking the whole
 * plugin down with it.
 */

import { Router } from "@decky/ui";
import type { SteamGame } from "./types";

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
  Apps?: {
    RegisterForGameActionStart?: (
      cb: (actionId: number, gameId: string, action: string) => void,
    ) => { unregister: () => void };
    CancelGameAction?: (actionId: number) => void;
    RunGame?: (gameId: string, launchOptions: string, param: number, source: number) => void;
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
function identify(overview: AppOverview | undefined): SteamGame | undefined {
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

/** How long after starting a held game its launch is let through. */
const RELEASE_TIME = 30000;

/** Steam's 64-bit game id holds a shortcut's app id in its upper half. */
function appIdOf(gameId: string): number {
  const id = BigInt(gameId);
  return Number(id > BigInt(0xffffffff) ? id >> BigInt(32) : id);
}

function isRunning(appId: number): boolean {
  const apps = Router?.RunningApps as unknown as AppOverview[] | undefined;
  return Array.isArray(apps) && apps.some((app) => app.appid === appId);
}

/**
 * Hold games back between pressing Play and starting them.
 *
 * Steam cannot pause a launch, so it is cancelled and started again once
 * `prepare` is done. `wants` has to answer at once, or the launch gets away.
 * Any trouble starts the game: not being able to play is worse than an old save.
 */
export function registerLaunchHold(
  wants: (game: SteamGame) => boolean,
  prepare: (game: SteamGame) => Promise<boolean>,
): () => void {
  const apps = typeof SteamClient !== "undefined" ? SteamClient?.Apps : undefined;
  if (!apps?.RegisterForGameActionStart || !apps.CancelGameAction || !apps.RunGame) {
    return () => undefined;
  }
  const held = new Set<string>();
  const released = new Map<string, number>();

  const start = (gameId: string) => {
    released.set(gameId, Date.now());
    apps.RunGame?.(gameId, "", -1, 100);
  };

  try {
    const registration = apps.RegisterForGameActionStart((actionId, rawId, action) => {
      try {
        if (action !== "LaunchApp") return;
        const gameId = String(rawId);
        const release = released.get(gameId);
        released.delete(gameId);
        if (release !== undefined && Date.now() - release < RELEASE_TIME) return;

        const appId = appIdOf(gameId);
        const game = identify(appOverview(appId));
        if (!game || isRunning(appId) || !wants(game)) return;

        apps.CancelGameAction?.(actionId);
        if (held.has(gameId)) return; // Play was pressed again meanwhile.
        held.add(gameId);
        prepare(game)
          .catch((error) => {
            console.error("[savesync] could not sync before the game", error);
            return true;
          })
          .then((play) => {
            held.delete(gameId);
            if (play) start(gameId);
          });
      } catch (error) {
        console.error("[savesync] could not hold a launch", error);
      }
    });
    return () => {
      try {
        registration?.unregister();
      } catch {
        /* already gone */
      }
    };
  } catch (error) {
    console.error("[savesync] could not hook game launches", error);
    return () => undefined;
  }
}
