// The store and category person rules on the phone: whose every charge at
// one store, or in one category, is — one person, Shared, or a split by
// percent. Every change is counted first by the rules door's dry run
// ("This moves 7 past charges to Sam") and saved only when the person
// says so; a charge set by hand keeps its choice. The phone decides no
// one's share: it sends what was typed (a split is asked about only once
// it adds to exactly 100) and says the server's count. Chips, never an
// alert. Web twin: webapp/src/components/PersonRules.tsx; words:
// lib/person-rules.ts.
import { useMutation, useQuery, useQueryClient, type QueryClient }
  from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Pressable, StyleSheet, Text, TextInput, View } from "react-native";

import { ApiError, errText, Person, SharePart } from "../lib/api";
import { byPersonChanged, usePeople } from "../lib/people";
import { moveWords, movedWords, partsForServer, partsWords, RULE_SHARED,
         findRule, needsCount, refusalCloses, ruleSnapshot, snapshotMoved,
         snapshotSends, splitProblem, splitTotal, type RulePart,
         BILL_NO_STORE, BILL_PERSON_COUNTING, BILL_PERSON_LABEL,
         BILL_PERSON_SPLIT, billChoices, billCounted, billFollowsWords,
         billInitialPick, billMoveWords, billPersonHeld, billRuleCalls,
         billSplitProblem,
         billSplitStart, billSplitWords, billTargets,
         type BillNaming, type BillRuleCall } from "../lib/person-rules";
import { catLabel } from "../lib/pure";
import { useSession } from "../lib/session";
import { useDemo } from "../lib/viewer";
import { C } from "../lib/theme";
import { offlineGrey, useOffline } from "./offline";
import { Note } from "./ui";

type Client = NonNullable<ReturnType<typeof useSession>["client"]>;
type Rule = Awaited<ReturnType<Client["peopleRules"]>>["rules"][number];
type Kind = "merchant" | "category";

export const RULES_KEY = ["people", "rules"];

/** After a rule changes: the list, the ledger rows' words and every
 *  by-person figure are read again. */
function rulesChanged(qc: QueryClient) {
  qc.invalidateQueries({ queryKey: RULES_KEY });
  qc.invalidateQueries({ queryKey: ["transactions"] });
  qc.invalidateQueries({ queryKey: ["txn"] });
  byPersonChanged(qc);
}

const nameIn = (people: Person[]) => (id: string) =>
  people.find((p) => p.id === id)?.name ?? "someone";

// a rule's store, or its category as every screen spells it
const ruleLabel = (r: Rule) =>
  r.kind === "category" ? catLabel(r.label) : r.label;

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

function Chip({ label, on, onPress, disabled }: {
  label: string; on?: boolean; onPress: () => void; disabled?: boolean }) {
  return (
    <Pressable accessibilityRole="button" accessibilityState={{ selected: !!on }}
               disabled={disabled} onPress={onPress}
               style={[s.chip, on && s.chipOn]}>
      <Text style={s.chipText}>{label}</Text>
    </Pressable>);
}

