import { PanelSection, PanelSectionRow, staticClasses } from "@decky/ui";
import { addEventListener, definePlugin, removeEventListener, toaster } from "@decky/api";
import { useCallback, useEffect, useState } from "react";
import { FaCloudArrowUp } from "react-icons/fa6";

import { getStatus, onGameEvent } from "./api";
import { DeviceSection } from "./components/DeviceSection";
import { GamesSection } from "./components/GamesSection";
import { SettingsSection } from "./components/SettingsSection";
import { registerGameLifetime } from "./steam";
import type { Status } from "./types";

const EVT_PEERS = "savesync_peers_changed";
const EVT_SYNC = "savesync_sync_event";
const EVT_CONFLICT = "savesync_conflict";

function toast(title: string, body: string) {
  toaster.toast({ title, body });
}

function Content() {
  const [status, setStatus] = useState<Status | null>(null);
  const [activePeerId, setActivePeerId] = useState("");
  const [refreshToken, setRefreshToken] = useState(0);

  const refresh = useCallback(async () => {
    try {
      const next = await getStatus();
      setStatus(next);
      // Default to the first paired device so the panel is useful immediately.
      setActivePeerId((current) => {
        if (current && next.peers.some((peer) => peer.device_id === current)) {
          return current;
        }
        const online = next.peers.find((peer) =>
          next.discovered.some((d) => d.device_id === peer.device_id),
        );
        return online?.device_id ?? next.peers[0]?.device_id ?? "";
      });
    } catch (error) {
      console.error("[savesync] failed to read status", error);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const listener = () => void refresh();
    addEventListener(EVT_PEERS, listener);
    // Poll slowly as a backstop: discovery events cover most changes, but a
    // peer going quiet is only noticed on the next sweep.
    const timer = setInterval(() => void refresh(), 10000);
    return () => {
      removeEventListener(EVT_PEERS, listener);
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
          <div style={{ opacity: 0.7 }}>Starting Local Saves Sync…</div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  return (
    <>
      <DeviceSection
        status={status}
        activePeerId={activePeerId}
        onSelectPeer={setActivePeerId}
        onChanged={bump}
        toast={toast}
      />
      <GamesSection
        status={status}
        activePeerId={activePeerId}
        toast={toast}
        refreshToken={refreshToken}
      />
      <SettingsSection status={status} onChanged={bump} />
    </>
  );
}

export default definePlugin(() => {
  // Auto-sync: pull the newest save before a game starts, push it back
  // when it exits. The backend skips games Steam Cloud already covers.
  const unhook = registerGameLifetime((appName, running, steamAppId) => {
    onGameEvent(appName, running, steamAppId).catch((error) =>
      console.error("[savesync] auto-sync failed", error),
    );
  });

  const syncListener = (action: string, peerName: string, gameKey: string) => {
    if (action === "upload") toast("Save uploaded", `${gameKey} → ${peerName}`);
    else if (action === "download") toast("Save downloaded", `${gameKey} ← ${peerName}`);
    else if (action === "received") toast("Save updated", `${peerName} sent a new ${gameKey} save`);
    else if (action === "paired") toast("Device paired", peerName);
  };

  const conflictListener = (gameKey: string, appName: string) => {
    toaster.toast({
      title: "Save conflict",
      body: `${appName || gameKey} changed on both devices. Open Local Saves Sync to choose.`,
    });
  };

  addEventListener<[string, string, string]>(EVT_SYNC, syncListener);
  addEventListener<[string, string]>(EVT_CONFLICT, conflictListener);

  return {
    name: "Local Saves Sync",
    titleView: <div className={staticClasses.Title}>Local Saves Sync</div>,
    content: <Content />,
    icon: <FaCloudArrowUp />,
    onDismount() {
      unhook();
      removeEventListener(EVT_SYNC, syncListener);
      removeEventListener(EVT_CONFLICT, conflictListener);
    },
  };
});
