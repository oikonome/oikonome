// Joining the assistant log's pages. Page 1 is a live read; older pages
// are read once, each from the cursor the last one ended at. The phone's
// copy is in mobile/src/lib/answer-pure.ts; the logic tests run both.

interface LoggedTurn { id: string; asked_at: string; thread_id?: string | null }

/** The turns a fresh read of the first page no longer reaches: new
 *  questions push its oldest rows off its end, and the older pages were
 *  read from a cursor behind them, so without this each question asked
 *  loses one kept turn from the list. A row the page still spans but does
 *  not carry was removed, and one in `dropped` (threads removed here) was
 *  too. Null when the two reads share no row: whatever lies between them
 *  was never read, so the older pages are read again from this one. */
export function fellOffPage<T extends LoggedTurn>(
    was: { turns: T[] } | undefined, now: { turns: T[]; more: boolean },
    dropped: ReadonlySet<string>): T[] | null {
  const last = now.turns[now.turns.length - 1];
  if (!was || was.turns.length === 0 || !now.more || !last) return [];
  const here = new Set(now.turns.map((t) => t.id));
  if (!was.turns.some((t) => here.has(t.id))) return null;
  // the log's order: newest first, the id breaking a tie
  return was.turns.filter((t) => !here.has(t.id)
    && (t.asked_at < last.asked_at
        || (t.asked_at === last.asked_at && t.id < last.id))
    && !dropped.has(t.thread_id ?? t.id));
}
