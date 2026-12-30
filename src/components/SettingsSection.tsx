import { PanelSection, PanelSectionRow, SliderField, ToggleField } from "@decky/ui";
import { useState } from "react";
import { updateSettings } from "../api";
import type { Settings, Status } from "../types";

interface Props {
  status: Status;
  onChanged: () => void;
}

export function SettingsSection({ status, onChanged }: Props) {
  const [settings, setSettings] = useState<Settings>(status.settings);

  const update = async (patch: Partial<Settings>) => {
    setSettings((current) => ({ ...current, ...patch }));
    await updateSettings(patch);
    onChanged();
  };

  return (
    <PanelSection title="Settings">
      <PanelSectionRow>
        <ToggleField
          label="Sync when a game closes"
          description="Uploads your save the moment you quit, like Steam Cloud."
          checked={settings.auto_sync_on_game_close}
          onChange={(value) => update({ auto_sync_on_game_close: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField
          label="Sync before a game starts"
          description="When you press Play, gets the newest save first and then starts the game."
          checked={settings.auto_sync_on_game_launch}
          onChange={(value) => update({ auto_sync_on_game_launch: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField
          label="Sync when a device connects"
          description="Brings both up to date as soon as they see each other. Conflicts still wait for you."
          checked={settings.auto_sync_on_connect}
          onChange={(value) => update({ auto_sync_on_connect: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField
          label="Discoverable on this network"
          description="Lets your PC find this device automatically."
          checked={settings.discovery_enabled}
          onChange={(value) => update({ discovery_enabled: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField
          label="Look up unknown games online"
          description="Asks PCGamingWiki where a game keeps its saves when the built-in database does not know it. Results are cached on this device."
          checked={settings.wiki_lookup_enabled}
          onChange={(value) => update({ wiki_lookup_enabled: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField
          label="Include Steam games without Steam Cloud"
          description="Also syncs installed Steam games that have no cloud saves of their own."
          checked={settings.steam_games_enabled}
          onChange={(value) => update({ steam_games_enabled: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleField
          label="Mirror deletions"
          description="Remove save files here that no longer exist on the other device."
          checked={settings.delete_extraneous}
          onChange={(value) => update({ delete_extraneous: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <SliderField
          label="Backups kept per game"
          description="A snapshot is taken before any sync overwrites a save."
          value={settings.backup_keep}
          min={1}
          max={30}
          step={1}
          showValue
          onChange={(value) => update({ backup_keep: value })}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <div style={{ fontSize: "0.72em", opacity: 0.55, paddingTop: "6px" }}>
          {status.device_name} · v{status.version} · port {status.port} ·{" "}
          {status.database_size} games in the save database
          {status.wiki_cache_size > 0 && ` · ${status.wiki_cache_size} looked up online`}
        </div>
      </PanelSectionRow>
    </PanelSection>
  );
}