function Btn({ label, onPress, disabled, quiet }: {
  label: string; onPress: () => void; disabled?: boolean; quiet?: boolean }) {
  const offline = useOffline();
  return (
    <Pressable accessibilityRole="button" disabled={disabled || offline}
               onPress={onPress}
               style={[s.btn, quiet && s.btnQuiet, disabled && { opacity: 0.5 },
                       offlineGrey(offline)]}>
      <Text style={s.btnText}>{label}</Text>
    </Pressable>);
}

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
  // Shared first, then each live person; an archived one a rule still
  // names stays pickable as itself
  const choices = (value: string) => [
    { id: RULE_SHARED, name: "Shared" }, ...live,
    ...(value !== RULE_SHARED && !live.some((p) => p.id === value)
      ? [{ id: value, name: `${nameIn(people)(value)} (archived)` }] : [])];
  return (<>
    {split.map((p, i) => (
      <View key={i} style={{ gap: 4 }}>
        <View style={s.row}>
          {choices(p.member).map((c) => (
            <Chip key={c.id} label={c.name} on={p.member === c.id}
                  disabled={disabled}
                  onPress={() => set(i, { member: c.id })} />))}
        </View>
        <View style={s.row}>
          <TextInput style={s.input} keyboardType="decimal-pad"
                     accessibilityLabel={`percent ${i + 1}`}
                     value={p.pct} placeholder="0" editable={!disabled}
                     placeholderTextColor={C.mut}
                     onChangeText={(v) => set(i, { pct: v })} />
          <Text style={s.val}>%</Text>
          {split.length > 2 && (
            <Chip label={`remove person ${i + 1}`} disabled={disabled}
                  onPress={() => onChange(
                    split.filter((_x, j) => j !== i))} />)}
        </View>
      </View>))}
    <View style={s.row}>
      {split.length < 10 && (
        <Btn label="Add a person" quiet disabled={disabled}
             onPress={() => onChange([...split,
               { member: RULE_SHARED, pct: "" }])} />)}
      <Text style={s.mut}>adds to {splitTotal(split)} %</Text>
    </View>
    {problem ? <Text style={s.mut}>{problem}</Text> : null}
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
  const { client } = useSession();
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
    if (refusalCloses(e instanceof ApiError ? e.status : undefined))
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
    mutationFn: () => client!.peopleRuleSet(body(true)),
    onSuccess: (r) => { setErr(null); setCount(r.would_move); },
    onError: (e) => refused(e, () => undefined) });
  const save = useMutation({
    mutationFn: () => client!.peopleRuleSet(body(false)),
    onSuccess: (r) => { rulesChanged(qc); onDone(movedWords(r.would_move)); },
    onError: (e) => refused(e, () => setCount(null)) });
  const changed = (f: () => void) => { f(); setCount(null); };
  // Shared first, then each live person; an archived one a rule still
  // names stays pickable as itself
  const choices = (value: string) => [
    { id: RULE_SHARED, name: "Shared" }, ...live,
    ...(value !== RULE_SHARED && !live.some((p) => p.id === value)
      ? [{ id: value, name: `${nameIn(people)(value)} (archived)` }] : [])];
  const chips = (value: string, onChange: (v: string) => void) => (
    <View style={s.row}>
      {choices(value).map((p) => (
        <Chip key={p.id} label={p.name} on={value === p.id}
              onPress={() => changed(() => onChange(p.id))} />))}
    </View>);
  const busy = check.isPending || save.isPending;
  const to = partsWords(partsForServer(parts), nameIn(people));
  return (
    <View style={s.form}>
      <Text style={s.val}>Every charge {kind === "merchant" ? "at" : "in"}{" "}
        {label} is…</Text>
      {replacing ? <Text style={s.mut}>{replacing}</Text> : null}
      <View style={s.row}>
        <Chip label="one person" on={mode === "one"}
              onPress={() => changed(() => setMode("one"))} />
        <Chip label="split by percent" on={mode === "split"}
              onPress={() => changed(() => setMode("split"))} />
      </View>
      {mode === "one" ? chips(one, setOne)
        : <SplitRows split={split} people={people}
                     onChange={(next) => changed(() => setSplit(next))} />}
      {count !== null && (
        <Text style={s.text}>{moveWords(count, enabled ? to : null)}{" "}
          <Text style={s.mut}>Charges set by hand keep their choice.
            {!enabled ? " The rule stays paused." : ""}</Text></Text>)}
      {moved ? (
        <View style={{ gap: 4 }}>
          <Text style={s.warn}>
            {rule ? "This rule changed in another tab — it reads as shown now."
              : snap.version ? "This rule was deleted in another tab."
              : "A rule for this already exists — start again to see it."}
          </Text>
          <Btn label="Start again" quiet onPress={restart} />
        </View>) : null}
      <View style={s.row}>
        {count === null
          ? <Btn label="Check" disabled={busy || !!problem || moved}
                 onPress={() => check.mutate()} />
          : <Btn label={replacing ? "Replace" : "Save"} disabled={busy || moved}
                 onPress={() => save.mutate()} />}
        <Btn label="Cancel" quiet disabled={busy} onPress={onCancel} />
      </View>
      {err ? <Note bad style={s.bad} onPress={() => setErr(null)}>{err}</Note>
        : null}
    </View>);
}

type Pending = { rule: Rule; act: "pause" | "resume" | "delete";
                 count: number };

/** Settings → Household → Store and category rules, as on the web: the
 *  list, add (a category; a store's rule is added from one of its
 *  charges, which knows the store), edit, pause or resume, and delete —
 *  each counted first. */
