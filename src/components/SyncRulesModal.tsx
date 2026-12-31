import {
  DialogButton,
  Focusable,
  ModalRoot,
  PanelSection,
  PanelSectionRow,
  Spinner,
  TextField,
  ToggleField,
} from "@decky/ui";
import { useCallback, useEffect, useState } from "react";
import { browseSave, setSyncRules } from "../api";
import { humanSize } from "../format";
import type { Game, SaveItem, SaveListing } from "../types";

/** What games usually call their settings. Some keep progress in them too. */
const SETTINGS_PATTERNS = ["*.ini", "*.cfg", "*.conf"];

interface Props {
  game: Game;
  closeModal?: () => void;
}

function same(a: string, b: string) {
  return a.toLowerCase() === b.toLowerCase();
}

function ruleFor(item: SaveItem) {
  return item.is_folder ? `${item.path}/` : item.path;
}

/** Choose which files and folders of a save take part in a sync. */
export function SyncRulesModal({ game, closeModal }: Props) {
  const [listing, setListing] = useState<SaveListing | null>(null);
  const [pattern, setPattern] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  const open = useCallback(
    async (folder: string) => {
      setBusy(true);
      const res = await browseSave(game.game_key, folder);
      setBusy(false);
      if (res.ok) setListing(res);
      else setMessage(res.error);
    },
    [game.game_key],
  );

  useEffect(() => {
    void open("");
  }, [open]);

  const folder = listing?.folder ?? "";
  const rules = listing?.rules ?? [];

  const save = async (next: string[]) => {
    setBusy(true);
    const res = await setSyncRules(game.game_key, next);
    setBusy(false);
    setMessage(res.ok ? "" : res.error);
    if (res.ok) await open(folder);
    return res.ok;
  };

  const without = (remove: string[]) =>
    rules.filter((rule) => !remove.some((other) => same(rule, other)));

  const skipsSettings = SETTINGS_PATTERNS.every((p) => rules.some((rule) => same(rule, p)));

  return (
    <ModalRoot closeModal={closeModal}>
      <div style={{ fontSize: "1.2em", fontWeight: "bold", marginBottom: "6px" }}>
        What to sync: {game.app_name}
      </div>
      <div style={{ fontSize: "0.8em", opacity: 0.7, marginBottom: "10px" }}>
        This is the same for all your devices. Anything turned off stays as it is on each
        one: it is not sent, overwritten or deleted. The storage, if you have one, deletes
        its copy.
      </div>

      {message && (
        <div style={{ fontSize: "0.8em", color: "#ff9f6b", marginBottom: "8px" }}>{message}</div>
      )}

      <PanelSection title={folder ? `Files in ${folder}` : "Files"}>
        {folder && (
          <PanelSectionRow>
            <DialogButton
              disabled={busy}
              onClick={() => void open(folder.split("/").slice(0, -1).join("/"))}
            >
              Back to the parent folder
            </DialogButton>
          </PanelSectionRow>
        )}
        {!listing && busy && <Spinner style={{ width: "20px", height: "20px" }} />}
        {listing?.items.length === 0 && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.8em", opacity: 0.6 }}>There are no files here.</div>
          </PanelSectionRow>
        )}
        {listing?.items.map((item) => {
          const own = ruleFor(item);
          // Covered by a pattern or a parent folder: only that rule can bring it back.
          const inherited = item.rule !== "" && !same(item.rule, own);
          const size = item.is_folder
            ? `${item.file_count} file${item.file_count === 1 ? "" : "s"} · ${humanSize(item.size)}`
            : humanSize(item.size);
          return (
            <PanelSectionRow key={`${item.path}:${item.rule}`}>
              <ToggleField
                label={item.is_folder ? `${item.name}/` : item.name}
                description={inherited ? `${size} · left out by ${item.rule}` : size}
                checked={item.rule === ""}
                disabled={busy || inherited}
                onChange={(value) => void save(value ? without([own]) : [...rules, own])}
              />
              {item.is_folder && item.rule === "" && (
                <DialogButton disabled={busy} onClick={() => void open(item.path)}>
                  Open {item.name}
                </DialogButton>
              )}
            </PanelSectionRow>
          );
        })}
      </PanelSection>

      <PanelSection title="By name">
        <PanelSectionRow>
          <ToggleField
            label="Leave out common settings files"
            description={`${SETTINGS_PATTERNS.join(", ")}. Check the list above first: some games keep progress in these files.`}
            checked={skipsSettings}
            disabled={busy || !listing}
            onChange={(value) =>
              void save([...without(SETTINGS_PATTERNS), ...(value ? SETTINGS_PATTERNS : [])])
            }
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <TextField
            label="Leave out files matching"
            description="For example *.log, or Shaders/ for a folder"
            value={pattern}
            onChange={(event) => setPattern(event.target.value)}
          />
          <DialogButton
            disabled={busy || !listing || !pattern.trim()}
            onClick={async () => {
              if (await save([...rules, pattern])) setPattern("");
            }}
          >
            Add
          </DialogButton>
        </PanelSectionRow>
      </PanelSection>

      {rules.length > 0 && (
        <PanelSection title={`Left out (${rules.length})`}>
          {rules.map((rule) => (
            <PanelSectionRow key={rule}>
              <Focusable style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                <div style={{ flex: 1, fontSize: "0.8em", wordBreak: "break-all" }}>{rule}</div>
                <DialogButton
                  style={{ minWidth: "90px" }}
                  disabled={busy}
                  onClick={() => void save(without([rule]))}
                >
                  Remove
                </DialogButton>
              </Focusable>
            </PanelSectionRow>
          ))}
        </PanelSection>
      )}
    </ModalRoot>
  );
}
