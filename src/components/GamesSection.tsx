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
import { describeResults, humanSize, relativeTime, summarise } from "../format";
import type { Game, Status, SyncStatus } from "../types";
import { ConflictModal } from "./ConflictModal";
import { GameDetailModal } from "./GameDetailModal";

interface Props {
  status: Status;
  toast: (title: string, body: string) => void;
  refreshToken: number;
}

export function GamesSection({ status, toast, refreshToken }: Props) {
  const [games, setGames] = useState<Game[]>([]);
  const [statuses, setStatuses] = useState<Record<string, SyncStatus[]>>({});
  const [loading, setLoading] = useState(true);
  const [comparing, setComparing] = useState(false);
  const [busyGame, setBusyGame] = useState("");

  const hasPeers = status.peers.length > 0;
  // A string, so that polling does not trigger a comparison unless it changes.
  const online = status.discovered
    .filter((d) => d.is_paired)
    .map((d) => d.device_id)
    .sort()
    .join();

  const loadGames = useCallback(async (refresh: boolean) => {
    setLoading(true);
    const res = await getGames(refresh);
    setGames(res.ok ? res.games : []);
    setLoading(false);
    if (!res.ok) toast("Could not read your games", res.error);
  }, [toast]);

  const loadStatuses = useCallback(async () => {
    if (!online) {
      setStatuses({});
      return;
    }
    setComparing(true);
    const res = await getAllSyncStatus();
    setComparing(false);
    if (!res.ok) {
      setStatuses({});
      return;
    }
    const next: Record<string, SyncStatus[]> = {};
    for (const entry of res.statuses) (next[entry.game_key] ??= []).push(entry);
    setStatuses(next);
  }, [online]);

  useEffect(() => {
    void loadGames(false);
  }, [loadGames, refreshToken]);

  useEffect(() => {
    void loadStatuses();
  }, [loadStatuses, refreshToken]);

  /** Syncs with every device; a resolution answers the conflict with one of them. */
  const runSync = async (game: Game, resolution = "", deviceId = "") => {
    if (!hasPeers) {
      toast("No paired devices", "Pair a device first.");
      return;
    }
    setBusyGame(game.game_key);
    const res = await syncGame(game.game_key, resolution, deviceId);
    setBusyGame("");

    if (!res.ok) {
      toast(`${game.app_name} failed to sync`, res.error);
      return;
    }

    // One question at a time: answering it syncs again and brings up the next.
    const conflict = res.results.find((r) => r.needs_user_choice && !r.ok);
    if (conflict) {
      showModal(
        <ConflictModal
          status={conflict}
          peerName={conflict.peer_name || "the other device"}
          localName={status.device_name}
          onResolve={(choice) => void runSync(game, choice, conflict.peer_id)}
        />,
      );
    } else {
      toast(game.app_name, describeResults(res.results));
    }
    void loadStatuses();
  };

  const runSyncAll = async () => {
    setComparing(true);
    const res = await syncAll();
    setComparing(false);
    if (!res.ok) {
      toast("Sync failed", res.error);
      return;
    }
    const { synced, conflicts, failures, skipped, offline } = res.summary;
    const count = (list: { game_key: string }[]) => new Set(list.map((i) => i.game_key)).size;
    toast(
      "Sync finished",
      `${count(synced)} synced` +
        (conflicts.length ? `, ${count(conflicts)} need a choice` : "") +
        (failures.length ? `, ${count(failures)} failed` : "") +
        (skipped.length ? `, ${skipped.length} skipped` : "") +
        (offline.length ? `. Offline: ${offline.join(", ")}` : ""),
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

        {hasPeers && !online && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.8em", opacity: 0.7 }}>
              None of your devices is online. Saves will sync when one is back on the
              network.
            </div>
          </PanelSectionRow>
        )}

        {resolved.map((game) => {
          const summary = summarise(statuses[game.game_key] ?? []);
          const style = !game.enabled
            ? { label: "Off", color: "#8b97a8" }
            : summary;
          const busy = busyGame === game.game_key;
          return (
            <PanelSectionRow key={game.game_key}>
              <Field
                label={game.app_name}
                description={
                  !game.enabled
                    ? "Sync is turned off for this game."
                    : summary
                    ? summary.reason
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
              disabled={!online || comparing}
              onClick={runSyncAll}
            >
              Sync everything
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
