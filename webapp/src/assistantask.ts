// The rules of asking the assistant that the web and the phone share, kept
// equal in webapp/src/assistantask.ts and mobile/src/lib/assistant-ask.ts
// (the logic tests compare them and run both).
import { failureStatus, noAnswer } from "./moneymath.ts";

// ---- how long a question may be ----

/** The longest question the server takes (assistant.QUESTION_MAX). */
export const QUESTION_MAX = 1000;

/** Why this question cannot be sent yet, or null when it can: the server
 *  refuses a longer one whole, because the part it would have to drop is
 *  often the question itself. Counted as the server counts, by character. */
export function tooLong(question: string): string | null {
  const n = [...question.trim()].length;
  return n <= QUESTION_MAX ? null
    : `${n.toLocaleString("en-US")} characters. The assistant takes up to `
      + `${QUESTION_MAX.toLocaleString("en-US")}, so shorten it to send.`;
}

// ---- an answer that did not come back on the ask ----
// One ask holds one request for as long as the model takes. A proxy in
// front can give up first, or the connection drop, while the server goes
// on, finishes and keeps the answer in the log. The screen then watches
// the log for it instead of calling the question failed.

/** The longest an ask can run on the server (five model calls of 150
 *  seconds) and a minute over: past this no answer is coming. */
export const ANSWER_WAIT_MS = 13.5 * 60_000;
/** How often the log is read again while an answer is looked for. */
export const ANSWER_POLL_MS = 10_000;
/** A failure this soon is the server being away, not slow: the question
 *  is said to have failed at once, and the log is watched all the same. */
const SLOW_MS = 15_000;
/** How far this device's clock may be ahead of the server's. */
const CLOCK_MS = 10 * 60_000;

export const STILL_WORKING =
  "No answer yet, but the server may still be working on it. It will "
  + "appear here when it is done.";

/** `after` and `until` in milliseconds; `slow` when the server was given
 *  long enough to have the question. */
export interface Watch { after: number; until: number; slow: boolean;
                         /** the first read past `until` that failed */
                         missed?: number }

/** What to look for in the log after an ask failed, or undefined when the
 *  server itself refused it and no answer is coming. `newest` is the time
 *  of the log's latest turn when the question was sent, in the server's
 *  own clock: an earlier answer to the same words is not this one. */
export function watchFor(e: unknown, sent: number, now: number,
                         newest?: string | null): Watch | undefined {
  const status = failureStatus(e);
  const away = (e as { restarting?: unknown } | null)?.restarting === true;
  const cut = status === 408 || status === 504
    || (status !== null && status >= 520 && status <= 527);
  if (!noAnswer(e) && !away && !cut) return undefined;
  return { after: Math.max(Date.parse(newest ?? "") || 0, sent - CLOCK_MS),
           until: sent + ANSWER_WAIT_MS,
           // a proxy's 502 or 503 is the app gone, and its answer with it
           slow: now - sent >= SLOW_MS && status !== 502 && status !== 503 };
}

interface Turn { id: string; asked_at: string; question: string;
                 asked_by: string; thread_id?: string | null }

/** The log's turn that answers a watched question, once it is there: the
 *  same words from the same person (`me`, the signed-in address), kept
 *  since, in the conversation it was asked in (or opening one of its own).
 *  Another member may well ask the same thing. */
export function answerFor<T extends Turn>(
    p: { q: string; thread: string | null; watch?: Watch },
    turns: T[], me: string | undefined): T | undefined {
  const w = p.watch;
  // the log spells its asker trimmed and in small letters
  const by = me?.trim().toLowerCase();
  if (!w || !by) return undefined;
  return turns.find((t) => t.question.trim() === p.q
    && t.asked_by.toLowerCase() === by
    && Date.parse(t.asked_at) > w.after
    && (t.thread_id ?? t.id) === (p.thread ?? t.id));
}

/** The questions once the log has been read, the read begun at `readAt`:
 *  a wait that had run out by then and whose answer the log does not carry
 *  is dropped, so its failure is shown. Never on the clock alone: a device
 *  that slept through the wait has an answer to find first. The same array
 *  when none ends. */
export function endWatches<T extends { q: string; thread: string | null;
                                       watch?: Watch }>(
    rows: T[], turns: Turn[], me: string | undefined, readAt: number): T[] {
  // whose answer to look for is not known yet: nothing can be ruled out
  if (!me) return rows;
  const over = (p: T) => !!p.watch && readAt >= p.watch.until
    && !answerFor(p, turns, me);
  return rows.some(over)
    ? rows.map((p) => over(p) ? { ...p, watch: undefined } : p) : rows;
}

/** How long reads past the wait may fail before it ends regardless. */
const MISSED_MS = 60_000;

/** The questions when the log could not be read (`e`, or null while a read
 *  is still hanging). A server that keeps no log ends every wait at once.
 *  Otherwise one ends a minute after its first failed read past `until`:
 *  not at the first, which on a device just woken is only its connection
 *  coming back. The same array when nothing changes. */
export function missedRead<T extends { watch?: Watch }>(rows: T[], e: unknown,
                                                        now: number): T[] {
  const none = failureStatus(e) === 404;
  const next = rows.map((p) => {
    const w = p.watch;
    if (!w || (!none && now < w.until)) return p;
    if (none || (w.missed !== undefined && now - w.missed >= MISSED_MS))
      return { ...p, watch: undefined };
    return w.missed === undefined ? { ...p, watch: { ...w, missed: now } } : p;
  });
  return next.some((p, i) => p !== rows[i]) ? next : rows;
}

// ---- the questions themselves ----
// Kept outside the screen: leaving it does not stop the request, and
// whoever comes back finds the question as it stands. In memory only, and
// dropped at sign-out.

/** A question in flight, one whose answer is looked for in the log, or one
 *  that failed. `key` is when it was sent; `by` is who sent it (askerOf); `thread` is the conversation it
 *  continues, null for a new one; `note` says why it is no longer the
 *  follow-up it was asked as; `newest` is the log's latest turn when it
 *  was sent. */
export interface Ask { key: number; by: string; q: string; thread: string | null;
                       err?: string; note?: string; newest?: string;
                       watch?: Watch }

let asks: Ask[] = [];
const heard = new Set<() => void>();

export const asksNow = (): Ask[] => asks;

export function setAsks(change: (rows: Ask[]) => Ask[]): void {
  const next = change(asks);
  if (next === asks) return;
  asks = next;
  for (const f of [...heard]) f();
}

export function onAsks(f: () => void): () => void {
  heard.add(f);
  return () => { heard.delete(f); };
}

/** Who is asking: this login in this household, or undefined while that is
 *  not known. Another person can sign in without this app hearing of it (a
 *  second browser tab), so every question says whose it is. */
export function askerOf(me: { tenant_id: string; email: string }
                          | null | undefined): string | undefined {
  return me ? `${me.tenant_id} ${me.email.trim().toLowerCase()}` : undefined;
}

/** The questions this person asked, and nobody else's. */
export const asksOf = (rows: Ask[], who: string | undefined): Ask[] =>
  rows.filter((p) => p.by === who);

/** Someone else's are dropped once it is known who is here. */
export function keepAsksOf(who: string | undefined): void {
  if (who) setAsks((rows) =>
    rows.every((p) => p.by === who) ? rows : asksOf(rows, who));
}

/** Signed out: they were this person's. */
export function forgetAsks(): void {
  setAsks(() => []);
}
