import {
  ButtonItem,
  ConfirmModal,
  Field,
  PanelSection,
  PanelSectionRow,
  showModal,
  TextField,
} from "@decky/ui";
import { useState } from "react";
import { FaDesktop, FaLaptop } from "react-icons/fa";
import { pairWith, refreshPeers, startPairing, unpair } from "../api";
import { relativeTime } from "../format";
import type { DiscoveredPeer, Peer, Status } from "../types";
import { PairingModal } from "./PairingModal";

interface Props {
  status: Status;
  activePeerId: string;
  onSelectPeer: (deviceId: string) => void;
  onChanged: () => void;
  toast: (title: string, body: string) => void;
}

function platformIcon(platform: string) {
  return platform === "windows" ? <FaDesktop /> : <FaLaptop />;
}

/** Enter the code shown on the *other* device. */
function EnterCodeModal({
  peer,
  onDone,
  closeModal,
}: {
  peer: DiscoveredPeer;
  onDone: (ok: boolean, message: string) => void;
  closeModal?: () => void;
}) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    const res = await pairWith(peer.address, peer.port, code.trim());
    setBusy(false);
    onDone(res.ok, res.ok ? `Paired with ${peer.device_name}.` : res.error);
    closeModal?.();
  };

  return (
    <ConfirmModal
      strTitle={`Pair with ${peer.device_name}`}
      strOKButtonText={busy ? "Pairing…" : "Pair"}
      bOKDisabled={busy || code.trim().length !== 6}
      onOK={submit}
      closeModal={closeModal}
    >
      <div style={{ marginBottom: "10px", opacity: 0.8 }}>
        Enter the 6-digit code shown in Local Saves Sync on {peer.device_name}.
      </div>
      <TextField
        value={code}
        onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}
        label="Pairing code"
        mustBeNumeric
      />
    </ConfirmModal>
  );
}

export function DeviceSection({
  status,
  activePeerId,
  onSelectPeer,
  onChanged,
  toast,
}: Props) {
  const paired: Peer[] = status.peers;
  const unpaired = status.discovered.filter((device) => !device.is_paired);

  const showCode = async () => {
    const res = await startPairing();
    if (!res.ok) {
      toast("Pairing failed", res.error);
      return;
    }
    const session = res.pairing;
    if (!session) return;
    showModal(
      <PairingModal
        code={session.code}
        seconds={session.seconds_remaining}
        port={res.port}
      />,
    );
    onChanged();
  };

  const confirmUnpair = (peer: Peer) => {
    showModal(
      <ConfirmModal
        strTitle={`Unpair ${peer.name}?`}
        strDescription="Sync history for that device is cleared. Your saves are not touched."
        strOKButtonText="Unpair"
        onOK={async () => {
          const res = await unpair(peer.device_id);
          toast(res.ok ? "Unpaired" : "Could not unpair", res.ok ? peer.name : res.error);
          onChanged();
        }}
      />,
    );
  };

  return (
    <>
      <PanelSection title="Devices">
        {paired.length === 0 && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.8em", opacity: 0.7 }}>
              No paired devices yet. Install the Windows companion on your PC, put both
              on the same network, then pair them below.
            </div>
          </PanelSectionRow>
        )}

        {paired.map((peer) => {
          const live = status.discovered.find((d) => d.device_id === peer.device_id);
          const online = Boolean(live);
          const selected = peer.device_id === activePeerId;
          return (
            <PanelSectionRow key={peer.device_id}>
              <Field
                label={peer.name}
                icon={platformIcon(peer.platform)}
                description={
                  online
                    ? `Online · ${live?.address}`
                    : `Offline · last seen ${relativeTime(peer.last_seen)}`
                }
                onActivate={() => onSelectPeer(peer.device_id)}
                onOptionsActionDescription="Unpair"
                onOptionsButton={() => confirmUnpair(peer)}
                bottomSeparator="thick"
                highlightOnFocus
              >
                <div
                  style={{
                    fontSize: "0.75em",
                    color: online ? "#4c9e57" : "#7d8590",
                  }}
                >
                  {selected ? "● Selected" : online ? "Online" : "Offline"}
                </div>
              </Field>
            </PanelSectionRow>
          );
        })}
      </PanelSection>

      <PanelSection title="Pair a new device">
        {unpaired.map((device) => (
          <PanelSectionRow key={device.device_id}>
            <ButtonItem
              layout="below"
              icon={platformIcon(device.platform)}
              description={`${device.address}:${device.port} · ${device.platform}`}
              onClick={() =>
                showModal(
                  <EnterCodeModal
                    peer={device}
                    onDone={(ok, message) => {
                      toast(ok ? "Paired" : "Pairing failed", message);
                      onChanged();
                    }}
                  />,
                )
              }
            >
              {device.device_name}
            </ButtonItem>
          </PanelSectionRow>
        ))}

        <PanelSectionRow>
          <ButtonItem layout="below" onClick={showCode}>
            Show pairing code for this device
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={async () => {
              await refreshPeers();
              onChanged();
            }}
          >
            Search the network again
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </>
  );
}
