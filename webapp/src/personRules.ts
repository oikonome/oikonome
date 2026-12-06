// The store and category person rules' words and checks, with no screen
// in them (the phone twin's copy is run by its pure-logic tests). The figures
// are the server's: the client only says them, and checks a split adds to
// exactly 100 before it asks — the server refuses one that does not, and
// nothing here ever evens a split out. The phone twin:
// mobile/src/lib/person-rules.ts — same words.

/** One part as the form holds it: a person's id (or "shared") and the
 *  percent as typed. */
export type RulePart = { member: string; pct: string };

// the form's value for Shared: a person's id is never this
export const RULE_SHARED = "shared";

/** A typed percent in hundredths, or null when it is not a positive
 *  number with at most two decimals. Whole hundredths, so 33.33 + 33.33 +
 *  33.34 is exactly 100 with no float left over. */
export function pctHundredths(typed: string): number | null {
  const t = typed.trim();
  if (!/^\d+(\.\d{1,2})?$|^\.\d{1,2}$/.test(t)) return null;
  const [whole, frac = ""] = t.split(".");
  const n = Number(whole || "0") * 100 + Number((frac + "00").slice(0, 2));
  return n > 0 ? n : null;
}

/** What the typed parts add to, in percent (unreadable parts count 0). */
export function splitTotal(parts: RulePart[]): number {
  return parts.reduce((n, p) => n + (pctHundredths(p.pct) ?? 0), 0) / 100;
}

/** Why a split cannot be asked about yet, in the form's words; null when
 *  it can (two or more people, each once, each above 0 with at most two
 *  decimals, adding to exactly 100). */
export function splitProblem(parts: RulePart[]): string | null {
  if (parts.length < 2) return "A split needs two or more people.";
  const seen = new Set(parts.map((p) => p.member));
  if (seen.size !== parts.length) return "Name each person once.";
  if (parts.some((p) => pctHundredths(p.pct) === null))
    return "Each part is a percent above 0, with at most two decimals.";
  const total = parts.reduce((n, p) => n + pctHundredths(p.pct)!, 0);
  if (total !== 10000)
    return `The parts add to ${fmtPct(total / 100)} % — they must add to `
      + "exactly 100.";
  return null;
}

const fmtPct = (n: number) =>
  Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/0$/, "");

/** The parts as the door takes them: Shared is a null member. */
export function partsForServer(parts: RulePart[]) {
  return parts.map((p) => ({
    member: p.member === RULE_SHARED ? null : p.member,
    pct: (pctHundredths(p.pct) ?? 0) / 100 }));
}

/** Whose a rule's charges are, in words: "Sam", "Shared", or "60 % Alex,
 *  40 % Sam". `nameOf` names a person's id. */
export function partsWords(parts: { member?: string | null; pct: number }[],
                           nameOf: (id: string) => string): string {
  const who = (m?: string | null) => (m ? nameOf(m) : "Shared");
  if (parts.length === 1) return who(parts[0].member);
  return parts.map((p) => `${fmtPct(p.pct)} % ${who(p.member)}`).join(", ");
}

const charges = (n: number) => `${n} past charge${n === 1 ? "" : "s"}`;

/** What a change does, from the door's dry run (`would_move`) — said
 *  before it is saved. `to` is partsWords of the rule as it would stand;
 *  null when the change takes the rule away (a pause, a delete), so its
 *  charges go back to whatever decides them without it. */
export function moveWords(n: number, to: string | null): string {
  if (n <= 0) return "No past charge changes person.";
  return to === null
    ? `This moves ${charges(n)} back to what decides them without this `
      + "rule (another rule, the account's person, or Shared)."
    : `This moves ${charges(n)} to ${to}.`;
}

/** After the save, from the same count. */
export function movedWords(n: number): string {
  return n > 0 ? `Saved — ${n} charge${n === 1 ? "" : "s"} changed person.`
    : "Saved.";
}

/** A charge's shortcut: "Always Sam for Maple Fitness". */
export function alwaysWords(who: string, what: string): string {
  return `Always ${who} for ${what}`;
}

/** The rule already set for a store (by its id) or a category — a
 *  category compared as every page labels it (`label` is the client's
 *  catLabel), so its underscore and spaced spellings are one. */
export function findRule<R extends { kind: string; key: string }>(
  rules: R[], kind: "merchant" | "category", key: string,
  label: (c: string) => string): R | undefined {
  return rules.find((r) => r.kind === kind && (kind === "category"
    ? label(r.key) === label(key) : r.key === key));
}