export function HouseholdRules({ people, edit }: {
  people: Person[]; edit: boolean }) {
  const { client } = useSession();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: RULES_KEY, enabled: !!client,
                       queryFn: () => client!.peopleRules() });
  const [show, setShow] = useState(false);
  const cats = useQuery({ queryKey: ["categories"],
                          enabled: !!client && edit && show,
                          queryFn: () => client!.categories() });
  const [editing, setEditing] = useState<Rule | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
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
      const r = await client!.peopleRuleSet({ kind: v.rule.kind,
        key: v.rule.key, people: v.rule.people,
        enabled: v.act === "resume", dry_run: true,
        version: v.rule.version });
      return r.would_move;
    },
    onSuccess: (count, v) => { setErr(null); setPending({ ...v, count }); },
    onError: (e) => setErr(errText(e)) });
  const act = useMutation({
    mutationFn: (p: Pending) => p.act === "delete"
      ? client!.peopleRuleDelete(p.rule.id, p.rule.version ?? "")
      : client!.peopleRuleEnabled(p.rule.id, p.act === "resume",
                               p.rule.version ?? ""),
    onSuccess: (r) => {
      setErr(null); setPending(null); setMsg(movedWords(r.would_move));
      rulesChanged(qc);
    },
    onError: (e) => { setErr(errText(e)); setPending(null);
                      qc.invalidateQueries({ queryKey: RULES_KEY }); } });
  const seen = useMutation({
    mutationFn: (id: string) => client!.peopleRuleSeen(id),
    onSuccess: () => { setErr(null); qc.invalidateQueries({ queryKey: RULES_KEY }); },
    onError: (e) => setErr(errText(e)) });
  if (q.isPending || q.data === undefined) return null;
  const busy = ask.isPending || act.isPending || seen.isPending;
  // a category that has its rule already is changed there, never added
  const catChoices = (cats.data?.categories ?? [])
    .filter((c) => c !== "?" && !findRule(rules, "category", c, catLabel));
  const done = (words: string) => {
    setEditing(null); setAdding(null); setPicking(false); setMsg(words);
  };
  const pendingWords = (p: Pending) =>
    p.act === "resume" ? moveWords(p.count, partsWords(p.rule.people, nameOf))
      : moveWords(p.count, null);
  const link = (label: string, onPress: () => void) => (
    <Pressable accessibilityRole="button" disabled={busy} onPress={onPress}>
      <Text style={s.link}>{label}</Text>
    </Pressable>);
  return (
    <View style={{ marginTop: 8 }}>
      <Pressable accessibilityRole="button"
                 onPress={() => { if (!show) void q.refetch(); setShow(!show); }}>
        <Text style={s.link}>
          {show ? "Hide store and category rules"
            : `Store and category rules (${rules.length})`}</Text>
      </Pressable>
      {show && rules.length === 0 && (
        <Text style={[s.mut, { marginTop: 6 }]}>No rules yet.
          {edit ? " Add one for a category below, or open a charge and "
            + "choose “Always … for” its store." : ""}</Text>)}
      {show && rules.map((r) => (
        <View key={r.id} style={{ marginTop: 10, gap: 4 }}>
          <Text style={s.text}>
            <Text style={s.mut}>{r.kind === "merchant" ? "Store" : "Category"}
              {" "}</Text>{ruleLabel(r)} → {partsWords(r.people, nameOf)}
            {!r.enabled ? <Text style={s.mut}>  · paused</Text> : null}
            {r.matches_nothing
              ? <Text style={s.mut}>  · matches no charge</Text> : null}
          </Text>
          {r.disabled_reason ? (
            <Text style={s.mut}>{r.disabled_reason}</Text>) : null}
          {editing?.id === r.id && (
            <PersonRuleForm kind={r.kind} ruleKey={r.key} label={ruleLabel(r)}
              people={people} rule={r}
              onDone={done} onCancel={() => setEditing(null)} />)}
          {pending?.rule.id === r.id && (
            <View style={{ gap: 6 }}>
              <Text style={s.text}>{pendingWords(pending)}</Text>
              <View style={s.row}>
                <Btn label={pending.act === "pause" ? "Pause"
                  : pending.act === "resume" ? "Resume" : "Delete"}
                     disabled={busy} onPress={() => act.mutate(pending)} />
                <Btn label="Cancel" quiet disabled={busy}
                     onPress={() => setPending(null)} />
              </View>
            </View>)}
          {edit && editing?.id !== r.id && pending?.rule.id !== r.id && (
            <View style={s.row}>
              {link("Edit", () => { setPending(null); setMsg(null);
                                    setEditing(r); })}
              {link(r.enabled ? "Pause" : "Resume", () => {
                setEditing(null); setMsg(null);
                ask.mutate({ rule: r, act: r.enabled ? "pause" : "resume" }); })}
              {link("Delete", () => { setEditing(null); setMsg(null);
                                      ask.mutate({ rule: r, act: "delete" }); })}
              {r.disabled_reason && !r.reason_seen
                ? link("Mark seen", () => seen.mutate(r.id)) : null}
            </View>)}
        </View>))}
      {show && edit && adding === null && (
        <View style={{ marginTop: 10, gap: 6 }}>
          {link(picking ? "Hide categories" : "Add a category rule",
                () => setPicking(!picking))}
          {picking && (
            <View style={s.row}>
              {catChoices.map((c) => (
                <Chip key={c} label={catLabel(c)}
                      onPress={() => { setMsg(null); setAdding(c); }} />))}
            </View>)}
        </View>)}
      {show && edit && adding !== null && (
        <PersonRuleForm kind="category" ruleKey={adding}
          label={catLabel(adding)} people={people} onDone={done}
          onCancel={() => setAdding(null)} />)}
      {show && edit && rules.length > 0 && (
        <Text style={[s.mut, { marginTop: 6 }]}>A store’s rule is added from
          one of its charges: “Always … for” the store.</Text>)}
      {msg ? <Note style={[s.mut, { marginTop: 6 }]}>{msg}</Note> : null}
      {err ? <Note bad style={s.bad} onPress={() => setErr(null)}>{err}</Note>
        : null}
    </View>);
}

