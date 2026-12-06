// What happens to a write (a TanStack mutation) across the biometric lock
// and a relaunch. React-free, so the logic tests drive it against a real
// QueryClient.
//
// The app registers no mutation defaults, so a write read back from disk
// has no function to run. A save queued behind another in a scope (the
// settings queue) would come back pending at the head of that queue, and
// every later save in it would wait behind a save that can never run —
// toggles that move and never commit — until a focus event made it fail.
import { type QueryClient } from "@tanstack/react-query";

/** The persister's mutation filter: no write is ever put in the disk copy
 *  (TanStack's default keeps every paused one, which includes a save
 *  waiting its turn in a queue). */
export const persistedWrites = {
  shouldDehydrateMutation: (): boolean => false,
};

/** After a restore: drop any pending write that came back without a
 *  function — a copy an older build wrote to disk. A write still on its
 *  way in this process keeps its function and is left alone. */
export function dropRestoredWrites(qc: QueryClient): void {
  const cache = qc.getMutationCache();
  for (const m of cache.getAll())
    if (m.state.status === "pending" && !m.options.mutationFn) cache.remove(m);
}

/** The lock drops every read from memory but keeps the writes still on
 *  their way: a save in flight or queued behind one keeps its place, so
 *  it commits or fails on the screen that sent it (the screens stay
 *  mounted under the gate). Clearing the queue would leave a queued save
 *  waiting for a turn that never comes, with its switch showing a value
 *  the server never stored. Settled writes go. */
export function clearForLock(qc: QueryClient): void {
  qc.getQueryCache().clear();
  const cache = qc.getMutationCache();
  for (const m of cache.getAll())
    if (m.state.status !== "pending") cache.remove(m);
}