/** The category a charge's "Always … for" shortcut names: the picked
 *  line's on a split charge; for the whole of a split charge, the one
 *  category its lines share, else none (its lines are ruled by their own
 *  categories, not the row's); else the row's. Null for no category. */
export function shortcutCategory(
  category: string | null | undefined,
  split: { category: string }[] | null | undefined,
  lines: { line: number }[] | null | undefined, line: number,
): string | null {
  const known = (c: string | null | undefined) => (c && c !== "?" ? c : null);
  if (split && split.length) {
    if (line) {
      const i = (lines ?? []).findIndex((l) => l.line === line);
      return known(i >= 0 ? split[i]?.category : null);
    }
    const all = new Set(split.map((p) => p.category));
    return all.size === 1 ? known(split[0].category) : null;
  }
  return known(category);
}

/** A shortcut opened over a rule the store or category already has. */
export function existingWords(label: string, who: string,
                              enabled: boolean): string {
  return `${label} already has a rule: ${who}${enabled ? "" : " — paused"}. `
    + `Saving replaces it${enabled ? "" : " and turns it on"}.`;
}

/** Whether a pause, resume or delete is counted by a dry run first: a
 *  rule matching no charge moves none (and its store may be gone, which
 *  the count cannot ask about); deleting a paused rule moves none. */
export function needsCount(rule: { enabled: boolean;
                                   matches_nothing?: boolean },
                           act: "pause" | "resume" | "delete"): boolean {
  if (rule.matches_nothing) return false;
  return !(act === "delete" && !rule.enabled);
}

/** A rule form's one snapshot, taken when it opens: the rule's version,
 *  whether it is on, and its people (none for an add). The dry run and
 *  the save both send it, so the count shown is for the rule the save
 *  changes; a list re-read while the form is open never swaps it. */
export type RuleSnapshot = {
  version: string | undefined; enabled: boolean;
  people: { member?: string | null; pct: number }[] | undefined };

export function ruleSnapshot(
  rule: { version?: string; enabled?: boolean;
          people?: { member?: string | null; pct: number }[] } | undefined,
  enabled: boolean): RuleSnapshot {
  return rule
    ? { version: rule.version, enabled: rule.enabled ?? enabled,
        people: rule.people }
    : { version: undefined, enabled, people: undefined };
}

/** Whether the rule is no longer the one the form opened on (changed,
 *  deleted, or — for an add — added meanwhile): the form then shows it as
 *  it is now and asks for a new Check. */
export function snapshotMoved(snap: RuleSnapshot,
                              live: { version?: string } | undefined): boolean {
  return (live?.version ?? undefined) !== snap.version;
}

/** What a dry run and its save send for the snapshot: an edit names its
 *  version, an add says it is new. */
export function snapshotSends(snap: RuleSnapshot):
    { version: string } | { new: true } {
  return snap.version ? { version: snap.version } : { new: true };
}

/** A refusal because the rule changed elsewhere (409) closes the form:
 *  its picks were made against a rule that is gone. */
export function refusalCloses(status: number | undefined): boolean {
  return status === 409;
}

// ---- whose a bill is, said from the bill --------------------------------
// A bill names no one: its payments follow their store's rule like any
// charge there. The bill's form says whose it is by saving the store rule
// of every store the bill pays (the server lists them, each with its
// rule's answer, as `person_stores`), through the same rules door. A bill
// that pays no store and counts every charge of its category (a category
// pool) names that category instead (`person_categories`): its category
// rule, through the same door.

export const BILL_PERSON_LABEL = "Whose bill is this?";
export const BILL_PERSON_NOT_SET = "not set";
// the picker's value and words while the rules do not say one thing
// (they differ, or one is paused): never a choice to save
export const BILL_PERSON_MIXED = "mixed";
export const BILL_PERSON_MIXED_WORDS = "mixed — stores differ";
export const BILL_PERSON_MIXED_CATEGORY_WORDS =
  "mixed — a category rule is paused or differs";
// the picker's value for a split by percent, and its words until the
// typed parts can be said ("60 % Avery, 40 % Blake")
export const BILL_PERSON_SPLIT = "split";
export const BILL_PERSON_SPLIT_WORDS = "Split…";
export const BILL_NO_STORE =
  "This bill has no store to name — set it from one of its payments.";

