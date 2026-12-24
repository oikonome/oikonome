/** Whose a charge is, under its row: the server's words for the answer
 *  (and each split line's), and a hand edit — one person, Shared, or a
 *  split by percent. The client decides nothing: it sends what was typed
 *  and shows the server's answer, or its refusal in its own words (a
 *  split that does not add to exactly 100 is refused, never evened out). */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, catLabel, errText, type RowPeople, type SharePart, type Txn }
  from "../api/client";
import { byPersonChanged } from "../byPerson";
import { alwaysWords, existingWords, findRule, partsForServer, partsWords,
         shortcutCategory, splitProblem } from "../personRules";
import { PersonRuleForm, RULES_KEY } from "./PersonRules";

type Part = { member: string; pct: string };
// the select's value for Shared: a person's id is never this
const SHARED = "shared";

export function PeopleChip({ people }: { people: RowPeople }) {
  // a charge no rule reached and nobody edited is Shared, which is every
  // row of a household that lists no people: a chip there says nothing
  if (people.source === "shared") return null;
  return <PartsChip parts={people.parts} words={people.words} />;
}

/** Whose something is as a chip: each part's dot in its person's colour
 *  and its name — a charge's people (PeopleChip) or a bill's people tag
 *  on the Bills list, the same look in both places. */
export function PartsChip({ parts, words, sep = ", ", style }: {
  parts: { name: string; colour?: string | null }[]; words: string;
  sep?: string; style?: React.CSSProperties;
}) {
  return (
    <span className="pill m" style={{ marginLeft: 6, ...style }} title={words}
          aria-label={words}>
      {parts.length
        ? parts.map((p, i) => (
          <span key={i} style={{ whiteSpace: "nowrap" }}>
            {i > 0 && sep}
            <span aria-hidden style={{ display: "inline-block", width: 8,
              height: 8, borderRadius: 4, marginRight: 3,
              background: p.colour ?? "var(--mut)" }} />
            {p.name}</span>))
        : "split lines"}
    </span>
  );
}

