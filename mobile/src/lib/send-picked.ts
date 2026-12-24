// Sending a photo or PDF the picker copied into the app's cache. A camera
// shot exists nowhere else, so it is deleted only once the server stored it
// or named a fault of the file itself (too large, not an image). Any other answer offers the same file again. The copy may show a check's full account
// number, so it lives only as long as that offer: it is deleted once it is
// sent, declined, refused for good, or the session ends (sign-out sweeps
// the folder too). What a closed app was still sending is written down
// before the send (unsent.ts), and the next launch offers it.
//
// The alert and the delete are passed in, so the logic tests drive this.
import { whenOpen } from "./lock-gate.ts";
import { failureStatus } from "./pure.ts";

/** The app's own refusal of a file, before it is sent. */
export class FileRefused extends Error {}

/** What the server answers about the file or the charge it is for. */
const ABOUT_THE_FILE = new Set([400, 404, 413, 415, 422]);

/** The transaction a photo was for is off the ledger. Nothing is wrong with
 *  the photo: it can still be kept as a receipt with no transaction. A
 *  server older than the mark is known by its words. */
export function chargeGone(e: unknown): boolean {
  const status = failureStatus(e);
  if (status !== 400 && status !== 404) return false;
  const body = (e as { body?: { error?: unknown; detail?: unknown } }).body;
  return body?.error === "no_transaction"
    || body?.detail === "no such transaction";
}

/** Could the same file go through later? Yes unless the answer says it
 *  never can: a 401 (the session is over and its files go with it), or a
 *  refusal of the file itself in the server's own words. A status alone is
 *  not its word (a proxy's page carries one too), and full storage is a
 *  413 the person can make room for. */
export function canSendAgain(e: unknown): boolean {
  if (e instanceof FileRefused) return false;
  const status = failureStatus(e);
  if (status === 401) return false;
  if (status === null || !ABOUT_THE_FILE.has(status)) return true;
  if (chargeGone(e)) return true;
  const body = (e as { body?: unknown }).body;
  return !body || typeof body !== "object"
    || (body as { error?: unknown }).error === "storage_full";
}

const told = new WeakSet<object>();
/** The person has read this failure already ("Try again" declined, or the
 *  photo said not to be kept): saying it a second time adds nothing. */
export const alreadyTold = (e: unknown): boolean =>
  typeof e === "object" && e !== null && told.has(e);

export interface PickedDoors {
  /** Written before the first send, so a closed app can offer the file at
   *  its next launch. */
  note: () => Promise<void>;
  /** Show the failure; true for "Try again", false for "Discard", null when
   *  the question went away unanswered. */
  ask: (e: unknown) => Promise<boolean | null>;
  /** The session ended (401): say that the photo was not kept. */
  lost: (e: unknown) => void;
  discard: () => Promise<void>;
  signal: AbortSignal | undefined;
}

/** Run `send` until it succeeds, cannot, or the person declines; the
 *  picker's copy is then gone. Nobody declined when the question went away
 *  unanswered: the copy and its note stay for the next launch. */
export async function sendPicked<T>(send: () => Promise<T>,
                                    { note, ask, lost, discard, signal }: PickedDoors):
    Promise<T> {
  const ended = new Promise<false>((res) => {
    if (signal?.aborted) res(false);
    signal?.addEventListener("abort", () => res(false), { once: true });
  });
  let keep = false;
  try {
    await note();
    if (signal?.aborted) throw new Error("you were signed out");
    for (;;) {
      try {
        return await send();
      } catch (e) {
        if (failureStatus(e) === 401) { told.add(e as object); lost(e); }
        if (!canSendAgain(e)) throw e;
        // asked, and sent again, only while the app is open: an alert is
        // drawn above the lock screen, and there is no client behind it
        await whenOpen(signal);
        if (signal?.aborted) throw e;
        const again = await Promise.race([ask(e), ended]);
        if (again === null && !signal?.aborted) { keep = true; throw e; }
        if (!again) { told.add(e as object); throw e; }
        await whenOpen(signal);
        if (signal?.aborted) throw e;
      }
    }
  } finally {
    if (!keep) await discard();
  }
}
