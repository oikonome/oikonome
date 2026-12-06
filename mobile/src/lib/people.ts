// The household's people, read once for every screen that offers them
// (Settings, the ledger's filter, a charge's editor) under one query key.
import { QueryClient, useQuery } from "@tanstack/react-query";

import { ApiError, Client, People } from "./api";
import { useSession } from "./session";

async function peopleOrNull(client: Client): Promise<People | null> {
  try { return await client.people(); } catch (e) {
    // older-server path: stands in for GET /api/people — a server
    // without the people list answers 404: no filter, no editor
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export function usePeople(enabled = true) {
  const { client } = useSession();
  return useQuery({
    queryKey: ["people"], enabled: !!client && enabled,
    queryFn: () => peopleOrNull(client!) });
}

/** By person on the live day (GET /api/today/full). The Today tab never
 *  asks for it; Budget does, while the people list says by person is
 *  shown, under a key of its own its planner and goals cards share, so the
 *  screen makes one live-day request. Shown is read from the people list
 *  as cached, never waited for: Budget asks plainly first and once more
 *  with by=person when the list says shown. The web twin:
 *  webapp/src/byPerson.ts. */
export const liveDayKey = (byPerson: boolean) =>
  byPerson ? ["today", "by-person"] : ["today"];

/** After a write that moves whose a charge is (a charge's people, an
 *  account's person, the people list itself): the reports on screen are
 *  read again, and the live day when a screen shows it (the deferred
 *  refetch every ["today"] write uses, lib/focus.ts). Call it once the
 *  people list has been read again when the write could move whether by
 *  person is shown. */
export function byPersonChanged(qc: QueryClient) {
  qc.invalidateQueries({ queryKey: ["report"], refetchType: "active" });
  qc.invalidateQueries({ queryKey: ["today"], refetchType: "none" });
  // the ledger (each row's people, the person filter), the Bills list
  // (each bill's people tag, and the list filtered by a person) and the
  // Merchants list filtered by a person
  qc.invalidateQueries({ queryKey: ["transactions"], refetchType: "none" });
  qc.invalidateQueries({ queryKey: ["bills"], refetchType: "none" });
  qc.invalidateQueries({ queryKey: ["bills", "person"], refetchType: "active" });
  qc.invalidateQueries({ queryKey: ["merchants"], refetchType: "active" });
}
