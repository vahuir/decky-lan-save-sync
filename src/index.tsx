import { PanelSection, PanelSectionRow, staticClasses } from "@decky/ui";
import { addEventListener, definePlugin, removeEventListener, toaster } from "@decky/api";
import { useCallback, useEffect, useState } from "react";
import { FaCloudArrowUp } from "react-icons/fa6";

import { getLaunchGames, getStatus, onGameEvent, setRunningGames, setSteamUser } from "./api";
import { DeviceSection } from "./components/DeviceSection";
import { GamesSection } from "./components/GamesSection";
import { syncBeforeLaunch } from "./components/LaunchModal";
import { SettingsSection } from "./components/SettingsSection";
import { currentUser, registerGameLifetime, registerLaunchHold, runningGames } from "./steam";
import type { Match, Status, SteamGame } from "./types";

const EVT_PEERS = "savesync_peers_changed";
const EVT_SYNC = "savesync_sync_event";
const EVT_CONFLICT = "savesync_conflict";
const EVT_MATCH = "savesync_match";

function toast(title: string, body: string) {
  toaster.toast({ title, body });
}

/** The games to hold back when Play is pressed. Kept here: Steam does not wait for an answer. */
let launchGames: SteamGame[] = [];

async function refreshLaunchGames() {
  try {
    const res = await getLaunchGames();
    if (res.ok) launchGames = res.games;
  } catch (error) {
    console.error("[savesync] could not read the games to hold back", error);
  }
}

/** Tells the backend who is playing and what is open, in case it missed something. */
async function reportSteamState() {
  try {
    const user = currentUser();
    if (user) await setSteamUser(user);
    const games = runningGames();
    if (games) await setRunningGames(games);
  } catch (error) {
    console.error("[savesync] could not report Steam's state", error);
  }
}

function Content() {
  const [status, setStatus] = useState<Status | null>(null);
  const [problem, setProblem] = useState("");
  const [refreshToken, setRefreshToken] = useState(0);

  const refresh = useCallback(async () => {
    try {
      const res = await getStatus();
      setStatus(res.ok ? res : null);
      setProblem(res.ok ? "" : res.error);
      void refreshLaunchGames();
    } catch (error) {
      console.error("[savesync] failed to read status", error);
    }
  }, []);

  useEffect(() => {
    void reportSteamState();
    void refresh();
    const listener = () => void refresh();
    // Saves that changed on their own: the list shown is out of date.
    const syncListener = (action: string) => {
      if (action === "automatic" || action === "received") {
        setRefreshToken((value) => value + 1);
      }
    };
    addEventListener(EVT_PEERS, listener);
    addEventListener(EVT_MATCH, listener);
    addEventListener<[string, string, string]>(EVT_SYNC, syncListener);
    // Poll slowly as a backstop: discovery events cover most changes, but a
    // peer going quiet is only noticed on the next sweep.
    const timer = setInterval(() => void refresh(), 10000);
    return () => {
      removeEventListener(EVT_PEERS, listener);
      removeEventListener(EVT_MATCH, listener);
      removeEventListener(EVT_SYNC, syncListener);
      clearInterval(timer);
    };
  }, [refresh]);

  const bump = useCallback(() => {
    void refresh();
    setRefreshToken((value) => value + 1);
  }, [refresh]);

  if (!status) {
    return (
      <PanelSection>
        <PanelSectionRow>
          <div style={{ opacity: 0.7 }}>{problem || "Starting LAN Save Sync…"}</div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  return (
    <>
      <DeviceSection
        status={status}
        onChanged={bump}
        toast={toast}
      />
      <GamesSection
        status={status}
        toast={toast}
        refreshToken={refreshToken}
      />
      <SettingsSection status={status} onChanged={bump} />
    </>
  );
}

export default definePlugin(() => {
  // Auto-sync: send the save when a game exits. Starts are reported too, so that
  // an open game is left alone. The backend skips games Steam Cloud covers.
  void reportSteamState().then(refreshLaunchGames);
  const unhook = registerGameLifetime((appName, running, steamAppId) => {
    onGameEvent(appName, running, steamAppId)
      .catch((error) => console.error("[savesync] auto-sync failed", error))
      .then(refreshLaunchGames);
  });
  const unhold = registerLaunchHold(
    (game) =>
      launchGames.some(
        (known) =>
          known.steam_app_id === game.steam_app_id &&
          (game.steam_app_id !== 0 || known.name === game.name),
      ),
    syncBeforeLaunch,
  );
  const peersListener = () => void refreshLaunchGames();

  const syncListener = (action: string, peerName: string, gameKey: string) => {
    if (action === "upload") toast("Save uploaded", `${gameKey} → ${peerName}`);
    else if (action === "download") toast("Save downloaded", `${gameKey} ← ${peerName}`);
    else if (action === "received") toast("Save updated", `${peerName} sent a new ${gameKey} save`);
    else if (action === "automatic" && gameKey !== "0") {
      toast("Saves synced", `${gameKey} game${gameKey === "1" ? "" : "s"} with ${peerName}`);
    } else if (action === "paired") toast("Device paired", peerName);
  };

  const conflictListener = (gameKey: string, appName: string) => {
    toaster.toast({
      title: "Save conflict",
      body: `${appName || gameKey} changed on both devices. Open LAN Save Sync to choose.`,
    });
  };

  // Only a notice: strangers on the network can ask too, even in the middle of a game.
  const matchListener = (match: Match) => {
    if (match.state === "waiting") {
      if (!match.outgoing && !match.accepted_here) {
        toast(`${match.device_name} wants to pair`, "Open LAN Save Sync to answer.");
      }
    } else if (match.state !== "accepted") {
      toast("Not paired", `${match.device_name}: ${match.state}`);
    }
  };

  addEventListener(EVT_PEERS, peersListener);
  addEventListener<[Match]>(EVT_MATCH, matchListener);
  addEventListener<[string, string, string]>(EVT_SYNC, syncListener);
  addEventListener<[string, string]>(EVT_CONFLICT, conflictListener);

  return {
    name: "LAN Save Sync",
    titleView: <div className={staticClasses.Title}>LAN Save Sync</div>,
    content: <Content />,
    icon: <FaCloudArrowUp />,
    onDismount() {
      unhook();
      unhold();
      removeEventListener(EVT_PEERS, peersListener);
      removeEventListener(EVT_MATCH, matchListener);
      removeEventListener(EVT_SYNC, syncListener);
      removeEventListener(EVT_CONFLICT, conflictListener);
    },
  };
});
