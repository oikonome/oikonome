// Business-page rules and wizard routing, kept free of React so the same
// rules can be exercised by a plain-node test. The phone carries an
// identical copy in mobile/src/lib/pure.ts, and the mobile pure-logic suite
// runs both copies over the same cases — the two clients must never open
// the wizard on a different business. The page's figures (this month's
// profit, the cash in the business, the tax set-aside) are the server's.

import { parseMoneyDraft } from "./moneymath.ts";

/** An account's balance belongs in a money aggregate.
 *
 *  Two kinds of row carry a balance that is not money to add up:
 *  - the backup side of a linked pair — one real account fed by two
 *    sources, which the server's own sums count once;
 *  - a hidden account. Hiding a manual or imported account keeps its last
 *    balance (there is no feed to restore it on unhide), so a screen that
 *    sums balances itself would still count money the owner switched off. */
export const countsInTotals = (a: {
  link?: { primary: boolean } | null; user_removed_at?: string | null }) =>
  (!a.link || a.link.primary) && !a.user_removed_at;

/** Which existing business a guided-setup run continues.
 *
 *  The caller's choice when it names one that is still active; otherwise
 *  the oldest active business, so a bare "Business wizard" never offers to
 *  create a second one next to a business that exists. An archived business
 *  is closed and read-only, so it is never continued — with nothing active
 *  the run starts fresh. */
export function bizSetupEntity<E extends { id: string; status?: string | null }>(
  entities: readonly E[], wanted?: string | null,
): E | undefined {
  const active = entities.filter((e) => e.status === "active");
  return (wanted ? active.find((e) => e.id === wanted) : undefined)
    ?? active[0];
}

/** The step the business wizard opens at.
 *
 *  With a business in hand: its accounts step, the first one that needs
 *  the entity. Without one: the first question, whatever the step marks
 *  say. The marks are household-wide and outlive the business they were
 *  written for (a deleted one, or another business altogether), and every
 *  step after the questions writes against the entity — opened with none,
 *  the accounts step would "assign" accounts back to personal and report
 *  success. Nor can a run resume between the two questions: their answers
 *  live in the screen until the entity is created at the end of the second,
 *  so reopening there would ask for dates with the name already gone. */
export function bizWizardEntryStep(
  steps: readonly { key: string }[], hasEntity: boolean,
): number {
  return hasEntity ? steps.findIndex((s) => s.key === "accounts") : 0;
}

/** The tax years the year-end package and the 1099 list offer, newest
 *  first: this year back to the year the business was formed or started,
 *  whichever is earlier (pre-opening costs sit in the formation year), at
 *  most six; three when neither date is known, the same reach as the
 *  P&L's own year list. */
export function bizTaxYears(
  today: Date, formed: string | null | undefined,
  started: string | null | undefined,
): number[] {
  const now = today.getFullYear();
  const known = [formed, started]
    .map((d) => Number((d || "").slice(0, 4)))
    .filter((y) => y > 1900 && y <= now);
  const oldest = known.length ? Math.max(Math.min(...known), now - 5)
    : now - 2;
  const out: number[] = [];
  for (let y = now; y >= oldest; y--) out.push(y);
  return out;
}

/** The year a tax control opens on. From January through April last
 *  year's return is the one being filed (the accountant's package, the
 *  1099-NEC due January 31), so it opens on last year when the business
 *  had one; otherwise on this year. */
export function bizDefaultTaxYear(
  today: Date, years: readonly number[],
): number {
  const now = today.getFullYear();
  return today.getMonth() <= 3 && years.includes(now - 1) ? now - 1 : now;
}

/** The bucket a business cost shows on the Books control: the one the
 *  server's P&L counts it in (a cost dated before the business started is
 *  start-up there), else the stored class. A control that showed
 *  "Operating" for a start-up cost could not send Operating: the choice
 *  would already be selected. */
export function bizShownBucket(
  t: { bucket: string | null; effective_bucket?: string | null },
): string {
  return t.effective_bucket ?? t.bucket ?? "";
}

/** Whether a Books row's bucket is the books' default rather than a
 *  choice: a cost the server marks undecided (the rows the Overview
 *  counts as unclassified) with no class stored. An older server sends
 *  no mark, and the bucket reads as before. */
export function bizUnchosen(
  t: { bucket: string | null; undecided?: boolean },
): boolean {
  return !!t.undecided && !t.bucket;
}

/** Whether a Books row still needs a Schedule C line: a cost given an
 *  operating bucket and no line. The server keeps such a row in review,
 *  and the Books tab is where it was bucketed, so the line is offered
 *  there too. Start-up and organizational costs are capitalized, not
 *  filed on a line, and a row with no class at all is the review
 *  queue's. */
