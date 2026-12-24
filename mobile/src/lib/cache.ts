// Cache patch helpers for the moment right after a write succeeds.
//
// The server has already committed the change when onSuccess runs; what the
// user is waiting for is the SCREEN. Refetching to re-prove the write leaves
// a dismissed row sitting there — and every refetch on a phone is a radio
// round trip. So the rule is: patch the cached shape first, then invalidate
// only the keys the write could really have moved. These are the shared
// one-liners for that; mirrors webapp/src/api/cache.ts.
import { useMutation, type QueryClient, type QueryKey } from "@tanstack/react-query";
import type { Client, Me, SettingsView } from "./api";
import { emailWithdrawnSentence, saveWholeLists, SettingsMovedError,
         smsPauseSentence } from "./pure";

/** Shallow-merge `partial` into a cached object (no-op if nothing cached). */
export function patchQuery<T extends object>(
  qc: QueryClient, key: QueryKey, partial: { [K in keyof T]?: T[K] },
): void {
  // `{ [K in keyof T]?: T[K] }` rather than Partial<T>: when T is inferred
  // from a query's `data` TanStack wraps it in NoInfer, and Partial of that
  // does not spread back into T under TS 6.
  qc.setQueryData<T>(key, (old) => old && ({ ...old, ...partial } as T));
}

/** Same, applied to EVERY cached query under a prefix — for screens that
 *  don't know the exact params a list was fetched with (every cached
 *  ["transactions", params] page, ["business", year, limit], …). */
export function patchQueries<T extends object>(
  qc: QueryClient, prefix: QueryKey, fn: (old: T) => T,
): void {
  qc.setQueriesData<T>({ queryKey: prefix }, (old) => old && fn(old));
}

/** Patch the rows of a list field inside a cached object that satisfy
 *  `pred`. `{alerts: [...]}`, `{bills: [...]}`, `{rows: [...]}` — the field
 *  name is the argument, so one helper fits every list screen. */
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
 *  so every card bound to ["settings"] flips at once — instead of a Switch
 *  springing back until a refetch lands. Also refreshes the two other keys
 *  that are really GET /api/settings under another name. The caller still
 *  decides which OTHER keys (today, calendar, …) the change can have moved. */
/** The one queue settings saves that write the whole stored view back go
 *  through, so their replies land in the order they were sent and the last
 *  one to land holds every change before it. Mirrors the web's. */
export const SETTINGS_SAVES = { id: "settings-email" };

/** The keys a one-tap save may carry: single values, never a whole-list
 *  setting, so the save needs no basis (saveWholeLists) and the queue
 *  below cannot carry one around it. */
export type OneTapSetting = Partial<Record<
  "theme" | "today_view" | "home_web" | "home_mobile", string>>;

/** A one-tap settings save (the Today face, a theme chip, the home page)
 *  sent through SETTINGS_SAVES. Sent on its own, each tap is a request of
 *  its own, and two taps a moment apart can commit in either order,
 *  storing the older choice while the screen shows the newer; in the queue
 *  the later tap is the later commit and the later reply. */