/** "Whose bill is this?" on the bill's screen, as on the web: a shortcut
 *  onto the store rules. A bill names no one — its payments follow their
 *  store's rule like any charge there — so the pick saves the store rule
 *  of every store the bill pays, through the rules door. A bill that pays
 *  no store and counts every charge of its category names that category
 *  instead: its category rule, through the same door. "Split…" opens the
 *  rules' own split editor; the parts are sent as typed. The pick is
 *  counted by the door's dry run as soon as it is made, and the screen's
 *  one Save sends exactly the calls that were counted; a new pick counts
 *  again and the old count is dropped. "not set" takes those store rules
 *  away. An unchanged pick makes no call. Shown only while by person is
 *  shown. The state lives in the bill screen (useBillPerson), so its Save
 *  covers the person too. Web twin: webapp/src/components/BillPerson.tsx;
 *  words: lib/person-rules.ts. */
export function useBillPerson(payee: string, saved: BillNaming | null,
                              form: BillNaming) {
  const { client } = useSession();
  const qc = useQueryClient();
  const peopleQ = usePeople();
  const list = useQuery({ queryKey: ["bills"], queryFn: () => client!.bills(),
                          enabled: !!client });
  const d = list.data?.bills.find((b) => b.payee === payee);
  const stores = d?.person_stores;
  // held at the bill as read while an unsaved change moves what a pick
  // would name (`saved`, the screen's fields as seeded, against `form`)
  const held = billPersonHeld(saved, form, !!stores?.length);
  const locked = held !== null;
  // the demo refuses the store rules this pick saves: it is not offered
  const demo = useDemo();
  const shown = peopleQ.data?.shown === true && !!d && !!stores && !d.income
    && !demo;
  // what a pick names: the bill's stores, else its pool's categories
  const cats = d?.person_categories;
  const targets = useMemo(() => billTargets(stores, cats, catLabel),
                          [stores, cats]);
  const initial = billInitialPick(d?.person, d?.person_state,
                                  d?.person_split);
  const all = peopleQ.data?.people ?? [];
  const live = all.filter((p) => !p.archived);
  // the person's pick; until they make one it follows the bill as read
  const [pick, setPick] = useState<string | null>(null);
  const now = locked ? initial : (pick ?? initial);
  // the split's rows as typed; until one is typed, the split the bill
  // reads (else two people and no percents)
  const [typed, setTyped] = useState<RulePart[] | null>(null);
  const parts = (!locked && typed) || billSplitStart(d?.person_split, live);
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
    if (!calls.length || !client) return;
    let live = true;
    const countOne = async (c: BillRuleCall) => {
      if (c.act === "set")
        return (await client.peopleRuleSet({ ...c.body, dry_run: true }))
          .would_move;
      if (!c.count) return 0;
      return (await client.peopleRuleSet({ kind: c.kind, key: c.key,
        people: c.people, enabled: false, dry_run: true,
        version: c.version })).would_move;
    };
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
  }, [key, client, tries]);
  // a split that cannot be asked about yet is never "nothing to save"
  const counted = problem ? null : billCounted(calls, snap);
  return {
    shown, targets, initial, now, locked, held, calls, counted,
    count: counted && counted.length ? snap?.count ?? 0 : null,
    countErr: failed?.key === key && calls.length ? failed.why : null,
    all, live, parts, problem,
    splitWords: now === BILL_PERSON_SPLIT
      ? billSplitWords(parts, nameIn(all)) : null,
    pickIt: (id: string) => setPick(id),
    typeSplit: (next: RulePart[]) => setTyped(next),
    retry: () => { setFailed(null); setTries((n) => n + 1); },
    /** Save each counted call in turn; a refusal stops there and says
     *  why, with the stores already saved before it. */
    send: async (sending: BillRuleCall[]) => {
      let moved = 0;
      const saved: string[] = [];
      for (const c of sending) {
        try {
          moved += (c.act === "set" ? await client!.peopleRuleSet(c.body)
            : await client!.peopleRuleDelete(c.id, c.version)).would_move;
        } catch (e) {
          return { moved, saved, why: errText(e) as string | null };
        }
        saved.push(c.name);
      }
      return { moved, saved, why: null as string | null };
    },
    /** After a save: the pick follows the bill as it now reads, and the
     *  rules, the bills and every by-person figure are read again. */
    saved: () => {
      setPick(null);
      setTyped(null);
      rulesChanged(qc);
      qc.invalidateQueries({ queryKey: ["bills"] });
    },
  };
}