export default function PeoplePanel({ t, viewer, onDone }:
  { t: Txn; viewer: boolean;
    onDone: (people: RowPeople | null | undefined) => void }) {
  const q = useQuery({ queryKey: ["people"], queryFn: api.people });
  // the demo refuses the rules the "Always … for" shortcut saves
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const demo = !!me.data?.demo;
  const live = (q.data?.people ?? []).filter((p) => !p.archived);
  const lines = t.people?.lines ?? null;
  // a store receipt's lines are the receipt's reading, rewritten on every
  // match run: only the person's own split takes an answer per line
  const ownLines = lines && t.split_source === "user" ? lines : null;
  // 0 is the whole charge; a split charge may also be edited line by line
  const [line, setLine] = useState(0);
  const [mode, setMode] = useState<"one" | "split">("one");
  const [one, setOne] = useState(SHARED);
  const [parts, setParts] = useState<Part[]>([
    { member: SHARED, pct: "" }, { member: SHARED, pct: "" }]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  // "Always Sam for <store>" / "<category>": the rule form, opened with
  // what is picked here, counted by its dry run before it saves
  const [always, setAlways] = useState<"merchant" | "category" | null>(null);
  const [ruled, setRuled] = useState<string | null>(null);
  // the rules already set, so a shortcut over one says so and replaces it
  const rules = useQuery({ queryKey: RULES_KEY, queryFn: api.peopleRules,
                           enabled: !!t.people && !viewer });
  const qc = useQueryClient();
  if (!t.people) return null;
  const who = (m: string) => (m === SHARED ? null : m);
  const run = (p: Promise<{ people?: RowPeople | null }>) => {
    setBusy(true); setErr(null);
    p.then((r) => { byPersonChanged(qc); onDone(r.people); },
           (e) => setErr(errText(e)))
      .finally(() => setBusy(false));
  };
  const save = () => {
    // said here in the rule form's words; an unreadable percent is never
    // sent as nothing
    const problem = mode === "split" ? splitProblem(parts) : null;
    if (problem) { setErr(problem); return; }
    run(api.txnPeopleSet(t.id, mode === "one"
      ? { member: who(one), ...(line ? { line } : {}) }
      : { people: partsForServer(parts), ...(line ? { line } : {}) }));
  };
  const pick = (value: string, onChange: (v: string) => void,
                label: string) => (
    <select aria-label={label} value={value}
            onChange={(e) => onChange(e.target.value)}>
      <option value={SHARED}>Shared</option>
      {live.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
    </select>);
  return (
    <div className="txn-detail">
      <div className="txn-why"><b>People</b> — {t.people.words}</div>
      {lines && lines.map((l) => (
        <div key={l.line} className="mut" style={{ fontSize: 12 }}>
          line {l.line}: {l.words}</div>))}
      {lines && !ownLines && (
        <div className="mut" style={{ fontSize: 12 }}>
          These lines come from a store receipt, so the whole charge gets one
          answer.</div>
      )}
      {!viewer && live.length === 0 && q.isSuccess && (
        <div className="mut" style={{ fontSize: 12 }}>
          Add the household's people in Settings → Household to say whose
          a charge is.</div>
      )}
      {!viewer && live.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: ".4rem",
                      alignItems: "center", marginTop: ".4rem" }}>
          {ownLines && (
            <select aria-label="which part" value={line}
                    onChange={(e) => setLine(Number(e.target.value))}>
              <option value={0}>the whole charge</option>
              {ownLines.map((l) => <option key={l.line} value={l.line}>
                line {l.line}</option>)}
            </select>
          )}
          <select aria-label="one person or a split" value={mode}
                  onChange={(e) => setMode(e.target.value as "one" | "split")}>
            <option value="one">one person</option>
            <option value="split">split by percent</option>
          </select>
          {mode === "one" ? pick(one, setOne, "person") : (
            <>
              {parts.map((p, i) => (
                <span key={i} style={{ whiteSpace: "nowrap" }}>
                  {pick(p.member, (v) => setParts(parts.map((x, j) =>
                    j === i ? { ...x, member: v } : x)), `person ${i + 1}`)}
                  <input inputMode="decimal" aria-label={`percent ${i + 1}`}
                         value={p.pct} style={{ width: "5rem" }}
                         onChange={(e) => setParts(parts.map((x, j) =>
                           j === i ? { ...x, pct: e.target.value } : x))} /> %
                </span>))}
              <button type="button" disabled={parts.length >= 10}
                      onClick={() => setParts([...parts,
                        { member: SHARED, pct: "" }])}>Add a person</button>
            </>
          )}
          <button className="pri" disabled={busy} onClick={save}>Save</button>
          <button disabled={busy}
                  title="drop your choice and let the household's rules decide"
                  onClick={() => run(api.txnPeopleClear(t.id, line))}>
            Use the rules</button>
        </div>
      )}
      {!viewer && !demo && live.length > 0 && (() => {
        const picked: SharePart[] = mode === "one"
          ? [{ member: who(one), pct: 100 }]
          : partsForServer(parts);
        // a split that cannot be saved names no one: the form says why
        const whoWords = mode === "split" && splitProblem(parts)
          ? "this split"
          : partsWords(picked, (id) =>
              live.find((p) => p.id === id)?.name ?? "someone");
        // on a split charge, the picked line's category
        const category = shortcutCategory(t.category, t.split, lines, line);
        const shortcuts: { kind: "merchant" | "category"; key: string;
                           label: string }[] = [
          ...(t.merchant_id ? [{ kind: "merchant" as const,
                                 key: t.merchant_id, label: t.payee }] : []),
          ...(category ? [{ kind: "category" as const, key: category,
                            label: catLabel(category) }] : [])];
        const open = shortcuts.find((x) => x.kind === always);
        const nameOf = (id: string) =>
          (q.data?.people ?? []).find((p) => p.id === id)?.name ?? "someone";
        const there = open && findRule(rules.data?.rules ?? [], open.kind,
                                       open.key, catLabel);
        return (<>
          {shortcuts.length > 0 && !open && (
            <div style={{ marginTop: ".4rem", fontSize: 13 }}>
              {shortcuts.map((x, i) => (
                <span key={x.kind}>{i > 0 && " · "}
                  <button className="link" onClick={() => {
                    setRuled(null); setAlways(x.kind); }}>
                    {alwaysWords(whoWords, x.label)}</button></span>))}
            </div>)}
          {open && (
            <PersonRuleForm key={`${open.kind}:${open.key}`} kind={open.kind} ruleKey={open.key}
              label={open.label} people={q.data?.people ?? []}
              rule={there} turnOn
              replacing={there ? existingWords(open.label,
                partsWords(there.people, nameOf), there.enabled) : undefined}
              initial={mode === "split" && splitProblem(parts) ? undefined
                : picked}
              onDone={(w) => { setAlways(null); setRuled(w); }}
              onCancel={() => setAlways(null)} />)}
          {ruled && <div className="mut" style={{ fontSize: 12 }}>{ruled}</div>}
        </>);
      })()}
      {err && <div className="sub" style={{ color: "var(--red)" }}>{err}</div>}
    </div>
  );
}