export function bizNeedsLine(
  t: { amount: number; bucket: string | null; sched_c_line: string | null },
): boolean {
  return t.amount > 0 && t.bucket === "operating" && !t.sched_c_line;
}

/** What a Books row says about a loan payment's split, or null for a row
 *  that is not one: counted whole ("includes principal"), or the two parts
 *  the server sends once the interest was entered. `fmt` prints an amount
 *  with its cents. An older server sends none of it, and nothing is said. */
export function bizLoanWords(
  t: { includes_principal?: boolean; cost_amount?: number | null;
       principal_amount?: number | null },
  fmt: (v: number) => string,
): string | null {
  if (t.includes_principal) return "includes principal";
  if (t.principal_amount == null || t.cost_amount == null) return null;
  return `${fmt(t.cost_amount)} interest, ${fmt(t.principal_amount)} principal`;
}

/** The lines under the Overview's figures while one of them counts loan
 *  payments whole: the server's sentence for each (principal_note), named
 *  by the figure it is about; the year's profit and the tax estimate say
 *  it once when they say the same. */
export function bizPrincipalLines(
  pnl: { principal_note?: string | null;
         this_month?: { principal_note?: string | null } | null } | undefined,
  est: { principal_note?: string | null } | undefined,
): string[] {
  const year = pnl?.principal_note, month = pnl?.this_month?.principal_note;
  const tax = est?.principal_note;
  const same = !!year && year === tax;
  return [
    year && `${same ? "Profit this year and estimated tax"
      : "Profit this year"}: ${year}`,
    month && `Profit this month: ${month}`,
    tax && !same && `Estimated tax: ${tax}`,
  ].filter((x): x is string => !!x);
}

/** A typed number for a field that is not money (a rate, a floor area, an
 *  ownership share, miles). Blank is null, the field cleared. Its
 *  separators are read as an amount's are (parseMoneyDraft): "6,5" is
 *  6.5 and "1,200" is 1200; after a lone zero nothing is grouped, so
 *  "0,125" is an eighth. Anything else that is not a plain number ("22%",
 *  "6 5") is undefined, refused: sent as Number() it would be NaN, which
 *  JSON writes as null, and the server takes null as "clear" and wipes
 *  the stored value. */
export function numberDraft(v: string): number | null | undefined {
  const t = (v ?? "").trim();
  if (!t) return null;
  if (/[$\s]/.test(t)) return undefined;
  const plain = /^-?0,\d+$/.test(t) ? t.replace(",", ".") : t;
  return parseMoneyDraft(plain) ?? undefined;
}

/** A typed percent, the one reading every percent box uses: numberDraft's,
 *  with an optional "%" after it, except that a lone comma is always the
 *  decimal mark: no rate runs to thousands, so "6,125" is 6.125. Blank is
 *  null, unreadable is undefined. */
export function percentDraft(v: string): number | null | undefined {
  const t = (v ?? "").trim();
  if (t === "%") return undefined;
  const n = t.replace(/%$/, "").trim();
  return numberDraft(/^-?\d*,\d+$/.test(n) ? n.replace(",", ".") : n);
}

/** A typed percent as a save sends it: blank is null (back to the
 *  default); text that is not a percent throws, naming `what`. */
export function savedPercent(text: string, what: string): number | null {
  const n = percentDraft(text);
  if (n === undefined)
    throw new Error(`${what}: "${text.trim()}" is not a percent — `
                    + "type it like 6.5.");
  return n;
}

/** The number fields a save sends: only those whose text differs from
 *  what the form was loaded with, so saving one field never writes back
 *  a stale copy of another that changed elsewhere since. Throws, naming
 *  the field, when its text is not a number (see numberDraft). */
export function numberFieldsPatch(
  fields: Record<string, { draft: string; loaded: string; label: string;
                           percent?: boolean }>,
): Record<string, number | null> {
  const out: Record<string, number | null> = {};
  for (const [key, f] of Object.entries(fields)) {
    if (f.draft.trim() === f.loaded.trim()) continue;
    const n = f.percent ? percentDraft(f.draft) : numberDraft(f.draft);
    if (n === undefined) throw new Error(`The ${f.label} is not a number`);
    out[key] = n;
  }
  return out;
}

/** The text fields a save sends: only those that differ from what the
 *  form was opened with, so a form left open never undoes a change made to
 *  another field elsewhere since. A field emptied is sent as null. */
export function changedText(
  draft: Record<string, string>, loaded: Record<string, string>,
): Record<string, string | null> {
  const out: Record<string, string | null> = {};
  for (const [key, v] of Object.entries(draft))
    if (v.trim() !== (loaded[key] ?? "").trim()) out[key] = v.trim() || null;
  return out;
}

