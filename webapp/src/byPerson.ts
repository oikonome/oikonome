// By person on the live day (GET /api/today/full). Today never asks for
// it; the Budget page does, while the people list says by person is
// shown, under a key of its own that the planner and goals cards on that
// page share, so the page makes one live-day request. Whether it is shown
// is read from the people list as cached, never waited for: a page asks
// plainly first and once more with by=person when the list says shown.
// Mobile twin: mobile/src/lib/people.ts.
import type { QueryClient } from "@tanstack/react-query";

export const liveDayKey = (byPerson: boolean) =>
  byPerson ? ["today", "now", "by-person"] : ["today", "now"];

/** After a write that moves whose a charge is (a charge's people, an
 *  account's person, the people list itself): every by-person figure is
 *  read again at once. Call it once the people list has been read again
 *  when the write could move whether by person is shown. */
export function byPersonChanged(qc: QueryClient) {
  qc.invalidateQueries({ queryKey: ["report"] });
  qc.invalidateQueries({ queryKey: ["today"] });
  // the ledger (each row's people, the ?person= filter), the Bills list
  // (each bill's people tag, and the list filtered by a person) and the
  // Merchants list filtered by a person
  qc.invalidateQueries({ queryKey: ["txns"] });
  qc.invalidateQueries({ queryKey: ["bills"] });
  qc.invalidateQueries({ queryKey: ["merchants"] });
}
