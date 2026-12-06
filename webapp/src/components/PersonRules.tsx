/** The store and category person rules: whose every charge at one store,
 *  or in one category, is — one person, Shared, or a split by percent.
 *  Every change is counted first by the rules door's dry run ("This moves
 *  7 past charges to Sam") and saved only when the person says so; a
 *  charge someone set by hand keeps their choice. The client decides no
 *  one's share: it sends what was typed (a split is asked about only once
 *  it adds to exactly 100, and the server holds it to that too) and says
 *  the server's count. Shown only while by person is shown. Phone twin:
 *  mobile/src/components/person-rules.tsx; words: ../personRules.ts. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, catLabel, errText, type Person, type SharePart }
  from "../api/client";
import { byPersonChanged } from "../byPerson";
import { moveWords, movedWords, partsForServer, partsWords, RULE_SHARED,
         findRule, needsCount, refusalCloses, ruleSnapshot, snapshotMoved,
         snapshotSends, splitProblem, splitTotal, type RulePart } from "../personRules";
import { failureStatus } from "../moneymath";
import Note from "./Note";

type Rule = Awaited<ReturnType<typeof api.peopleRules>>["rules"][number];
type Kind = "merchant" | "category";

export const RULES_KEY = ["people", "rules"];

/** After a rule changes: the list, every ledger row's words and every
 *  by-person figure are read again. */
function rulesChanged(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: RULES_KEY });
  qc.invalidateQueries({ queryKey: ["txns"] });
  byPersonChanged(qc);
}

// a rule's store, or its category as every page spells it
const ruleLabel = (r: Rule) =>
  r.kind === "category" ? catLabel(r.label) : r.label;

const nameIn = (people: Person[]) => (id: string) =>
  people.find((p) => p.id === id)?.name ?? "someone";

const formOf = (parts: SharePart[] | undefined): {
  mode: "one" | "split"; one: string; split: RulePart[] } => {
  const asPart = (p: SharePart): RulePart =>
    ({ member: p.member ?? RULE_SHARED, pct: String(p.pct) });
  if (parts && parts.length > 1)
    return { mode: "split", one: RULE_SHARED, split: parts.map(asPart) };
  return { mode: "one", one: parts?.[0]?.member ?? RULE_SHARED,
           split: [{ member: RULE_SHARED, pct: "" },
                   { member: RULE_SHARED, pct: "" }] };
};

/** The split editor: a person and a percent per row, what the rows add
 *  to, and why they cannot be asked about yet. It holds nothing and evens
 *  nothing out — `onChange` takes the rows as typed. Used by a rule's own
 *  form and by a bill's "Whose bill is this?". */
