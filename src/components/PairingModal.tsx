import { ModalRoot } from "@decky/ui";
import { useEffect, useState } from "react";
import { cancelPairing, getStatus } from "../api";

interface Props {
  code: string;
  seconds: number;
  /** The devices paired before, to notice the new one. */
  paired: string[];
  closeModal?: () => void;
}

/** Shows the code to add this device with on a storage. */
export function PairingModal({ code, seconds, paired, closeModal }: Props) {
  const [remaining, setRemaining] = useState(seconds);

  useEffect(() => {
    const end = Date.now() + seconds * 1000;
    const timer = setInterval(async () => {
      const left = Math.max(0, Math.round((end - Date.now()) / 1000));
      setRemaining(left);
      const status = await getStatus().catch(() => null);
      const done = status?.ok && status.peers.some((peer) => !paired.includes(peer.device_id));
      if (done || left === 0) {
        clearInterval(timer);
        closeModal?.();
      }
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  return (
    <ModalRoot
      closeModal={() => {
        void cancelPairing();
        closeModal?.();
      }}
    >
      <div style={{ textAlign: "center", padding: "8px 0" }}>
        <div style={{ fontSize: "1.1em", fontWeight: "bold", marginBottom: "6px" }}>
          Pair with a storage
        </div>
        <div style={{ opacity: 0.75, marginBottom: "18px" }}>
          On the computer with the storage, run this command:
        </div>
        <div
          style={{
            fontSize: "1.6em",
            fontWeight: "bold",
            fontFamily: "monospace",
            padding: "14px",
            background: "rgba(255,255,255,0.07)",
            borderRadius: "8px",
            marginBottom: "14px",
          }}
        >
          LANSaveSync-storage pair {code}
        </div>
        <div style={{ opacity: 0.6, fontSize: "0.85em" }}>Expires in {remaining}s</div>
      </div>
    </ModalRoot>
  );
}
