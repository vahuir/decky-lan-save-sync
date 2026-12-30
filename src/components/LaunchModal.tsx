/** Shown between pressing Play and the game starting, while its save arrives. */

import { toaster } from "@decky/api";
import { ConfirmModal, showModal } from "@decky/ui";
import { useEffect, useRef, useState } from "react";
import { onGameEvent, prepareLaunch } from "../api";
import type { LaunchState, Result, SteamGame } from "../types";

/** Whether to start without asking. Trouble that costs no progress only gets a notice. */
function canStart(res: Result<LaunchState>): boolean {
  if (res.ok && res.state !== "ready" && res.state !== "error") return false;
  const trouble = res.ok ? res.state === "error" && res.reason : res.error;
  if (trouble) toaster.toast({ title: "Could not sync before the game", body: trouble });
  return true;
}

/** Most syncs finish sooner, and need no window at all. */
const QUIET_TIME = 500;

function explain(state: LaunchState): string {
  const other = state.devices || "another device";
  switch (state.state) {
    case "conflict":
      return (
        `This device and ${other} have different saves, and none continues the other. ` +
        "If you play now, you continue from the one on this device. To choose first, " +
        "cancel and open LAN Save Sync."
      );
    case "open":
      return (
        `${state.reason} If you play here too, you may end up with two different saves.`
      );
    default: {
      const when = state.newest ? ` (${new Date(state.newest * 1000).toLocaleString()})` : "";
      return (
        `There is a save on ${other}${when} that this device does not have, and it could not ` +
        `be fetched. ${state.reason} If you play now, you continue from the save on this ` +
        "device, and may end up with two different ones."
      );
    }
  }
}

function LaunchModal({
  game,
  work,
  onChoice,
  closeModal,
}: {
  game: SteamGame;
  work: Promise<Result<LaunchState>>;
  onChoice: (play: boolean) => void;
  closeModal?: () => void;
}) {
  const [problem, setProblem] = useState("");
  const answered = useRef(false);

  const answer = (play: boolean) => {
    if (answered.current) return;
    answered.current = true;
    closeModal?.();
    onChoice(play);
  };

  useEffect(() => {
    work.then(
      (res) => {
        if (answered.current) return;
        if (canStart(res)) answer(true);
        else if (res.ok) setProblem(explain(res));
      },
      () => answer(true),
    );
  }, []);

  const play = async () => {
    if (answered.current) return;
    answered.current = true; // Before waiting: closing the window also answers.
    // Keeps a save that is still on its way from landing under the open game.
    if (!problem) await onGameEvent(game.name, true, game.steam_app_id).catch(() => undefined);
    closeModal?.();
    onChoice(true);
  };

  return (
    <ConfirmModal
      strTitle={game.name}
      strDescription={problem || "Getting your newest save…"}
      strOKButtonText={problem ? "Play anyway" : "Play without waiting"}
      strCancelButtonText="Cancel"
      onOK={() => void play()}
      onCancel={() => answer(false)}
      closeModal={() => answer(false)}
    />
  );
}

/** Bring a game's save up to date. False if the user would rather not play now. */
export async function syncBeforeLaunch(game: SteamGame): Promise<boolean> {
  const work = prepareLaunch(game.name, game.steam_app_id);
  const quick = await Promise.race([
    work,
    new Promise<undefined>((resolve) => setTimeout(() => resolve(undefined), QUIET_TIME)),
  ]);
  if (quick && canStart(quick)) return true;
  return new Promise((resolve) => {
    showModal(<LaunchModal game={game} work={work} onChoice={resolve} />);
  });
}
