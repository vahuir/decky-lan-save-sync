import { ModalRoot } from "@decky/ui";
import { useEffect, useState } from "react";
import { cancelPairing, getStatus } from "../api";

interface Props {
  code: string;
  seconds: number;
  port: number;
  closeModal?: () => void;
}

/** Shows the code the other device has to enter. */
export function PairingModal({ code, seconds, port, closeModal }: Props) {
  const [remaining, setRemaining] = useState(seconds);
  const [address, setAddress] = useState("");

  useEffect(() => {
    getStatus()
      .then((status) => {
        if (!status.ok) return;
        const self = status.discovered.find((d) => d.device_id === status.device_id);
        setAddress(self?.address ?? "");
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const timer = setInterval(() => {
      setRemaining((value) => {
        if (value <= 1) {
          clearInterval(timer);
          closeModal?.();
          return 0;
        }
        return value - 1;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [closeModal]);

  return (
    <ModalRoot
      closeModal={() => {
        void cancelPairing();
        closeModal?.();
      }}
    >
      <div style={{ textAlign: "center", padding: "8px 0" }}>
        <div style={{ fontSize: "1.1em", fontWeight: "bold", marginBottom: "6px" }}>
          Pair another device
        </div>
        <div style={{ opacity: 0.75, marginBottom: "18px" }}>
          Open LAN Save Sync on the other device, choose this one, and enter this code.
        </div>
        <div
          style={{
            fontSize: "2.6em",
            fontWeight: "bold",
            letterSpacing: "0.35em",
            fontFamily: "monospace",
            padding: "14px",
            background: "rgba(255,255,255,0.07)",
            borderRadius: "8px",
            marginBottom: "14px",
          }}
        >
          {code}
        </div>
        <div style={{ opacity: 0.6, fontSize: "0.85em" }}>
          Expires in {remaining}s
          {address ? ` · this device is ${address}:${port}` : ""}
        </div>
      </div>
    </ModalRoot>
  );
}