type BillRule = { id: string; version?: string; enabled: boolean;
                  matches_nothing?: boolean;
                  people: { member?: string | null; pct: number }[] };

/** One store of a bill as the server lists it. */
export type BillStore = {
  merchant_id: string; name: string; answer?: string | null;
  rule?: BillRule | null };

/** One category of a category-pool bill as the server lists it. */
export type BillCategory = {
  category: string; answer?: string | null; rule?: BillRule | null };

/** What a bill's pick names: one store (a store rule) or one category
 *  (a category rule), with the rule it has now. */
export type BillTarget = {
  kind: "merchant" | "category"; key: string; name: string;
  answer?: string | null; rule?: BillRule | null };

/** What the bill's pick names: its stores; a bill with none names the
 *  categories the server lists for it (a category pool), spelled as every
 *  page spells a category (`label` is the client's catLabel); else
 *  nothing, and the form says the bill has no store to name. */
export function billTargets(
  stores: BillStore[] | null | undefined,
  categories: BillCategory[] | null | undefined,
  label: (c: string) => string): BillTarget[] {
  if (stores && stores.length)
    return stores.map((s) => ({ kind: "merchant" as const,
      key: s.merchant_id, name: s.name, answer: s.answer, rule: s.rule }));
  return (categories ?? []).map((c) => ({ kind: "category" as const,
    key: c.category, name: label(c.category), answer: c.answer,
    rule: c.rule }));
}

/** The picker's value as the bill reads now: a person's id, "shared",
 *  "" (not set), "split" or "mixed", from the server's `person_state` and
 *  — while every rule says one split — its `person_split`. An older
 *  server without a state reads as mixed, so nothing is offered as a
 *  change the person did not make. */
export function billInitialPick(
  person: string | null | undefined, state: string | null | undefined,
  split?: { pct: number }[] | null): string {
  if (state === "unset") return "";
  if ((state === "person" || state === "shared") && person) return person;
  return state === "mixed" && split && split.length > 1
    ? BILL_PERSON_SPLIT : BILL_PERSON_MIXED;
}

/** "Phone Co", "Phone Co and Phone Co Store", "A, B and C". */
export function storeNames(stores: { name: string }[]): string {
  const n = stores.map((s) => s.name);
  return n.length <= 1 ? (n[0] ?? "")
    : `${n.slice(0, -1).join(", ")} and ${n[n.length - 1]}`;
}

/** What naming the bill reaches: every charge at its stores — or, for a
 *  bill that names its category, every charge in it, the bill's or not,
 *  below a store's own rule. */
export function billFollowsWords(
  targets: { name: string; kind?: "merchant" | "category" }[]): string {
  if (targets[0]?.kind === "category")
    return `Every charge in ${storeNames(targets)} follows — the bill's `
      + `payments and anything else in ${targets.length > 1
        ? "those categories" : "that category"}. A store with its own `
      + "rule keeps it.";
  return `Every charge at ${storeNames(targets)} follows — the bill's `
    + "payments and anything else bought there.";
}

/** The dry run's count, said before the save. */
export function billMoveWords(n: number): string {
  return `Saving this moves ${n} past charge${n === 1 ? "" : "s"}.`;
}

/** A save refused part way: the refusal, and the stores already saved
 *  before it (each call is its own save). */
export function billPartialWords(why: string, saved: string[]): string {
  // `why` is the refusal already in words (errText), never a raw failure
  return saved.length
    ? `${why} (already saved: ${storeNames(saved.map((name) => ({ name })))})`
    : why;
}

/** One call to the rules door for one of the bill's stores or
 *  categories: a set (with the listed rule's version, or new where there
 *  is none) or a removal of its rule. `count` is false where the dry run
 *  would only say 0 (a paused rule, or one matching no charge, moves
 *  nothing). */
export type BillRuleCall =
  | { act: "set"; key: string; name: string;
      body: { kind: "merchant" | "category"; key: string; enabled: true;
              people: { member: string | null; pct: number }[] }
        & ({ version: string } | { new: true }) }
  | { act: "remove"; kind: "merchant" | "category"; key: string;
      name: string; id: string; version: string;
      people: { member?: string | null; pct: number }[]; count: boolean };

/** Whether a rule's people are exactly these parts, in any order. */
export function sameShares(
  a: { member?: string | null; pct: number }[],
  b: { member?: string | null; pct: number }[]): boolean {
  const flat = (x: { member?: string | null; pct: number }[]) =>
    x.map((p) => `${p.member ?? ""}:${Math.round(p.pct * 100)}`).sort()
      .join("|");
  return flat(a) === flat(b);
}

