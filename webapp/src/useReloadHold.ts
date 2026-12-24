// A panel showing a secret once calls useReloadHold (or renders ReloadHold
// where the secret is one branch of a larger card): the app's own reload
// after a server restart waits until the panel is gone.
import { useEffect, useSyncExternalStore } from "react";

import { holdReload, onReloadHold, reloadHeld } from "./reloadHold";

/** Holds the reload for as long as the calling component is mounted. */
export function useReloadHold(): void {
  useEffect(() => holdReload(), []);
}

export function ReloadHold(): null {
  useReloadHold();
  return null;
}

/** Whether a reload is held, live, for the shell that would do it. */
export function useReloadHeld(): boolean {
  return useSyncExternalStore(onReloadHold, reloadHeld, reloadHeld);
}
