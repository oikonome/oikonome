/** "Whose bill is this?" in a bill's edit form: a shortcut onto the store
 *  rules. A bill names no one — its payments follow their store's rule
 *  like any charge there — so the pick saves the store rule of every
 *  store the bill pays, through the rules door. A bill that pays no store
 *  and counts every charge of its category names that category instead:
 *  its category rule, through the same door. "Split…" opens the rules'
 *  own split editor; the parts are sent as typed. The pick is counted by
 *  the door's dry run as soon as it is made ("Saving this moves 3 past
 *  charges."), and the form's one Save sends exactly the calls that were
 *  counted; a new pick counts again and the old count is dropped. "not
 *  set" takes those store rules away. An unchanged pick ("mixed — stores
 *  differ" is never a choice) makes no call. Shown only while by person
 *  is shown. The state lives in the form (useBillPerson), so its Save
 *  covers the person too. Phone twin: BillPerson in
 *  mobile/src/components/person-rules.tsx; words: ../personRules.ts. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { api, catLabel, errText, type Bill } from "../api/client";
import { byPersonChanged } from "../byPerson";
import { BILL_NO_STORE, BILL_PERSON_COUNTING, BILL_PERSON_LABEL,
         BILL_PERSON_SPLIT, billChoices, billCounted, billFollowsWords,
         billInitialPick, billMoveWords, billPersonHeld, billRuleCalls,
         billSplitProblem,
         billSplitStart, billSplitWords, billTargets,
         type BillNaming, type BillRuleCall, type RulePart } from "../personRules";
import { RULES_KEY, SplitRows } from "./PersonRules";

/** The rules door's dry run for one call: how many past charges it moves. */
async function countOne(c: BillRuleCall): Promise<number> {
  if (c.act === "set")
    return (await api.peopleRuleSet({ ...c.body, dry_run: true })).would_move;
  if (!c.count) return 0;
  return (await api.peopleRuleSet({ kind: c.kind, key: c.key,
    people: c.people, enabled: false, dry_run: true,
    version: c.version })).would_move;
}

/** Save each counted call in turn. A refusal stops there and says why,
 *  with the stores already saved before it. */
export async function saveBillRules(calls: BillRuleCall[]):
    Promise<{ moved: number; saved: string[]; why: string | null }> {
  let moved = 0;
  const saved: string[] = [];
  for (const c of calls) {
    try {
      moved += (c.act === "set" ? await api.peopleRuleSet(c.body)
        : await api.peopleRuleDelete(c.id, c.version)).would_move;
    } catch (e) {
      return { moved, saved, why: errText(e) };
    }
    saved.push(c.name);
  }
  return { moved, saved, why: null };
}

/** The form's person state: the pick, its calls, and their count, taken
 *  ~300 ms after the pick settles. While an unsaved change moves what a
 *  pick would name (`saved` against `form`: billPersonHeld), the pick is
 *  held at the bill as read. */
