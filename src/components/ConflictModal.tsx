import { ConfirmModal, DialogButton, Focusable } from "@decky/ui";
import { humanSize, relativeTime } from "../format";
import type { SyncStatus } from "../types";

interface Props {
  status: SyncStatus;
  peerName: string;
  localName: string;
  onResolve: (choice: "local" | "remote") => void;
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
        flex: 1,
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
 * The Steam Cloud conflict dialog, rebuilt for local sync: show both saves side
 * by side, mark the newer one, and make the user pick. Nothing is written until
 * they do.
 */
export function ConflictModal({
  status,
  peerName,
  localName,
  onResolve,
  closeModal,
}: Props) {
  const choose = (choice: "local" | "remote") => {
    onResolve(choice);
    closeModal?.();
  };

  return (
    <ConfirmModal
      strTitle={`Save conflict: ${status.app_name ?? status.game_key}`}
      strCancelButtonText="Decide later"
      bAlertDialog
      onCancel={() => closeModal?.()}
      closeModal={closeModal}
    >
      <div style={{ marginBottom: "12px", opacity: 0.85 }}>
        Both devices changed this save since they last synced. Choose which one to
        keep — the other is backed up first, so this can be undone.
      </div>
      <Focusable style={{ display: "flex", gap: "12px" }}>
        <Side
          title={localName}
          subtitle="This device"
          files={status.local_files}
          size={status.local_size}
          modified={status.local_newest}
          isNewer={status.newer_side === "local"}
          onPick={() => choose("local")}
        />
        <Side
          title={peerName}
          subtitle="Other device"
          files={status.remote_files}
          size={status.remote_size}
          modified={status.remote_newest}
          isNewer={status.newer_side === "remote"}
          onPick={() => choose("remote")}
        />
      </Focusable>
    </ConfirmModal>
  );
}