/** The split editor's rows when it opens on a bill: the split the bill
 *  reads, else the first two live people with nothing typed — the
 *  percents are the person's to type; nothing is evened out. */
export function billSplitStart(
  split: { member?: string | null; pct: number }[] | null | undefined,
  live: { id: string }[]): RulePart[] {
  if (split && split.length > 1)
    return split.map((p) => ({ member: p.member ?? RULE_SHARED,
                               pct: String(p.pct) }));
  return [{ member: live[0]?.id ?? RULE_SHARED, pct: "" },
          { member: live[1]?.id ?? RULE_SHARED, pct: "" }];
}

/** Why a picked split cannot be counted or saved yet (splitProblem's
 *  words); null for any other pick. While it is not null the form's Save
 *  waits: a split is sent only once it adds to exactly 100. */
export function billSplitProblem(pick: string,
                                 parts: RulePart[]): string | null {
  return pick === BILL_PERSON_SPLIT ? splitProblem(parts) : null;
}

/** The calls that make every store (or category) of the bill say `pick`
 *  — a person's id, "shared", "split" (the typed `parts`, sent as typed)
 *  or "" for not set (each rule taken away). None unless the person
 *  changed the pick from what the bill reads now (`initial`,
 *  billInitialPick), none for "mixed", and none for a split that cannot
 *  be asked about yet. A store already saying it, its rule on, needs
 *  none. The form counts these when the pick changes and its Save sends
 *  exactly them, so the count shown is the save's. */
export function billRuleCalls(targets: BillTarget[], pick: string,
                              initial: string,
                              parts: RulePart[] = []): BillRuleCall[] {
  if (pick === BILL_PERSON_MIXED) return [];
  const split = pick === BILL_PERSON_SPLIT;
  if (split ? splitProblem(parts) !== null : pick === initial) return [];
  const people = split ? partsForServer(parts)
    : [{ member: pick === RULE_SHARED ? null : pick, pct: 100 }];
  const out: BillRuleCall[] = [];
  for (const s of targets) {
    const r = s.rule ?? null;
    if (!pick) {
      if (r) out.push({ act: "remove", kind: s.kind, key: s.key,
                        name: s.name, id: r.id, version: r.version ?? "",
                        people: r.people,
                        count: r.enabled && !r.matches_nothing });
      continue;
    }
    if (r && r.enabled && (split ? sameShares(r.people, people)
                                 : s.answer === pick)) continue;
    out.push({ act: "set", key: s.key, name: s.name, body: {
      kind: s.kind, key: s.key, enabled: true, people,
      ...(r?.version ? { version: r.version } : { new: true as const }) } });
  }
  return out;
}

/** The picker's choices: not set, the live people, an archived person
 *  the stores still name (as themselves), Shared, a split — in its own
 *  words once it can be said (`splitWords`), else "Split…" — and "mixed"
 *  only while the bill reads mixed (`category`: the bill names its
 *  category, not a store). */
export function billChoices(live: { id: string; name: string }[],
                            initial: string,
                            nameOf: (id: string) => string,
                            splitWords?: string | null,
                            category = false):
    { id: string; name: string }[] {
  const named = initial && initial !== RULE_SHARED
    && initial !== BILL_PERSON_MIXED && initial !== BILL_PERSON_SPLIT
    && !live.some((p) => p.id === initial);
  return [
    ...(initial === BILL_PERSON_MIXED
      ? [{ id: BILL_PERSON_MIXED, name: category
           ? BILL_PERSON_MIXED_CATEGORY_WORDS : BILL_PERSON_MIXED_WORDS }]
      : []),
    { id: "", name: BILL_PERSON_NOT_SET }, ...live,
    ...(named ? [{ id: initial, name: `${nameOf(initial)} (archived)` }] : []),
    { id: RULE_SHARED, name: "Shared" },
    { id: BILL_PERSON_SPLIT, name: splitWords || BILL_PERSON_SPLIT_WORDS }];
}

/** The split choice's words: the typed parts once they can be asked
 *  about ("60 % Avery, 40 % Blake"), else null ("Split…"). */
export function billSplitWords(parts: RulePart[],
                               nameOf: (id: string) => string): string | null {
  return splitProblem(parts) === null
    ? partsWords(partsForServer(parts), nameOf) : null;
}