export function useBillPerson(d: Bill, saved: BillNaming, form: BillNaming) {
  const held = billPersonHeld(saved, form, !!d.person_stores?.length);
  const locked = held !== null;
  const qc = useQueryClient();
  const peopleQ = useQuery({ queryKey: ["people"], queryFn: api.people });
  // the demo refuses the store rules this pick saves: it is not offered
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const demo = !!me.data?.demo;
  const stores = d.person_stores;
  const cats = d.person_categories;
  const shown = peopleQ.data?.shown === true && !!stores && !d.income
    && !demo;
  // what a pick names: the bill's stores, else its pool's categories
  const targets = useMemo(() => billTargets(stores, cats, catLabel),
                          [stores, cats]);
  const initial = billInitialPick(d.person, d.person_state,
                                  d.person_split);
  const all = peopleQ.data?.people ?? [];
  const live = all.filter((p) => !p.archived);
  // the person's pick; until they make one it follows the bill as read
  const [pick, setPick] = useState<string | null>(null);
  const now = locked ? initial : (pick ?? initial);
  // the split's rows as typed; until one is typed, the split the bill
  // reads (else two people and no percents)
  const [typed, setTyped] = useState<RulePart[] | null>(null);
  const parts = (!locked && typed) || billSplitStart(d.person_split, live);
  const partsKey = JSON.stringify(parts);
  const problem = billSplitProblem(now, parts);
  const calls = useMemo(
    () => shown ? billRuleCalls(targets, now, initial, parts) : [],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [shown, targets, now, initial, partsKey]);
  const key = JSON.stringify(calls);
  // the count, with the calls it was taken for; a failed count, with the
  // calls it failed for — each read only while those are the calls now
  const [snap, setSnap] = useState<{ calls: BillRuleCall[];
                                     count: number } | null>(null);
  const [failed, setFailed] = useState<{ key: string; why: string } | null>(null);
  // "Try again" after a failed count: the same calls counted once more
  const [tries, setTries] = useState(0);
  useEffect(() => {
    if (!calls.length) return;
    let live = true;
    const t = setTimeout(async () => {
      try {
        let n = 0;
        for (const c of calls) n += await countOne(c);
        if (live) setSnap({ calls, count: n });
      } catch (e) {
        if (live) setFailed({ key, why: errText(e) });
      }
    }, 300);
    return () => { live = false; clearTimeout(t); };
    // `key` is the calls' content: a re-read that changes nothing does
    // not count again
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, tries]);
  // a split that cannot be asked about yet is never "nothing to save"
  const counted = problem ? null : billCounted(calls, snap);
  const nameOf = (id: string) =>
    all.find((p) => p.id === id)?.name ?? "someone";
  return {
    shown, targets, initial, now, locked, held, calls, counted,
    count: counted && counted.length ? snap?.count ?? 0 : null,
    countErr: failed?.key === key && calls.length ? failed.why : null,
    all, live, nameOf, parts, problem,
    splitWords: now === BILL_PERSON_SPLIT ? billSplitWords(parts, nameOf)
      : null,
    pickIt: (id: string) => setPick(id),
    typeSplit: (next: RulePart[]) => setTyped(next),
    retry: () => { setFailed(null); setTries((n) => n + 1); },
    /** After a save: the pick follows the bill as it now reads, and the
     *  rules, the bills and every by-person figure are read again. */
    saved: () => {
      setPick(null);
      setTyped(null);
      qc.invalidateQueries({ queryKey: RULES_KEY });
      qc.invalidateQueries({ queryKey: ["bills"] });
      qc.invalidateQueries({ queryKey: ["txns"] });
      byPersonChanged(qc);
    },
  };
}

export type BillPersonState = ReturnType<typeof useBillPerson>;

export default function BillPerson({ bp, busy }: { bp: BillPersonState;
                                                   busy: boolean }) {
  if (!bp.shown) return null;
  const { targets } = bp;
  return (
    <div className="mut" style={{ marginTop: ".4rem", width: "100%" }}>
      <label>{BILL_PERSON_LABEL}{" "}
        <select aria-label={BILL_PERSON_LABEL} value={bp.now}
                disabled={!targets.length || busy || bp.locked}
                onChange={(e) => bp.pickIt(e.target.value)}>
          {billChoices(bp.live, bp.initial, bp.nameOf, bp.splitWords,
                       targets[0]?.kind === "category").map((p) => (
            <option key={p.id || "unset"} value={p.id}>{p.name}</option>))}
        </select></label>
      {!targets.length ? (
        <div style={{ fontSize: 12 }}>{BILL_NO_STORE}</div>
      ) : (<>
        {bp.now === BILL_PERSON_SPLIT && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: ".4rem",
                        alignItems: "center", margin: ".3rem 0" }}>
            <SplitRows split={bp.parts} people={bp.all}
                       disabled={busy || bp.locked}
                       onChange={bp.typeSplit} />
          </div>)}
        <div style={{ fontSize: 12 }}>{billFollowsWords(targets)}</div>
        {bp.held && <div style={{ fontSize: 12 }}>{bp.held}</div>}
        {bp.calls.length > 0 && (bp.count !== null
          ? <div>{billMoveWords(bp.count)}</div>
          : !bp.countErr && <div>{BILL_PERSON_COUNTING}</div>)}
        {bp.countErr && <div className="neg" style={{ fontSize: 13 }}>{bp.countErr}{" "}
          <button type="button" className="link" disabled={busy}
                  onClick={bp.retry}>Try again</button></div>}
      </>)}
    </div>
  );
}
