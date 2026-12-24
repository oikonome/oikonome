// A link into the Transactions tab (a Today label, an account's rows, a
// Spending figure) is a question asked once. The tab stays mounted and
// keeps its route params, so a second tap on the same link brings the same
// values and would look like nothing happened, while the person has since
// cleared the chip or changed the month. The screen therefore copies a
// link's params into its filters and marks the route as taken: the next
// link replaces the params whole, mark included, and is a new question
// whatever it asks.

export const LEDGER_LINK_PARAMS = [
  "acct", "cat", "bucket", "y", "m", "date_from", "date_to", "as_of",
  "counted", "q", "spend", "merchant", "side"] as const;

type Raw = string | string[] | undefined;
export type LedgerLink =
  Partial<Record<(typeof LEDGER_LINK_PARAMS)[number] | "taken", Raw>>;

/** The question the route holds, as one string; null when the screen has
 *  already taken it. */
export function ledgerLinkKey(params: LedgerLink): string | null {
  if (params.taken) return null;
  return LEDGER_LINK_PARAMS
    .map((k) => (params[k] ? String(params[k]) : "")).join("|");
}

/** What the screen sets on its route once it has copied a link's params. */
export function takenLedgerLink(): Record<string, string | undefined> {
  const out: Record<string, string | undefined> = { taken: "1" };
  for (const k of LEDGER_LINK_PARAMS) out[k] = undefined;
  return out;
}
