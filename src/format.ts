/** Small presentation helpers shared across the panel. */

import type { SyncResult, SyncState, SyncStatus } from "./types";

export function humanSize(bytes: number): string {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(1)} ${units[unit]}`;
}

export function relativeTime(epochSeconds: number): string {
  if (!epochSeconds) return "never";
  const seconds = Math.floor(Date.now() / 1000 - epochSeconds);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  const days = Math.floor(seconds / 86400);
  if (days < 30) return `${days}d ago`;
  return new Date(epochSeconds * 1000).toLocaleDateString();
}

interface StateStyle {
  label: string;
  color: string;
}

/** Colours follow Steam Cloud's vocabulary: green settled, amber needs a choice. */
export function describeState(state: SyncState): StateStyle {
  switch (state) {
    case "in_sync":
      return { label: "Up to date", color: "#4c9e57" };
    case "upload":
    case "local_only":
      return { label: "Ready to upload", color: "#4a9ad4" };
    case "download":
    case "remote_only":
      return { label: "Ready to download", color: "#4a9ad4" };
    case "conflict":
      return { label: "Conflict", color: "#d9a441" };
    case "empty":
      return { label: "No save data", color: "#7d8590" };
    case "remote_missing":
      return { label: "Not on other device", color: "#7d8590" };
    case "unavailable":
      return { label: "No save folder found", color: "#7d8590" };
    case "open":
      return { label: "Game open", color: "#7d8590" };
    case "offline":
      return { label: "Offline", color: "#7d8590" };
    default:
      return { label: "Error", color: "#c75450" };
  }
}

// What to show first when devices differ: whatever needs the user, then work to
// do, then settled. A device without the game does not matter if others have it.
const STATE_ORDER: SyncState[] = [
  "open", "conflict", "error", "upload", "local_only", "download", "remote_only",
  "in_sync", "unavailable", "empty", "remote_missing", "offline",
];

function statusStyle(status: SyncStatus): StateStyle {
  return status.remote_disabled
    ? { label: "Off on other device", color: "#7d8590" }
    : describeState(status.state);
}

/** One label and explanation for a game, from its status with each device. */
export function summarise(statuses: SyncStatus[]): (StateStyle & { reason: string }) | null {
  const first = [...statuses].sort(
    (a, b) => STATE_ORDER.indexOf(a.state) - STATE_ORDER.indexOf(b.state),
  )[0];
  if (!first) return null;
  const has = (...states: SyncState[]) => statuses.some((s) => states.includes(s.state));
  const both = has("upload", "local_only") && has("download", "remote_only");
  const style =
    both && first.state !== "open" && first.state !== "conflict" && first.state !== "error"
      ? { label: "Ready to sync", color: "#4a9ad4" }
      : statusStyle(first);
  return {
    ...style,
    reason:
      statuses.length === 1 || first.state === "open"
        ? first.reason
        : statuses.map((s) => `${s.peer_name}: ${statusStyle(s).label.toLowerCase()}`).join(" · "),
  };
}

/** What syncing one game with every device did, in a line. */
export function describeResults(results: SyncResult[]): string {
  const names = (list: SyncResult[]) => list.map((r) => r.peer_name).join(", ");
  const up = results.filter((r) => r.action === "upload");
  const down = results.filter((r) => r.action === "download");
  const offline = results.filter((r) => r.state === "offline");
  const parts: string[] = [];
  if (down.length) parts.push(`Downloaded from ${names(down)}`);
  if (up.length) parts.push(`Uploaded to ${names(up)}`);
  for (const r of results) {
    if (r.state === "error") parts.push(`Failed with ${r.peer_name}: ${r.reason}`);
  }
  if (!parts.length) {
    // "Nothing to do" and "nothing found anywhere" are very different
    // outcomes; reporting both as success hides a broken save path.
    const settled = results.filter((r) => r.state === "in_sync");
    const other = results.find((r) => r.state !== "offline" && r.state !== "in_sync");
    if (settled.length) parts.push(`Already up to date on ${names(settled)}`);
    else if (other) {
      parts.push(other.state === "empty" ? "No save data found on any device" : other.reason);
    }
  }
  if (offline.length) parts.push(`Offline: ${names(offline)}`);
  return parts.join(". ");
}

export function confidenceLabel(source: string, confidence: number): string {
  if (source === "manual") return "Folder set by you";
  if (source === "db") return "From the save database";
  if (source === "wiki") return "Looked up on PCGamingWiki";
  if (confidence >= 0.75) return "Auto-detected";
  return "Auto-detected (best guess)";
}
