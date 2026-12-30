import { ConfirmModal, DialogButton, Focusable } from "@decky/ui";
import { humanSize, relativeTime } from "../format";
import type { SyncResult } from "../types";

interface Props {
  results: SyncResult[];
  localName: string;
  /** deviceId is whose version was chosen, or "" for the one here. */
  onResolve: (choice: "local" | "remote", deviceId: string) => void;
  closeModal?: () => void;
}

interface SideProps {
  title: string;
  subtitle: string;
  files?: number;
  size?: number;
  modified?: number;
  isNewer: boolean;
  onPick: () => void;
}

function Side({ title, subtitle, files, size, modified, isNewer, onPick }: SideProps) {
  return (
    <div
      style={{
        flex: "1 1 180px",
        padding: "12px",
        borderRadius: "6px",
        background: "rgba(255,255,255,0.05)",
        border: isNewer ? "2px solid #4c9e57" : "2px solid transparent",
      }}
    >
      <div style={{ fontWeight: "bold", marginBottom: "2px" }}>{title}</div>
      <div style={{ fontSize: "0.75em", opacity: 0.6, marginBottom: "8px" }}>{subtitle}</div>
      <div style={{ fontSize: "0.8em", opacity: 0.85, lineHeight: 1.6 }}>
        <div>Modified {relativeTime(modified ?? 0)}</div>
        <div>
          {files ?? 0} file{files === 1 ? "" : "s"} · {humanSize(size ?? 0)}
        </div>
        {isNewer && <div style={{ color: "#4c9e57", marginTop: "4px" }}>Most recent</div>}
      </div>
      <DialogButton style={{ marginTop: "10px" }} onClick={onPick}>
        Use this save
      </DialogButton>
    </div>
  );
}

/**
 * The Steam Cloud conflict dialog, rebuilt for local sync: show the version on
 * every device, mark the newest one, and make the user pick. Nothing is written
 * on any of them until they do.
 */
export function ConflictModal({ results, localName, onResolve, closeModal }: Props) {
  const rivals = results.filter((r) => r.needs_user_choice && !r.ok);
  // Devices with the same version share a card.
  const versions = new Map<string, SyncResult[]>();
  for (const rival of rivals) {
    const digest = rival.remote_digest ?? "";
    versions.set(digest, [...(versions.get(digest) ?? []), rival]);
  }
  const [first] = rivals;
  const latest = Math.max(first.local_newest ?? 0, ...rivals.map((r) => r.remote_newest ?? 0));

  const choose = (choice: "local" | "remote", deviceId = "") => {
    onResolve(choice, deviceId);
    closeModal?.();
  };

  return (
    <ConfirmModal
      strTitle={`Save conflict: ${first.app_name ?? first.game_key}`}
      strCancelButtonText="Decide later"
      bAlertDialog
      onCancel={() => closeModal?.()}
      closeModal={closeModal}
    >
      <div style={{ marginBottom: "12px", opacity: 0.85 }}>
        These devices have different versions and none continues the others. Nothing has
        been changed yet. The one you choose goes to every device; the rest are backed up
        first, so this can be undone.
      </div>
      <Focusable style={{ display: "flex", flexWrap: "wrap", gap: "12px" }}>
        <Side
          title={localName}
          subtitle="This device"
          files={first.local_files}
          size={first.local_size}
          modified={first.local_newest}
          isNewer={first.local_newest === latest}
          onPick={() => choose("local")}
        />
        {[...versions.values()].map((group) => (
          <Side
            key={group[0].peer_id}
            title={group.map((r) => r.peer_name).join(", ")}
            subtitle="Other device"
            files={group[0].remote_files}
            size={group[0].remote_size}
            modified={group[0].remote_newest}
            isNewer={group[0].remote_newest === latest}
            onPick={() => choose("remote", group[0].peer_id)}
          />
        ))}
      </Focusable>
    </ConfirmModal>
  );
}