export function SplitRows({ split, people, onChange, disabled = false }: {
  split: RulePart[]; people: Person[];
  onChange: (next: RulePart[]) => void; disabled?: boolean }) {
  const live = people.filter((p) => !p.archived);
  const problem = splitProblem(split);
  const set = (i: number, part: Partial<RulePart>) =>
    onChange(split.map((x, j) => (j === i ? { ...x, ...part } : x)));
  return (<>
    {split.map((p, i) => (
      <span key={i} style={{ whiteSpace: "nowrap" }}>
        <select aria-label={`person ${i + 1}`} value={p.member}
                disabled={disabled}
                onChange={(e) => set(i, { member: e.target.value })}>
          <option value={RULE_SHARED}>Shared</option>
          {live.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          {p.member !== RULE_SHARED && !live.some((x) => x.id === p.member)
            && (<option value={p.member}>
              {nameIn(people)(p.member)} (archived)</option>)}
        </select>
        <input type="number" inputMode="decimal" min={0} max={100}
               step="0.01" aria-label={`percent ${i + 1}`}
               value={p.pct} style={{ width: "5rem" }} disabled={disabled}
               onChange={(e) => set(i, { pct: e.target.value })} /> %
        {split.length > 2 && (
          <button type="button" className="link" disabled={disabled}
                  aria-label={`remove person ${i + 1}`}
                  onClick={() => onChange(
                    split.filter((_x, j) => j !== i))}> ×</button>)}
      </span>))}
    <button type="button" disabled={disabled || split.length >= 10}
            onClick={() => onChange([...split,
              { member: RULE_SHARED, pct: "" }])}>Add a person</button>
    <span className="mut" style={{ fontSize: 12 }}>
      adds to {splitTotal(split)} %</span>
    {problem && <div className="mut" style={{ fontSize: 12, width: "100%" }}>
      {problem}</div>}
  </>);
}

/** One rule's form: who, then the dry run's count, then Save. Opened from
 *  the Household card (add, edit) and from a charge ("Always Sam for …"). */
export function PersonRuleForm({ kind, ruleKey, label, people, initial,
                                 rule, turnOn = false, replacing, onDone,
                                 onCancel }: {
  kind: Kind; ruleKey: string; label: string; people: Person[];
  initial?: SharePart[];
  /** the rule there now, as the list reads it (an edit, or a shortcut
   *  over one; none for an add). The form snapshots it when it opens and
   *  checks and saves against that snapshot alone. */
  rule?: Rule;
  /** a shortcut's save also switches a paused rule back on */
  turnOn?: boolean;
  /** a shortcut opened over a rule already there: said before anything */
  replacing?: string;
  onDone: (saved: string) => void; onCancel: () => void }) {
  const qc = useQueryClient();
  const live = people.filter((p) => !p.archived);
  const start = formOf(initial ?? rule?.people);
  // the one snapshot this form's dry run and save are for
  const snapOf = () => ruleSnapshot(
    rule && turnOn ? { ...rule, enabled: true } : rule, true);
  const [snap, setSnap] = useState(snapOf);
  const moved = snapshotMoved(snap, rule);
  const enabled = snap.enabled;
  const [mode, setMode] = useState(start.mode);
  const [one, setOne] = useState(start.one);
  const [split, setSplit] = useState<RulePart[]>(start.split);
  // the dry run's count for exactly what is on screen; any change clears it
  const [count, setCount] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const parts: RulePart[] = mode === "one" ? [{ member: one, pct: "100" }]
    : split;
  const problem = mode === "split" ? splitProblem(split) : null;
  const body = (dry: boolean) => ({ kind, key: ruleKey, enabled,
    people: partsForServer(parts), ...(dry ? { dry_run: true } : {}),
    ...snapshotSends(snap) });
  // a refusal because the rule changed elsewhere closes the form: its
  // picks were made against a rule that is no longer there
  const refused = (e: unknown, after: () => void) => {
    qc.invalidateQueries({ queryKey: RULES_KEY });
    if (refusalCloses(failureStatus(e) ?? undefined))
      onDone(errText(e));
    else { setErr(errText(e)); after(); }
  };
  // start again from the rule as it is now: a new snapshot, a new Check
  // (an edit's picks become the rule's again; a shortcut keeps its own)
  const restart = () => {
    setSnap(snapOf()); setCount(null); setErr(null);
    if (!initial || initial === rule?.people) {
      const f = formOf(rule?.people);
      setMode(f.mode); setOne(f.one); setSplit(f.split);
    }
  };
  const check = useMutation({
    mutationFn: () => api.peopleRuleSet(body(true)),
    onSuccess: (r) => { setErr(null); setCount(r.would_move); },
    onError: (e) => refused(e, () => undefined) });
  const save = useMutation({
    mutationFn: () => api.peopleRuleSet(body(false)),
    onSuccess: (r) => { rulesChanged(qc); onDone(movedWords(r.would_move)); },
    onError: (e) => refused(e, () => setCount(null)) });
  const changed = (f: () => void) => { f(); setCount(null); };
  const archivedIn = (m: string) =>
    m !== RULE_SHARED && !live.some((p) => p.id === m);
  const pick = (value: string, onChange: (v: string) => void,
                aria: string) => (
    <select aria-label={aria} value={value}
            onChange={(e) => changed(() => onChange(e.target.value))}>
      <option value={RULE_SHARED}>Shared</option>
      {live.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      {archivedIn(value) && (
        <option value={value}>{nameIn(people)(value)} (archived)</option>)}
    </select>);
  const busy = check.isPending || save.isPending;
  const to = partsWords(partsForServer(parts), nameIn(people));
  return (
    <div className="card" style={{ margin: ".4rem 0", padding: ".6rem .8rem" }}>
      <div style={{ marginBottom: ".4rem" }}>
        Every charge {kind === "merchant" ? "at" : "in"} <b>{label}</b> is…
      </div>
      {replacing && <div className="mut" style={{ fontSize: 12,
                                                  marginBottom: ".4rem" }}>
        {replacing}</div>}
      <div style={{ display: "flex", flexWrap: "wrap", gap: ".4rem",
                    alignItems: "center" }}>
        <select aria-label="one person or a split" value={mode}
                onChange={(e) => changed(() =>
                  setMode(e.target.value as "one" | "split"))}>
          <option value="one">one person</option>
          <option value="split">split by percent</option>
        </select>
        {mode === "one" ? pick(one, setOne, "person")
          : <SplitRows split={split} people={people}
                       onChange={(next) => changed(() => setSplit(next))} />}
      </div>
      {count !== null && (
        <p style={{ margin: ".5rem 0 .2rem" }}>
          {moveWords(count, enabled ? to : null)}{" "}
          <span className="mut">Charges set by hand keep their choice.</span>
          {!enabled && <span className="mut"> The rule stays paused.</span>}
        </p>)}
      {moved && (
        <Note tone="warn">
          {rule ? "This rule changed in another tab — it reads as shown now."
            : snap.version ? "This rule was deleted in another tab."
            : "A rule for this already exists — start again to see it."}
          {" "}<button className="link" onClick={restart}>Start again</button>
        </Note>)}
      <div style={{ display: "flex", gap: ".5rem", marginTop: ".4rem" }}>
        {count === null ? (
          <button className="pri" disabled={busy || !!problem || moved}
                  onClick={() => check.mutate()}>Check</button>
        ) : (
          <button className="pri" disabled={busy || moved}
                  onClick={() => save.mutate()}>
            {replacing ? "Replace" : "Save"}</button>)}
        <button disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
    </div>);
}

type Pending = { rule: Rule; act: "pause" | "resume" | "delete";
                 count: number };

/** Settings → Household → Store and category rules: the list, add (a
 *  category; a store's rule is added from one of its charges, which knows
 *  the store), edit, pause or resume, and delete — each counted first. */
export function HouseholdRules({ people, edit }: {
  people: Person[]; edit: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: RULES_KEY, queryFn: api.peopleRules });
  const cats = useQuery({ queryKey: ["categories"], queryFn: api.categories,
                          enabled: edit });
  const [show, setShow] = useState(false);
  const [editing, setEditing] = useState<Rule | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const [newCat, setNewCat] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const nameOf = nameIn(people);
  const rules = q.data?.rules ?? [];
  // a pause or a delete takes the rule away; a resume puts it back: the
  // rules door's dry run counts each (a paused rule decides nothing, so
  // deleting one moves none)
  const ask = useMutation({
    mutationFn: async (v: { rule: Rule; act: Pending["act"] }) => {
      if (!needsCount(v.rule, v.act)) return 0;
      const r = await api.peopleRuleSet({ kind: v.rule.kind, key: v.rule.key,
        people: v.rule.people, enabled: v.act === "resume", dry_run: true,
        version: v.rule.version });
      return r.would_move;
    },
    onSuccess: (count, v) => { setErr(null); setPending({ ...v, count }); },
    onError: (e) => setErr(errText(e)) });
  const act = useMutation({
    mutationFn: (p: Pending) => p.act === "delete"
      ? api.peopleRuleDelete(p.rule.id, p.rule.version ?? "")
      : api.peopleRuleEnabled(p.rule.id, p.act === "resume",
                               p.rule.version ?? ""),
    onSuccess: (r) => {
      setErr(null); setPending(null); setMsg(movedWords(r.would_move));
      rulesChanged(qc);
    },
    onError: (e) => { setErr(errText(e)); setPending(null);
                      qc.invalidateQueries({ queryKey: RULES_KEY }); } });
  const seen = useMutation({
    mutationFn: (id: string) => api.peopleRuleSeen(id),
    onSuccess: () => { setErr(null); qc.invalidateQueries({ queryKey: RULES_KEY }); },
    onError: (e) => setErr(errText(e)) });
  if (q.isPending) return null;
  const busy = ask.isPending || act.isPending || seen.isPending;
  // a category that has its rule already is changed there, never added
  const catChoices = (cats.data?.categories ?? [])
    .filter((c) => c !== "?" && !findRule(rules, "category", c, catLabel));
  const done = (words: string) => {
    setEditing(null); setAdding(null); setNewCat(""); setMsg(words);
  };
  const pendingWords = (p: Pending) =>
    p.act === "resume" ? moveWords(p.count, partsWords(p.rule.people, nameOf))
      : moveWords(p.count, null);
  return (
    <div style={{ marginTop: ".4rem" }}>
      <button className="link" onClick={() => {
        if (!show) void q.refetch(); setShow(!show); }}>
        {show ? "Hide store and category rules"
          : `Store and category rules (${rules.length})`}</button>
      {show && (
        <div style={{ marginTop: ".4rem" }}>
          {rules.length === 0 && (
            <p className="mut" style={{ margin: ".2rem 0" }}>No rules yet.
              {edit && " Add one for a category below, or open a charge on "
                + "Transactions and choose “Always … for” its store."}</p>)}
          {rules.length > 0 && (
            <table>
              <tbody>
                {rules.map((r) => (
                  <tr key={r.id}>
                    <td>
                      <span className="mut">{r.kind === "merchant"
                        ? "Store" : "Category"}</span>{" "}{ruleLabel(r)}
                      {" → "}<b>{partsWords(r.people, nameOf)}</b>
                      {!r.enabled && <span className="pill" style={{ marginLeft: 6 }}>
                        paused</span>}
                      {r.matches_nothing && (
                        <span className="mut"> · matches no charge</span>)}
                      {r.disabled_reason && (
                        <div className="mut" style={{ fontSize: 12 }}>
                          {r.disabled_reason}
                          {edit && !r.reason_seen && (<>
                            {" "}<button className="link" disabled={busy}
                              onClick={() => seen.mutate(r.id)}>Mark seen</button>
                          </>)}
                        </div>)}
                      {editing?.id === r.id && (
                        <PersonRuleForm kind={r.kind} ruleKey={r.key}
                          label={ruleLabel(r)} people={people} rule={r}
                          onDone={done}
                          onCancel={() => setEditing(null)} />)}
                      {pending?.rule.id === r.id && (
                        <div style={{ margin: ".3rem 0" }}>
                          {pendingWords(pending)}{" "}
                          <button className="pri" disabled={busy}
                                  onClick={() => act.mutate(pending)}>
                            {pending.act === "pause" ? "Pause"
                              : pending.act === "resume" ? "Resume"
                              : "Delete"}</button>{" "}
                          <button disabled={busy}
                                  onClick={() => setPending(null)}>Cancel</button>
                        </div>)}
                    </td>
                    <td style={{ textAlign: "right", whiteSpace: "nowrap",
                                 verticalAlign: "top" }}>
                      {edit && editing?.id !== r.id && pending?.rule.id !== r.id && (<>
                        <button className="link" disabled={busy}
                          onClick={() => { setPending(null); setMsg(null);
                                           setEditing(r); }}>Edit</button>
                        {" · "}
                        <button className="link" disabled={busy}
                          onClick={() => { setEditing(null); setMsg(null);
                            ask.mutate({ rule: r,
                                         act: r.enabled ? "pause" : "resume" }); }}>
                          {r.enabled ? "Pause" : "Resume"}</button>
                        {" · "}
                        <button className="link" disabled={busy}
                          onClick={() => { setEditing(null); setMsg(null);
                            ask.mutate({ rule: r, act: "delete" }); }}>
                          Delete</button>
                      </>)}
                    </td>
                  </tr>))}
              </tbody>
            </table>)}
          {edit && adding === null && (
            <form style={{ marginTop: ".4rem" }} onSubmit={(e) => {
              e.preventDefault(); if (newCat) { setMsg(null); setAdding(newCat); } }}>
              <select aria-label="category for a new rule" value={newCat}
                      onChange={(e) => setNewCat(e.target.value)}>
                <option value="">— a category —</option>
                {catChoices.map((c) => <option key={c} value={c}>{catLabel(c)}</option>)}
              </select>
              {" "}<button type="submit" disabled={!newCat}>Add a category rule</button>
            </form>)}
          {edit && adding !== null && (
            <PersonRuleForm kind="category" ruleKey={adding} label={catLabel(adding)}
              people={people} onDone={done}
              onCancel={() => setAdding(null)} />)}
          {edit && rules.length > 0 && (
            <p className="mut" style={{ fontSize: 12, margin: ".3rem 0" }}>
              A store’s rule is added from one of its charges on Transactions:
              “Always … for” the store.</p>)}
        </div>)}
      {msg && <p className="mut" style={{ margin: ".3rem 0" }}>{msg}</p>}
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
    </div>);
}