export type BillPersonState = ReturnType<typeof useBillPerson>;

export function BillPerson({ bp, busy }: { bp: BillPersonState;
                                           busy: boolean }) {
  if (!bp.shown) return null;
  const { targets } = bp;
  return (
    <View style={s.form}>
      <Text style={s.val}>{BILL_PERSON_LABEL}</Text>
      {!targets.length ? <Text style={s.mut}>{BILL_NO_STORE}</Text> : (<>
        <View style={s.row}>
          {billChoices(bp.live, bp.initial, nameIn(bp.all), bp.splitWords,
                       targets[0]?.kind === "category").map((p) => (
            <Chip key={p.id || "unset"} label={p.name} on={bp.now === p.id}
                  disabled={busy || bp.locked}
                  onPress={() => bp.pickIt(p.id)} />))}
        </View>
        {bp.now === BILL_PERSON_SPLIT
          ? <SplitRows split={bp.parts} people={bp.all}
                       disabled={busy || bp.locked}
                       onChange={bp.typeSplit} /> : null}
        <Text style={s.mut}>{billFollowsWords(targets)}</Text>
        {bp.held ? <Text style={s.mut}>{bp.held}</Text> : null}
        {bp.calls.length > 0 && (bp.count !== null
          ? <Text style={s.text}>{billMoveWords(bp.count)}</Text>
          : !bp.countErr ? <Text style={s.mut}>{BILL_PERSON_COUNTING}</Text>
          : null)}
      </>)}
      {bp.countErr ? <>
        <Note bad style={s.bad}>{bp.countErr}</Note>
        <Pressable accessibilityRole="button" disabled={busy}
                   onPress={bp.retry} hitSlop={8}>
          <Text style={s.link}>Try again</Text>
        </Pressable>
      </> : null}
    </View>);
}

const s = StyleSheet.create({
  form: { gap: 8, marginTop: 8, padding: 10, borderRadius: 10,
          borderColor: C.border, borderWidth: 1 },
  text: { color: C.text, fontSize: 14 },
  mut: { color: C.mut, fontSize: 12 },
  warn: { color: C.warn, fontSize: 12 },
  val: { color: C.text, fontSize: 15, fontWeight: "600" },
  link: { color: C.accent, fontSize: 13 },
  bad: { color: C.bad, fontSize: 12, marginTop: 6 },
  row: { flexDirection: "row", flexWrap: "wrap", gap: 6,
         alignItems: "center" },
  chip: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
          borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  chipOn: { borderColor: C.accent, backgroundColor: C.hover },
  chipText: { color: C.text, fontSize: 13 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 16, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 14, fontWeight: "600" },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14, width: 80,
           paddingHorizontal: 10, paddingVertical: 6 },
});