/** What a member save sends: only the fields that differ from what the
 *  edit was opened with, so a rename never puts back a share or a "this is
 *  us" mark changed elsewhere since. A cleared share is sent as null.
 *  Throws the sentence to show when the name is blank or the share is not
 *  a number. */
export function memberPatch(
  draft: { name: string; pct: string; manager: boolean; household: boolean },
  loaded: { name: string; pct: string; manager: boolean; household: boolean },
): { member_name?: string; ownership_pct?: number | null;
     is_manager?: boolean; is_household?: boolean } {
  const share = percentDraft(draft.pct);
  if (share === undefined)
    throw new Error("The ownership share is not a number");
  if (!draft.name.trim()) throw new Error("A member needs a name");
  return {
    ...(draft.name.trim() !== loaded.name.trim()
      ? { member_name: draft.name.trim() } : {}),
    ...(draft.pct.trim() !== loaded.pct.trim()
      ? { ownership_pct: share } : {}),
    ...(draft.manager !== loaded.manager
      ? { is_manager: draft.manager } : {}),
    ...(draft.household !== loaded.household
      ? { is_household: draft.household } : {}),
  };
}

/** The accounts guided setup may offer a business: its own and the
 *  unassigned ones. One that belongs to another business is left out,
 *  because assigning it would take all its transactions from there. */
export function bizSetupAccounts<A extends { entity_id?: string | null }>(
  accounts: readonly A[], entityId: string | null,
): A[] {
  return accounts.filter((a) => !a.entity_id || a.entity_id === entityId);
}

/** Whether a refused member edit or removal means the server has no such
 *  door (an older server): an unknown path answers the framework's bare
 *  "Not Found", a known path asked with another method 405. A 404 that
 *  names the member is the member already gone, not a missing door. */
export function bizMemberDoorMissing(
  status: number | null | undefined, detail: string | null | undefined,
): boolean {
  return status === 405
    || (status === 404 && (detail ?? "").trim() === "Not Found");
}

/** The words of the question a business asks when a movement recorded by
 *  hand and an owner transfer of the same amount a few days apart are
 *  taken to be the same money (the server decides the pair). `covers`:
 *  the transfer has nothing recorded, asked on the transfer's row;
 *  `repeats`: the transfer was already recorded (as `recordedKind`),
 *  asked on the hand record's row. Dates are YYYY-MM-DD; when the two
 *  fall in different years the question names both and says which year
 *  the money counts in — the hand record's, before and after the answer.
 *  The phone and the browser say exactly the same. */
export function bizPairingQuestion(p: {
  state: "covers" | "repeats"; kind: string; amount: number;
  handDate: string; bankDate: string | null;
  recordedKind?: string | null;
}): string {
  const md = (d: string) => `${d.slice(5, 7)}/${d.slice(8, 10)}`;
  // the server's amount carries at most two decimals: its cents, exactly
  const cents = Number((Math.abs(p.amount) * 100).toFixed(0));
  const amt = "$" + (cents % 100 === 0
    ? (cents / 100).toLocaleString("en-US")
    : (cents / 100).toLocaleString("en-US",
        { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const bank = p.bankDate ?? "";
  const handY = p.handDate.slice(0, 4);
  const bankY = bank.slice(0, 4);
  const year = bank && bankY !== handY
    ? ` The bank dated it ${md(bank)}, ${bankY < handY ? "last" : "next"}`
      + ` year: it counts in ${handY}, the year of ${md(p.handDate)}.`
    : "";
  if (p.state === "covers")
    return `Is this the ${p.kind} of ${amt} recorded for `
      + `${md(p.handDate)}?${year}`;
  return `Counted once: the transfer of ${bank ? md(bank) : "that day"} `
    + `was also recorded as a ${amt} ${p.recordedKind ?? p.kind}.${year}`
    + " Same money?";
}

/** The two answers' labels, in the order they are shown. When the
 *  transfer's record is the person's own earlier answer, "same" removes
 *  the row it is asked on rather than keeping it. */
export function bizPairingAnswers(state: "covers" | "repeats",
                                  recordConfirmed = false): [string, string] {
  return state === "covers"
    ? ["Yes, same money", "No, other money"]
    : recordConfirmed
    ? ["Same — remove this one", "No, other money"]
    : ["Same — keep this one", "No, other money"];
}

/** What sits beside the capital figure while pairs wait: "· 1 question",
 *  "· 2 questions"; nothing when none do (or an older server sent no
 *  count). */
export function bizQuestionsNote(n: number | null | undefined): string {
  if (!n || n <= 0) return "";
  return `· ${n} question${n === 1 ? "" : "s"}`;
}
