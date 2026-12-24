// Cache patch helpers for the moment right after a write succeeds.
//
// The server has already committed the change when onSuccess runs; what the
// user is waiting for is the SCREEN. Refetching to re-prove the write leaves
// a dismissed row sitting there — and on pages that mount one query per row,
// or invalidate a wide prefix, it sits there behind a dozen requests. So the
// rule is: patch the cached shape first, then invalidate only the keys the
// write could really have moved. These are the shared one-liners for that.
import { useMutation, type QueryClient, type QueryKey } from "@tanstack/react-query";
import { api, type Settings } from "./client";
import { saveWholeLists, SettingsMovedError } from "../moneymath";

/** Shallow-merge `partial` into a cached object (no-op if nothing cached). */
export function patchQuery<T extends object>(
  qc: QueryClient, key: QueryKey, partial: { [K in keyof T]?: T[K] },
): void {
  // `{ [K in keyof T]?: T[K] }` rather than Partial<T>: when T is inferred
  // from a query's `data` TanStack wraps it in NoInfer, and Partial of that
  // does not spread back into T under TS 6.
  qc.setQueryData<T>(key, (old) => old && ({ ...old, ...partial } as T));
}

/** Same, applied to EVERY cached query under a prefix — for components
 *  that don't know the exact params their list was fetched with
 *  (TxnTable inside Transactions, BillsHistory, …). */
export function patchQueries<T extends object>(
  qc: QueryClient, prefix: QueryKey, fn: (old: T) => T,
): void {
  qc.setQueriesData<T>({ queryKey: prefix }, (old) => old && fn(old));
}

/** A write that moves a transaction's category (or whether it counts at
 *  all) changes every per-category rollup: the Spending and Cash Flow
 *  reports and both lenses. Each is keyed under its own prefix, so the
 *  ledger lists refetching is not enough to move their totals. */
export function invalidateRollups(qc: QueryClient): void {
  for (const k of ["report", "lens-month", "lens-year"])
    qc.invalidateQueries({ queryKey: [k] });
}

/** Patch the rows of a list field inside a cached object that satisfy
 *  `pred`. `{alerts: [...]}`, `{bills: [...]}`, `{rows: [...]}` — the field
 *  name is the argument, so one helper fits every list page. */
export function patchList<T extends object, R>(
  qc: QueryClient, key: QueryKey, field: keyof T,
  pred: (row: R) => boolean, patch: Partial<R> | ((row: R) => R),
): void {
  qc.setQueryData<T>(key, (old) => {
    if (!old) return old;
    const rows = (old[field] as unknown as R[] | undefined);
    if (!Array.isArray(rows)) return old;
    return {
      ...old,
      [field]: rows.map((r) => !pred(r) ? r
        : typeof patch === "function" ? (patch as (row: R) => R)(r)
        : { ...r, ...patch }),
    };
  });
}

/** Drop the rows of a list field that satisfy `pred`. */
export function removeFromList<T extends object, R>(
  qc: QueryClient, key: QueryKey, field: keyof T, pred: (row: R) => boolean,
): void {
  qc.setQueryData<T>(key, (old) => {
    if (!old) return old;
    const rows = (old[field] as unknown as R[] | undefined);
    if (!Array.isArray(rows)) return old;
    return { ...old, [field]: rows.filter((r) => !pred(r)) };
  });
}

/** Save settings and seed the cache with the full view the server returns,
 *  so every card bound to ["settings"] flips at once — instead of the
 *  toggle snapping back until a refetch lands. The caller still decides
 *  which OTHER keys (today, calendar, …) the change can have moved. */
/** The one queue settings saves that write the whole stored view back go
 *  through, so their replies land in the order they were sent and the last
 *  one to land holds every change before it. */
export const SETTINGS_SAVES = { id: "settings-email" };

/** The keys a one-tap save may carry: single values, never a whole-list
 *  setting, so the save needs no basis (saveWholeLists) and the queue
 *  below cannot carry one around it. */
export type OneTapSetting = Partial<Record<
  "theme" | "today_view" | "home_web" | "home_mobile", string>>;

/** A one-tap settings save (the Today face, the theme, the home page)
 *  sent through SETTINGS_SAVES. Sent on its own, each tap is a request of
 *  its own, and two taps a moment apart can commit in either order,
 *  storing the older choice while the screen shows the newer; in the queue
 *  the later tap is the later commit and the later reply. */
export function useQueuedSettingsSave(
  qc: QueryClient,
): (body: OneTapSetting) => Promise<Settings> {
  return useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: (body: OneTapSetting) => saveSettings(qc, body),
  }).mutateAsync;
}

