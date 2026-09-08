/** Small presentation helpers shared across the panel. */

import type { SyncState } from "./types";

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
    default:
      return { label: "Error", color: "#c75450" };
  }
}

export function confidenceLabel(source: string, confidence: number): string {
  if (source === "manual") return "Folder set by you";
  if (source === "db") return "From the save database";
  if (source === "wiki") return "Looked up on PCGamingWiki";
  if (confidence >= 0.75) return "Auto-detected";
  return "Auto-detected (best guess)";
}