// ---- the bill form's one Save --------------------------------------------
// The bill's edit form has one Save for everything on it, the person
// included. A pick is counted as soon as it is made ("Saving this moves 3
// past charges."); the Save sends the bill's own fields only when one of
// them changed — a bill save stamps the bill as edited by hand, so a
// person-only change never sends one — and then the calls that were
// counted, exactly those.

/** Under the picker while the pick's count runs. */
export const BILL_PERSON_COUNTING = "Counting…";
/** Under the picker while the bill's merchants are changed and unsaved:
 *  the stores a pick would name are the ones being changed. */
export const BILL_PERSON_AFTER_MERCHANTS =
  "Save the merchant change first; then say whose this bill is.";
/** The same while any other unsaved change moves what a pick would
 *  name: the category of a bill that names its category, whether it
 *  counts that category, or its cadence leaving or becoming an envelope. */
export const BILL_PERSON_AFTER_CHANGE =
  "Save this bill's changes first; then say whose this bill is.";

/** The bill fields that decide what a pick names, as the form holds
 *  them: the merchants it pays, its cadence (an envelope's starts
 *  "ENVELOPE"), whether it counts its whole category, and the category. */
export type BillNaming = { merchants: string[]; cadence: string;
                           matchCat: boolean; category: string };

/** What a pick would name for a bill with these fields, as one string:
 *  its merchants, and — only for a bill whose pick names no store
 *  (`hasStores` false) — the category it counts as a pool: an envelope
 *  counting its whole category, with a category. A bill with stores
 *  names them whatever its category says. */
export function billNames(f: BillNaming, hasStores: boolean): string {
  const pool = !hasStores && f.cadence.startsWith("ENVELOPE") && f.matchCat
    ? f.category.trim() : "";
  return JSON.stringify([f.merchants, pool]);
}

/** Why the picker is held at the bill as read, in words; null when it is
 *  free. One comparison: what a pick names for the bill as saved against
 *  what it would name once the form's unsaved fields are saved. While
 *  they differ, a pick would be counted and saved for a store or a
 *  category the bill is about to stop naming — the bill's fields go
 *  first in the one Save. `hasStores`: the saved bill's pick names
 *  stores. */
export function billPersonHeld(saved: BillNaming | null, form: BillNaming,
                               hasStores: boolean): string | null {
  if (!saved || billNames(saved, hasStores) === billNames(form, hasStores))
    return null;
  return JSON.stringify(saved.merchants) !== JSON.stringify(form.merchants)
    ? BILL_PERSON_AFTER_MERCHANTS : BILL_PERSON_AFTER_CHANGE;
}

/** The calls a pick's count was taken for, when they are still the calls
 *  the pick makes now: [] when the pick makes none, null while they are
 *  not counted yet (still counting, the count failed, or the pick or the
 *  stores moved since). A count is only ever used for its own calls. */
export function billCounted(calls: BillRuleCall[],
                            snap: { calls: BillRuleCall[] } | null):
    BillRuleCall[] | null {
  if (!calls.length) return [];
  return snap && JSON.stringify(snap.calls) === JSON.stringify(calls)
    ? snap.calls : null;
}

/** What the one Save does, in order: the bill's own fields (`bill`) only
 *  when one changed, then the counted rule calls (`rules`). `ready` is
 *  false when nothing changed at all, and while a changed pick is not
 *  counted yet (`counted` null): calls no one saw counted are never sent. */
export type BillSavePlan = { bill: boolean; rules: BillRuleCall[];
                             ready: boolean };

export function billSavePlan(billChanged: boolean,
                             counted: BillRuleCall[] | null): BillSavePlan {
  const rules = counted ?? [];
  return { bill: billChanged, rules,
           ready: counted !== null && (billChanged || rules.length > 0) };
}

/** The Save's one line when a rule call is refused: the refusal, the
 *  stores already saved before it, and — when the bill's own fields went
 *  first — that those were saved. */
export function billRefusedWords(why: string, saved: string[],
                                 billSaved: boolean): string {
  const part = billPartialWords(why, saved);
  return billSaved
    ? `${part.replace(/\.$/, "")}. The bill's own changes were saved.`
    : part;
}

/** The Save's one line when everything went through. */
export function billSavedWords(rulesSent: boolean, moved: number): string {
  return rulesSent ? movedWords(moved) : "Saved.";
}
