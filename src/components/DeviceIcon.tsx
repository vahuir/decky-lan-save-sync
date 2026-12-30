/** What a device is, at a glance. The PC interface has the same icons in index.html. */

import { FaApple, FaDesktop, FaWindows } from "react-icons/fa";
import { FaHardDrive } from "react-icons/fa6";

function Handheld() {
  return (
    <svg viewBox="0 0 512 512" width="1em" height="1em" fill="currentColor" fillRule="evenodd">
      <path d="M88 88H424a88 88 0 0 1 88 88V336a88 88 0 0 1-88 88H88a88 88 0 0 1-88-88V176a88 88 0 0 1 88-88ZM124 140V372H388V140ZM62 164a34 34 0 1 0 0 68a34 34 0 1 0 0-68ZM450 164a34 34 0 1 0 0 68a34 34 0 1 0 0-68ZM34 284H90V340H34ZM422 284H478V340H422Z" />
    </svg>
  );
}

export function DeviceIcon({ platform, kind }: { platform: string; kind?: string }) {
  if (kind === "storage") return <FaHardDrive />;
  // Older versions do not say what they are, but only the plugin runs on Linux.
  if (kind === "handheld" || (!kind && platform === "linux")) return <Handheld />;
  if (platform === "windows") return <FaWindows />;
  if (platform === "mac") return <FaApple />;
  return <FaDesktop />;
}

const PLATFORMS: Record<string, string> = { windows: "Windows", mac: "Mac", linux: "Linux" };

export function deviceType(platform: string, kind?: string): string {
  if (kind === "storage") return "Storage";
  if (kind === "handheld") return "Handheld";
  return PLATFORMS[platform] ?? platform;
}