export function useQueuedSettingsSave(
  qc: QueryClient, client: Client | null | undefined,
): (body: OneTapSetting) => Promise<SettingsView> {
  return useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: (body: OneTapSetting) =>
      saveSettings(qc, client!, body),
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
 *  (pure saveWholeLists). Mirrors the web's. */
export function saveSettings(
  qc: QueryClient, client: Client, body: Record<string, unknown>,
  basis?: SettingsView | null,
): Promise<SettingsView> {
  // the view this edit was made against, taken before anything can move it
  const was = basis ?? qc.getQueryData<SettingsView>(["settings"]);
  // a read already in flight answers from before the write; cancelled
  // before the save is sent, it cannot land after the saved copy and put
  // old values back, and a read another change starts later still lands
  return qc.cancelQueries({ queryKey: ["settings"] })
    .then(() => saveWholeLists(body, was, client.settingsSave,
                               client.settingsFull))
    .then((v) => {
      // the reply's list_versions ride along: the next save is based on it
      seedSettings(qc, v);
      if (movesAiRoute(body)) invalidateAiRoute(qc);
      return v;
    }, (e) => {
      // moved twice: what is stored now goes on screen at once
      if (e instanceof SettingsMovedError && e.latest)
        seedSettings(qc, e.latest as SettingsView);
      // the cancelled read must still happen when the save does not
      void qc.invalidateQueries({ queryKey: ["settings"] });
      throw e;
    });
}

/** Put a freshly returned settings view into every cache key that reads
 *  GET /api/settings. */
export function seedSettings(qc: QueryClient, v: SettingsView): void {
  // every reader of GET /api/settings (the schedule, the theme peek, the
  // accounts editor's two fields) is a `select` over this one key
  qc.setQueryData<SettingsView>(["settings"], v);
}

/** Reflect a fit-hint dismiss/restore in the cached settings. The server
 *  stores the dismissal under settings.dismissed_hints (api.py's
 *  /bills/hint), and Budget's "N hints dismissed" tweak line reads its
 *  key count (budget.tsx) — so a dismiss/restore on Bills or Bill
 *  history must be visible there without a refetch. Health dismissals
 *  live server-side under a separate key the app never reads, so only
 *  the "fit" target touches settings. */
export function patchDismissedHint(
  qc: QueryClient, payee: string, dismissed: boolean,
): void {
  qc.setQueryData<SettingsView>(["settings"], (old) => {
    if (!old) return old;
    const hints = { ...(old.dismissed_hints ?? {}) };
    if (dismissed) hints[payee] = true;
    else delete hints[payee];
    return { ...old, dismissed_hints: hints };
  });
}

/** Every entity-scoped query a business write can move. Named, so a write
 *  refreshes this list instead of the whole cache: a bare invalidateQueries()
 *  also refetched Today, every transactions page and the accounts tab
 *  behind a single tap. */
export const bizKeys = (id: string): QueryKey[] => [
  ["biztxns", id], ["pnl", id], ["balancesheet", id], ["esttax", id],
  ["biz-suggestions", id], ["vendors", id]];

/** Every figure a cost's bucket, line or interest part is in, beside the
 *  transactions list itself: the profit and loss, the review queue, the
 *  estimate, and the capital account with the two places that print it.
 *  The web's costFiguresMoved is the same list. */
export const costFigureKeys = (id: string): QueryKey[] => [
  ["pnl", id], ["biz-suggestions", id], ["esttax", id],
  ["balancesheet", id], ["equity", id], ["entity", id]];

/** The personal side of the same move: business money leaving (or
 *  rejoining) the personal budget changes the verdict, the ledger, the
 *  reports and the month/year lenses — and top holdings, which leaves a
 *  business account's positions out unless combined view is on. */
export const personalKeys: QueryKey[] =
  [["today"], ["transactions"], ["report"], ["lens"], ["holdings"]];

// resolves when every key's active queries have refetched — PullRefresh
// keeps its spinner up on exactly that promise
export const invalidateAll = (qc: QueryClient, keys: QueryKey[]): Promise<void> =>
  Promise.all(keys.map((k) => qc.invalidateQueries({ queryKey: k,
    // the two tabs' heavy queries catch up when shown (lib/focus.ts);
    // a business write must not refetch a frozen ledger page
    ...(k[0] === "today" || k[0] === "transactions"
        ? { refetchType: "none" as const } : {}) })))
    .then(() => undefined);

/** A password, login-address or second-factor change pauses the
 *  household's text number until a fresh code is typed back. Returns the
 *  sentence to add to the change's message, and refetches the notify
 *  status so the SMS card shows the pause rather than a stale "verified".
 *  Mirrors smsPauseNote in webapp/src/api/cache.ts. */
export function smsPauseNote(
  qc: QueryClient, r: {
    sms_number_needs_verify?: boolean;
    email_change_withdrawn?: string | null } | null | undefined,
): string {
  const note = smsPauseSentence(r);
  if (note) qc.invalidateQueries({ queryKey: ["notify-status"] });
  // and a waiting sign-in email change ended with it: the email card drops
  // its pending line, and the message says the mailed link is dead
  const ended = emailWithdrawnSentence(r);
  if (ended) patchQuery<Me>(qc, ["me"], { pending_email: null,
                                          pending_email_expires_at: null });
  return note + ended;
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
