import {
  ButtonItem,
  Field,
  PanelSection,
  PanelSectionRow,
  showModal,
  Spinner,
} from "@decky/ui";
import { useCallback, useEffect, useState } from "react";
import { getAllSyncStatus, getGames, syncAll, syncGame } from "../api";
import { describeState, humanSize, relativeTime } from "../format";
import type { Game, Status, SyncStatus } from "../types";
import { ConflictModal } from "./ConflictModal";
import { GameDetailModal } from "./GameDetailModal";

interface Props {
  status: Status;
  activePeerId: string;
  toast: (title: string, body: string) => void;
  refreshToken: number;
}

export function GamesSection({ status, activePeerId, toast, refreshToken }: Props) {
  const [games, setGames] = useState<Game[]>([]);
  const [statuses, setStatuses] = useState<Record<string, SyncStatus>>({});
  const [loading, setLoading] = useState(true);
  const [comparing, setComparing] = useState(false);
  const [busyGame, setBusyGame] = useState("");

  const peer = status.peers.find((p) => p.device_id === activePeerId);
  const peerOnline = status.discovered.some((d) => d.device_id === activePeerId);

  const loadGames = useCallback(async (refresh: boolean) => {
    setLoading(true);
    const res = await getGames(refresh);
    setGames(res.ok ? res.games : []);
    setLoading(false);
    if (!res.ok) toast("Could not read your games", res.error);
  }, [toast]);

  const loadStatuses = useCallback(async () => {
    if (!activePeerId || !peerOnline) {
      setStatuses({});
      return;
    }
    setComparing(true);
    const res = await getAllSyncStatus(activePeerId);
    setComparing(false);
    if (!res.ok) {
      setStatuses({});
      return;
    }
    const next: Record<string, SyncStatus> = {};
    for (const entry of res.statuses) next[entry.game_key] = entry;
    setStatuses(next);
  }, [activePeerId, peerOnline]);

  useEffect(() => {
    void loadGames(false);
  }, [loadGames, refreshToken]);

  useEffect(() => {
    void loadStatuses();
  }, [loadStatuses, refreshToken]);

  const runSync = async (game: Game, resolution = "") => {
    if (!activePeerId) {
      toast("No device selected", "Pick a paired device first.");
      return;
    }
    setBusyGame(game.game_key);
    const res = await syncGame(activePeerId, game.game_key, resolution);
    setBusyGame("");

    if (!res.ok) {
      toast(`${game.app_name} failed to sync`, res.error);
      return;
    }

    const result = res.result;
    if (result.needs_user_choice && !result.ok) {
      showModal(
        <ConflictModal
          status={result}
          peerName={peer?.name ?? "the other device"}
          localName={status.device_name}
          onResolve={(choice) => void runSync(game, choice)}
        />,
      );
      return;
    }

    if (result.action === "none") {
      // "Nothing to do" and "nothing found anywhere" are very different
      // outcomes; reporting both as success hides a broken save path.
      if (result.state === "empty") {
        toast(game.app_name, "No save data found on either device.");
      } else if (result.state === "unavailable" || result.state === "remote_missing") {
        toast(game.app_name, result.reason);
      } else {
        toast(game.app_name, "Already up to date.");
      }
    } else {
      const verb = result.action === "upload" ? "Uploaded" : "Downloaded";
      toast(game.app_name, `${verb} ${result.result?.written ?? 0} file(s).`);
    }
    void loadStatuses();
  };

  const runSyncAll = async () => {
    if (!activePeerId) return;
    setComparing(true);
    const res = await syncAll(activePeerId);
    setComparing(false);
    if (!res.ok) {
      toast("Sync failed", res.error);
      return;
    }
    const { synced, conflicts, failures, skipped } = res.summary;
    toast(
      "Sync finished",
      `${synced.length} synced` +
        (conflicts.length ? `, ${conflicts.length} need a choice` : "") +
        (failures.length ? `, ${failures.length} failed` : "") +
        (skipped?.length ? `, ${skipped.length} skipped` : ""),
    );
    void loadStatuses();
  };

  if (loading) {
    return (
      <PanelSection title="Games">
        <PanelSectionRow>
          <div style={{ display: "flex", justifyContent: "center", padding: "16px" }}>
            <Spinner />
          </div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  const resolved = games.filter((game) => game.is_resolved);
  const unresolved = games.filter((game) => !game.is_resolved);

  return (
    <>
      <PanelSection
        title={`Games (${resolved.length})`}
        spinner={comparing}
      >
        {games.length === 0 && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.8em", opacity: 0.7 }}>
              No games without Steam Cloud found. Install one, or add a non-Steam
              game to Steam, launch it once so Proton creates its prefix, then rescan.
            </div>
          </PanelSectionRow>
        )}

        {activePeerId && !peerOnline && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.8em", opacity: 0.7 }}>
              {peer?.name ?? "That device"} is offline. Saves will sync when it is back
              on the network.
            </div>
          </PanelSectionRow>
        )}

        {resolved.map((game) => {
          const entry = statuses[game.game_key];
          const style = entry ? describeState(entry.state) : null;
          const busy = busyGame === game.game_key;
          return (
            <PanelSectionRow key={game.game_key}>
              <Field
                label={game.app_name}
                description={
                  entry
                    ? entry.reason
                    : `${game.file_count} file${game.file_count === 1 ? "" : "s"} · ` +
                      `${humanSize(game.total_size)} · changed ${relativeTime(game.newest_mtime)}`
                }
                onActivate={() => void runSync(game)}
                onOptionsActionDescription="Game options"
                onOptionsButton={() =>
                  showModal(
                    <GameDetailModal game={game} onChanged={() => void loadGames(true)} />,
                  )
                }
                bottomSeparator="thick"
                highlightOnFocus
                focusable
              >
                {busy ? (
                  <Spinner style={{ width: "16px", height: "16px" }} />
                ) : (
                  style && (
                    <div style={{ fontSize: "0.75em", color: style.color }}>
                      {style.label}
                    </div>
                  )
                )}
              </Field>
            </PanelSectionRow>
          );
        })}

        {resolved.length > 0 && (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              disabled={!activePeerId || !peerOnline || comparing}
              onClick={runSyncAll}
            >
              {peerOnline && peer ? `Sync everything with ${peer.name}` : "Sync everything"}
            </ButtonItem>
          </PanelSectionRow>
        )}

        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => void loadGames(true)}>
            Rescan games
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      {unresolved.length > 0 && (
        <PanelSection title={`No save folder found (${unresolved.length})`}>
          {unresolved.map((game) => (
            <PanelSectionRow key={game.game_key}>
              <Field
                label={game.app_name}
                description={
                  game.unresolved_reason ||
                  (game.prefix
                    ? "Could not work out where this game saves. Pick the folder yourself."
                    : "Launch the game once so Proton creates its prefix.")
                }
                onActivate={() =>
                  showModal(
                    <GameDetailModal game={game} onChanged={() => void loadGames(true)} />,
                  )
                }
                highlightOnFocus
                focusable
              />
            </PanelSectionRow>
          ))}
        </PanelSection>
      )}
    </>
  );
}
