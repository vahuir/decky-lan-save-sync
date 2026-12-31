import {
  ButtonItem,
  ConfirmModal,
  Field,
  PanelSection,
  PanelSectionRow,
  showModal,
} from "@decky/ui";
import { useState } from "react";
import { answerPairing, refreshPeers, requestPairing, startPairing, unpair } from "../api";
import { relativeTime } from "../format";
import type { DiscoveredPeer, Match, Peer, Status } from "../types";
import { DeviceIcon, deviceType } from "./DeviceIcon";
import { PairingModal } from "./PairingModal";

interface Props {
  status: Status;
  onChanged: () => void;
  toast: (title: string, body: string) => void;
}

/** The number both devices show. Different ones mean that someone is in between. */
function MatchRequest({ match, onChanged, toast }: { match: Match } & Omit<Props, "status">) {
  const [busy, setBusy] = useState(false);
  const answer = async (accept: boolean) => {
    setBusy(true);
    const res = await answerPairing(accept);
    setBusy(false);
    if (!res.ok) toast("Pairing failed", res.error);
    onChanged();
  };

  return (
    <PanelSection title={`Pair with ${match.device_name}`}>
      <PanelSectionRow>
        <div style={{ textAlign: "center" }}>
          <div style={{ fontSize: "2em", fontWeight: "bold", letterSpacing: "0.1em" }}>
            {`${match.number.slice(0, 3)} ${match.number.slice(3)}`}
          </div>
          <div style={{ fontSize: "0.8em", opacity: 0.8 }}>
            {match.accepted_here
              ? `Now accept it on ${match.device_name}.`
              : `Accept only if ${match.device_name} is yours and shows this same number.`}
          </div>
        </div>
      </PanelSectionRow>
      {!match.accepted_here && (
        <>
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={busy} onClick={() => void answer(true)}>
              It is the same: accept
            </ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={busy} onClick={() => void answer(false)}>
              Decline
            </ButtonItem>
          </PanelSectionRow>
        </>
      )}
    </PanelSection>
  );
}

export function DeviceSection({
  status,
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
        paired={status.peers.map((peer) => peer.device_id)}
      />,
    );
    onChanged();
  };

  const pair = async (device: DiscoveredPeer) => {
    if (device.kind === "storage") return showCode();
    const res = await requestPairing(device.address, device.port);
    if (!res.ok) toast("Pairing failed", res.error);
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
      {status.match?.state === "waiting" && (
        <MatchRequest match={status.match} onChanged={onChanged} toast={toast} />
      )}

      <PanelSection title="Devices">
        {paired.length === 0 && (
          <PanelSectionRow>
            <div style={{ fontSize: "0.8em", opacity: 0.7 }}>
              No paired devices yet. Install LAN Save Sync on your PC or Mac, or run the
              storage, on this same network. Then pair them below.
            </div>
          </PanelSectionRow>
        )}

        {paired.map((peer) => {
          const live = status.discovered.find((d) => d.device_id === peer.device_id);
          const online = Boolean(live);
          return (
            <PanelSectionRow key={peer.device_id}>
              <Field
                label={peer.name}
                icon={<DeviceIcon platform={peer.platform} kind={peer.kind} />}
                description={
                  online
                    ? `Online · ${live?.address}`
                    : `Offline · last seen ${relativeTime(peer.last_seen)}`
                }
                onOptionsActionDescription="Unpair"
                onOptionsButton={() => confirmUnpair(peer)}
                bottomSeparator="thick"
                highlightOnFocus
                focusable
              >
                <div
                  style={{
                    fontSize: "0.75em",
                    color: online ? "#4c9e57" : "#7d8590",
                  }}
                >
                  {online ? "Online" : "Offline"}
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
              icon={<DeviceIcon platform={device.platform} kind={device.kind} />}
              description={`${device.address}:${device.port} · ${deviceType(device.platform, device.kind)}`}
              onClick={() => void pair(device)}
            >
              {device.device_name}
            </ButtonItem>
          </PanelSectionRow>
        ))}

        <PanelSectionRow>
          <ButtonItem layout="below" onClick={showCode}>
            Show a code for a storage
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
