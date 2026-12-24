// The one way an owner's theme pick reaches the household.
//
// A pick is saved from three places: the Theme card, the setup wizard, and
// the launch-time settle of a pick made before this phone knew whose it
// was. All three go through here, so every one of them patches the cached
// settings first (the launch-time reconcile reads that cache, and would
// otherwise write the old theme back over the pick) and is sent through
// the settings queue (two picks a moment apart commit in the order they
// were made, whichever screen made them).
import { useCallback } from "react";
import type { QueryClient } from "@tanstack/react-query";

import { ApiError, type Client, type SettingsView } from "./api";
import { patchQuery, useQueuedSettingsSave } from "./cache";
import { rearmPendingTheme } from "./settings-pure";
import { getThemeMode, setThemePendingPick, themePendingPick,
         type ThemeMode } from "./theme";

// The pick that has already gone back to waiting once after a failed
// save. It waits again one time, not for ever; a save that lands, or a
// different pick, clears it.
let waitedTwice: ThemeMode | null = null;

// Which sign-in a save was made under. A sign-out clears the waiting pick;
// a save still in flight from before it must not put the pick back for
// whoever signs in next.
let signInEpoch = 0;

/** Called when the sign-in on this phone ends: a save already in flight
 *  no longer belongs to anyone, so its failure re-arms nothing. */
export function forgetWaitingThemeSave() {
  signInEpoch += 1;
  waitedTwice = null;
}

// Statuses that mean the server could not answer for the pick just now
// (the proxy while the app restarts, the app shedding load), not that it
// refused it: like no answer at all, the pick gets its second chance.
const TRY_AGAIN = new Set([502, 503, 504]);

/** Saves a theme as the household's. `waited` marks a pick that had been
 *  waiting for the role: if its save fails it waits again, so an owner's
 *  pick made offline is not dropped — unless they have picked again since,
 *  in which case the older one is let go. It waits again once, and only
 *  when the save never reached an answer (or met a restarting server): a
 *  refusal is final. */
export function useHouseholdThemeSave(
  qc: QueryClient, client: Client | null | undefined,
): (mode: ThemeMode, o?: { waited?: boolean }) => void {
  const saveQueued = useQueuedSettingsSave(qc, client);
  return useCallback((mode, o) => {
    if (waitedTwice !== mode) waitedTwice = null;
    const signIn = signInEpoch;
    patchQuery<SettingsView>(qc, ["settings"], { theme: mode });
    saveQueued({ theme: mode }).then(() => {
      if (waitedTwice === mode) waitedTwice = null;
    }, (e: unknown) => {
      // signed out since: what this save was for has already been cleared
      if (signIn !== signInEpoch) return;
      // a newer pick owns the cache and the queue now: this failure is
      // about a choice the person has already replaced
      if (getThemeMode() !== mode) return;
      const refused = e instanceof ApiError
        && !TRY_AGAIN.has(e.status);
      if (o?.waited
          && rearmPendingTheme(mode, themePendingPick(), getThemeMode(),
                               refused, waitedTwice === mode)) {
        waitedTwice = mode;
        setThemePendingPick(mode);
      }
      void qc.invalidateQueries({ queryKey: ["settings"] });
    });
  }, [qc, saveQueued]);
}
