import {
  DialogButton,
  Focusable,
  ModalRoot,
  PanelSection,
  PanelSectionRow,
  showModal,
  ToggleField,
} from "@decky/ui";
import { type FileSelectionType, openFilePicker } from "@decky/api";
import { useEffect, useState } from "react";
import {
  getBackups,
  getGames,
  getLinkOptions,
  lookupOnline,
  restoreBackup,
  setGameAutoSync,
  setGameEnabled,
  setGameLink,
  setManualPath,
} from "../api";
import { confidenceLabel, humanSize, relativeTime } from "../format";
import type { Backup, Game, LinkOption } from "../types";
import { SyncRulesModal } from "./SyncRulesModal";

/** FileSelectionType.FOLDER; the package only ships it as an ambient const enum. */
const PICK_FOLDER = 1 as FileSelectionType;

/** Where to start looking: the current folder, else the game's own profile. */
function pickerStart(game: Game) {
  if (game.save_path && game.exists) return game.save_path;
  if (game.prefix) return `${game.prefix}/drive_c/users/steamuser`;
  return /^\/home\/[^/]+/.exec(game.install_dir)?.[0] ?? "/home/deck";
}

interface Props {
  game: Game;
  onChanged: () => void;
  closeModal?: () => void;
}

/** Per-game settings: which folder, whether to sync it, and backup recovery. */
export function GameDetailModal({ game: initial, onChanged, closeModal }: Props) {
  const [game, setGame] = useState(initial);
  const [enabled, setEnabled] = useState(game.enabled);
  const [autoSync, setAutoSync] = useState(game.auto_sync);
  const [backups, setBackups] = useState<Backup[]>([]);
  const [links, setLinks] = useState<LinkOption[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => {
    getBackups(game.game_key)
      .then((res) => setBackups(res.ok ? res.backups : []))
      .catch(() => undefined);
    getLinkOptions(game.game_key)
      .then((res) => setLinks(res.ok ? res.options : []))
      .catch(() => undefined);
  }, [game.game_key]);

  const toggle = async (value: boolean) => {
    setEnabled(value);
    await setGameEnabled(game.game_key, value);
    onChanged();
  };

  const toggleAutoSync = async (value: boolean) => {
    setAutoSync(value);
    await setGameAutoSync(game.game_key, value);
    onChanged();
  };

  const chooseFolder = async (path: string) => {
    setBusy(true);
    const res = await setManualPath(game.game_key, path);
    if (res.ok) {
      const games = await getGames(false);
      const updated = games.ok && games.games.find((g) => g.game_key === game.game_key);
      if (updated) setGame(updated);
    }
    setBusy(false);
    setMessage(res.ok ? "Save folder updated." : res.error);
    onChanged();
  };

  const link = async (target: string) => {
    setBusy(true);
    const res = await setGameLink(game.game_key, target);
    onChanged();
    if (res.ok) {
      closeModal?.(); // The game goes by another key now.
    } else {
      setBusy(false);
      setMessage(res.error);
    }
  };

  const browse = async () => {
    let picked: string;
    try {
      // Hidden folders matter: native Linux games save under ~/.local or ~/.config.
      const res = await openFilePicker(
        PICK_FOLDER, pickerStart(game), false, true, undefined, undefined, true,
      );
      picked = res.path;
    } catch {
      return; // Closed without choosing.
    }
    if (picked) await chooseFolder(picked);
  };

  const lookUp = async () => {
    setBusy(true);
    setMessage("Asking PCGamingWiki…");
    const res = await lookupOnline(game.game_key);
    setBusy(false);
    if (!res.ok) {
      setMessage(res.error);
    } else if (res.resolved.length > 0) {
      setMessage("Found a save folder. Close and reopen this game to see it.");
    } else {
      setMessage("PCGamingWiki has nothing usable for this game. Pick the folder by hand instead.");
    }
    onChanged();
  };

  const restore = async (backup: Backup) => {
    setBusy(true);
    const res = await restoreBackup(game.game_key, backup.path);
    setBusy(false);
    setMessage(res.ok ? `Restored ${backup.name}.` : res.error);
    onChanged();
  };

  return (
    <ModalRoot closeModal={closeModal}>
      <div style={{ fontSize: "1.2em", fontWeight: "bold", marginBottom: "10px" }}>
        {game.app_name}
      </div>

      {game.origin === "steam" && (
        <div style={{ fontSize: "0.75em", opacity: 0.6, marginBottom: "10px" }}>
          Steam game without Steam Cloud
        </div>
      )}
      {game.user_name && (
        <div style={{ fontSize: "0.75em", opacity: 0.6, marginBottom: "10px" }}>
          Saves of {game.user_name}
        </div>
      )}
      {game.other_user && (
        <div style={{ fontSize: "0.8em", marginBottom: "10px" }}>{game.unresolved_reason}</div>
      )}

      <PanelSection title="Save folder">
        <PanelSectionRow>
          <div style={{ fontSize: "0.8em", wordBreak: "break-all", opacity: 0.85 }}>
            {game.save_path || "No folder found for this game."}
          </div>
        </PanelSectionRow>
        {game.is_resolved && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.75em", opacity: 0.6 }}>
              {confidenceLabel(game.save_source, game.confidence)} ·{" "}
              {game.file_count} file{game.file_count === 1 ? "" : "s"} ·{" "}
              {humanSize(game.total_size)} · changed {relativeTime(game.newest_mtime)}
            </div>
          </PanelSectionRow>
        )}
        {!game.is_resolved && !game.other_user && (
          <PanelSectionRow>
            <DialogButton disabled={busy} onClick={lookUp}>
              Look up on PCGamingWiki
            </DialogButton>
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <DialogButton disabled={busy || game.other_user} onClick={browse}>
            Choose the save folder…
          </DialogButton>
        </PanelSectionRow>
        {game.is_resolved && game.exists && (
          <PanelSectionRow>
            <DialogButton
              disabled={busy}
              onClick={() => showModal(<SyncRulesModal game={game} />)}
            >
              Choose what to sync…
            </DialogButton>
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <ToggleField
            label="Sync this game"
            description="Turn off to never sync it, whichever device starts."
            checked={enabled}
            onChange={toggle}
            disabled={busy}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label="Sync automatically"
            description="Before this game starts, when it closes and when a device connects, as set in Settings. Turn off to sync it only by hand."
            checked={enabled && autoSync}
            onChange={toggleAutoSync}
            disabled={busy || !enabled}
          />
        </PanelSectionRow>
      </PanelSection>

      {game.candidates.length > 1 && (
        <PanelSection title="Other detected folders">
          {game.candidates
            .filter((candidate) => candidate.path !== game.save_path)
            .slice(0, 5)
            .map((candidate) => (
              <PanelSectionRow key={candidate.path}>
                <Focusable
                  style={{ display: "flex", alignItems: "center", gap: "8px" }}
                  onActivate={() => chooseFolder(candidate.path)}
                >
                  <div style={{ flex: 1, fontSize: "0.75em", wordBreak: "break-all" }}>
                    <div>{candidate.path}</div>
                    <div style={{ opacity: 0.55 }}>
                      {candidate.exists
                        ? `${candidate.file_count} files · ${humanSize(candidate.total_size)}`
                        : "empty"}
                    </div>
                  </div>
                  <DialogButton
                    style={{ minWidth: "70px" }}
                    onClick={() => chooseFolder(candidate.path)}
                  >
                    Use
                  </DialogButton>
                </Focusable>
              </PanelSectionRow>
            ))}
        </PanelSection>
      )}

      {game.save_source === "manual" && (
        <PanelSection>
          <PanelSectionRow>
            <DialogButton onClick={() => chooseFolder("")}>
              Clear folder override
            </DialogButton>
          </PanelSectionRow>
        </PanelSection>
      )}

      {(game.link || (links.length > 0 && !game.other_user)) && (
        <PanelSection title="Same game on another device">
          <PanelSectionRow>
            <div style={{ fontSize: "0.75em", opacity: 0.6 }}>
              Steam games are matched by their Steam id and the rest by name. If another
              device has this same game from a different source, choose it here.
            </div>
          </PanelSectionRow>
          {game.link && (
            <PanelSectionRow>
              <DialogButton disabled={busy} onClick={() => link("")}>
                Remove the link
              </DialogButton>
            </PanelSectionRow>
          )}
          {!game.link &&
            links.slice(0, 8).map((option) => (
              <PanelSectionRow key={option.game}>
                <DialogButton disabled={busy} onClick={() => link(option.game)}>
                  {option.app_name} · {option.devices.join(", ")}
                </DialogButton>
              </PanelSectionRow>
            ))}
        </PanelSection>
      )}

      <PanelSection title={`Backups (${backups.length})`}>
        {backups.length === 0 && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.8em", opacity: 0.6 }}>
              A backup is taken automatically before any sync overwrites this save.
            </div>
          </PanelSectionRow>
        )}
        {backups.slice(0, 6).map((backup) => (
          <PanelSectionRow key={backup.path}>
            <Focusable style={{ display: "flex", alignItems: "center", gap: "8px" }}>
              <div style={{ flex: 1, fontSize: "0.78em" }}>
                <div>{relativeTime(backup.created)}</div>
                <div style={{ opacity: 0.55 }}>{humanSize(backup.size)}</div>
              </div>
              <DialogButton
                style={{ minWidth: "90px" }}
                disabled={busy}
                onClick={() => restore(backup)}
              >
                Restore
              </DialogButton>
            </Focusable>
          </PanelSectionRow>
        ))}
      </PanelSection>

      {message && (
        <div style={{ marginTop: "10px", fontSize: "0.8em", opacity: 0.8 }}>{message}</div>
      )}
    </ModalRoot>
  );
}