/** Where the assistant and the other AI tasks send their data is read from
 *  ["assistant-status"], and every "nothing leaves the box" line reads that
 *  key. Anything that can move an AI route — an AI-settings save, a
 *  restored config, an outbound pause or its resume — refetches it, so the
 *  line never vouches for a route that was just changed. */
export function invalidateAiRoute(qc: QueryClient): void {
  void qc.invalidateQueries({ queryKey: ["assistant-status"] });
}

/** A restore replaces the whole household — the ledger, settings, goals,
 *  bills, scenarios, the mail relay and the AI routes — so when it
 *  finishes every cached read is from before it. Reads no screen is
 *  showing are dropped (on the phone that also keeps them out of the next
 *  disk copy), and everything on screen refetches, the AI-route line
 *  among them, so "nothing leaves the box" never vouches for a route the
 *  archive just changed. Called when the restore job settles, not when it
 *  starts: until then the server still holds the old data. */
export function invalidateAfterRestore(qc: QueryClient): void {
  qc.removeQueries({ predicate: (q) => q.getObserversCount() === 0 });
  void qc.invalidateQueries();
  invalidateAiRoute(qc);
}

/** An AI-settings key in a settings body (llm_backends, llm_roles, …). */
const movesAiRoute = (body: Record<string, unknown>): boolean =>
  Object.keys(body).some((k) => k.startsWith("llm_"));

/** `basis` is the settings view the body was built from — the fresh read
 *  a list editor merged onto; left out, the cached view. A body carrying
 *  a whole-list setting names that view's list versions, so a list
 *  another device saved since is re-merged rather than erased
 *  (moneymath saveWholeLists). */
export function saveSettings(
  qc: QueryClient, body: Record<string, unknown>, basis?: Settings | null,
): Promise<Settings> {
  // the view this edit was made against, taken before anything can move it
  const was = basis ?? qc.getQueryData<Settings>(["settings"]);
  // a read already in flight answers from before the write; cancelled
  // before the save is sent, it cannot land after the saved copy and put
  // old values back, and a read another change starts later still lands
  return qc.cancelQueries({ queryKey: ["settings"] })
    .then(() => saveWholeLists(body, was, api.settingsSave, api.settings))
    .then((v) => {
      // the reply's list_versions ride along: the next save is based on it
      qc.setQueryData<Settings>(["settings"], v);
      if (movesAiRoute(body)) invalidateAiRoute(qc);
      return v;
    }, (e) => {
      // moved twice: what is stored now goes on screen at once
      if (e instanceof SettingsMovedError && e.latest)
        qc.setQueryData<Settings>(["settings"], e.latest as Settings);
      // the cancelled read must still happen when the save does not
      void qc.invalidateQueries({ queryKey: ["settings"] });
      throw e;
    });
}

/** A password, login-address or second-factor change pauses the
 *  household's text number until a fresh code sent to it is typed back, so
 *  a phone someone else verified stops getting the summaries. The reply
 *  says when that happened; the owner hears it in the same sentence as the
 *  rest of the change, and the notify card refetches so it shows the pause
 *  instead of a stale "verified". Empty when nothing was paused. */
export function smsPauseNote(
  qc: QueryClient, r: {
    sms_number_needs_verify?: boolean;
    email_change_withdrawn?: string | null } | null | undefined,
): string {
  const ended = emailWithdrawnNote(qc, r);
  if (!r?.sms_number_needs_verify) return ended;
  qc.invalidateQueries({ queryKey: ["notify"] });
  return " Texts to the household's number are paused until you confirm "
    + "it again (Settings → Notifications → Text messages)." + ended;
}

/** The same change also ends a sign-in email change still waiting for its
 *  new mailbox — even one the person asked for a minute ago, when the app
 *  then demanded the second factor. The mailed link is dead, so the
 *  message says to ask again, and the email card drops its pending line. */
function emailWithdrawnNote(
  qc: QueryClient, r: { email_change_withdrawn?: string | null }
    | null | undefined,
): string {
  if (!r?.email_change_withdrawn) return "";
  qc.invalidateQueries({ queryKey: ["me"] });
  return ` The sign-in email change to ${r.email_change_withdrawn} was `
    + "withdrawn, so the link mailed there no longer works. Ask for it "
    + "again in Settings.";
}

/** A credential rotation (password, login address, a first second factor)
 *  also ends every support-access grant this person made and can pause
 *  outbound mail to the household's extra recipients and the webhooks —
 *  all shown on the Settings screens, so all are refetched with the lists it empties. */
export function invalidateAfterRotation(qc: QueryClient): void {
  // a rotation can pause the household's own AI endpoint
  invalidateAiRoute(qc);
  qc.invalidateQueries({ queryKey: ["support-access"] });
  qc.invalidateQueries({ queryKey: ["settings"] });
  qc.invalidateQueries({ queryKey: ["webhooks"] });
}
