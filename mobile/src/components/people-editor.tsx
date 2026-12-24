// Whose a charge is, on its detail screen (the web's People panel under a
// row): the server's words for the answer and each split line's, and a
// hand edit — one person, Shared, or a split by percent. The phone decides
// nothing: it sends what was typed and shows the server's answer, or its
// refusal in its own words (a split not adding to exactly 100 is refused,
// never evened out).
import { useState } from "react";
import { Pressable, StyleSheet, Text, TextInput, View } from "react-native";

import { errText, RowPeople, SharePart, Txn } from "../lib/api";
import { byPersonChanged, usePeople } from "../lib/people";
import { alwaysWords, existingWords, findRule, partsForServer, partsWords,
         shortcutCategory, splitProblem } from "../lib/person-rules";
import { catLabel } from "../lib/pure";
import { PersonRuleForm, RULES_KEY } from "./person-rules";
import { useSession } from "../lib/session";
import { useDemo } from "../lib/viewer";
import { C } from "../lib/theme";
import { offlineGrey } from "./offline";
import { Card, Note } from "./ui";
import { useQuery, useQueryClient } from "@tanstack/react-query";

// the picker's value for Shared: a person's id is never this
const SHARED = "shared";

/** One part of a page's by-person figures (Spending, Budget), as the
 *  server lists it: the household's people in its order, then Shared. */
export type ByPersonPart = {
  member: string | null; name: string; colour: string | null;
  total: number; unplaced: boolean; note: string | null;
};

export const partKey = (p: ByPersonPart) => p.member ?? SHARED;

export function PersonDot({ colour }: { colour: string | null }) {
  return <View style={[s.dot, { backgroundColor: colour ?? C.mut }]} />;
}

/** Whose a bill's payments are, as a chip beside its name on the Bills
 *  list: each part's dot in its person's colour and its name, joined as
 *  the server's label joins them. The words are the server's; the web
 *  twin is PartsChip in webapp/src/components/PeoplePanel.tsx. */
export function PartsChip({ parts, words }: {
  parts: { name: string; colour?: string | null }[]; words: string;
}) {
  return (
    <View style={s.tag} accessibilityLabel={words}>
      {parts.map((p, i) => (
        <View key={i} style={s.tagPart}>
          {i > 0 && <Text style={s.tagText}>{" + "}</Text>}
          <PersonDot colour={p.colour ?? null} />
          <Text style={s.tagText} numberOfLines={1}>{p.name}</Text>
        </View>))}
    </View>
  );
}

/** The person picker of a page's by-person part: everyone, or one part
 *  the server listed. The figures it picks between are the server's cuts;
 *  the screen computes none. The web twin: webapp/src/components/
 *  PersonPicker.tsx. */
export function PersonPicker({ parts, value, onChange }: {
  parts: ByPersonPart[]; value: string; onChange: (v: string) => void;
}) {
  return (
    <View style={s.row}>
      {[{ key: "", name: "everyone" },
        ...parts.map((p) => ({ key: partKey(p), name: p.name }))].map((o) => (
        <Pressable key={o.key || "everyone"} accessibilityRole="button"
                   accessibilityState={{ selected: value === o.key }}
                   style={[s.chip, value === o.key && s.chipOn]}
                   onPress={() => onChange(o.key)}>
          <Text style={s.chipText}>{o.name}</Text>
        </Pressable>))}
    </View>);
}
type Part = { member: string; pct: string };

export default function PeopleEditor({ txn, viewer, offline, onDone }:
  { txn: Txn; viewer: boolean; offline: boolean;
    onDone: (people: RowPeople | null | undefined) => void }) {
  const { client } = useSession();
  const q = usePeople();
  const qc = useQueryClient();
  // the demo refuses the rules the "Always … for" shortcut saves
  const demo = useDemo();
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
  const rules = useQuery({ queryKey: RULES_KEY,
                           enabled: !!client && !!txn.people && !viewer,
                           queryFn: () => client!.peopleRules() });
  // older-server path: stands in for people — a row without the field
  // (or a server without GET /api/people) shows no card at all
  if (!txn.people || q.data === null) return null;
  const live = (q.data?.people ?? []).filter((p) => !p.archived);
  const lines = txn.people.lines ?? null;
  // a store receipt's lines are the receipt's reading, rewritten on every
  // match run: only the person's own split takes an answer per line
  const ownLines = lines && txn.split_source === "user" ? lines : null;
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
    run(client!.txnPeopleSet(txn.id, mode === "one"
      ? { member: who(one), ...(line ? { line } : {}) }
      : { people: partsForServer(parts), ...(line ? { line } : {}) }));
  };
  const chips = (value: string, onChange: (v: string) => void) => (
    <View style={s.row}>
      {[{ id: SHARED, name: "Shared" }, ...live].map((p) => (
        <Pressable key={p.id} accessibilityRole="button"
                   style={[s.chip, value === p.id && s.chipOn]}
                   onPress={() => onChange(p.id)}>
          <Text style={s.chipText}>{p.name}</Text>
        </Pressable>))}
    </View>);
  const choice = <T extends string | number>(value: T,
    opts: { v: T; label: string }[], onChange: (v: T) => void) => (
    <View style={s.row}>
      {opts.map((o) => (
        <Pressable key={String(o.v)} accessibilityRole="button"
                   style={[s.chip, value === o.v && s.chipOn]}
                   onPress={() => onChange(o.v)}>
          <Text style={s.chipText}>{o.label}</Text>
        </Pressable>))}
    </View>);
  return (
    <Card>
      <Text style={s.mut}>People</Text>
      <Text style={s.val}>{txn.people.words}</Text>
      {lines?.map((l) => (
        <Text key={l.line} style={s.mut}>line {l.line}: {l.words}</Text>))}
      {lines && !ownLines && (
        <Text style={s.mut}>These lines come from a store receipt, so the
          whole charge gets one answer.</Text>
      )}
      {!viewer && q.isSuccess && live.length === 0 && (
        <Text style={s.mut}>Add the household's people in Settings →
          Household to say whose a charge is.</Text>
      )}
      {!viewer && live.length > 0 && (
        <View style={{ gap: 8, marginTop: 8 }}>
          {ownLines && choice(line, [{ v: 0, label: "the whole charge" },
            ...ownLines.map((l) => ({ v: l.line, label: `line ${l.line}` }))],
            setLine)}
          {choice(mode, [{ v: "one" as const, label: "one person" },
                         { v: "split" as const, label: "split by percent" }],
                  setMode)}
          {mode === "one" ? chips(one, setOne) : (
            <>
              {parts.map((p, i) => (
                <View key={i} style={{ gap: 4 }}>
                  {chips(p.member, (v) => setParts(parts.map((x, j) =>
                    j === i ? { ...x, member: v } : x)))}
                  <View style={s.row}>
                    <TextInput style={s.input} keyboardType="decimal-pad"
                               accessibilityLabel={`percent ${i + 1}`}
                               value={p.pct} placeholder="0"
                               placeholderTextColor={C.mut}
                               onChangeText={(v) => setParts(parts.map(
                                 (x, j) => j === i ? { ...x, pct: v } : x))} />
                    <Text style={s.val}>%</Text>
                  </View>
                </View>))}
              {parts.length < 10 && (
                <Pressable accessibilityRole="button" style={s.btn}
                           onPress={() => setParts([...parts,
                             { member: SHARED, pct: "" }])}>
                  <Text style={s.btnText}>Add a person</Text>
                </Pressable>)}
            </>
          )}
          <View style={s.row}>
            <Pressable accessibilityRole="button" disabled={busy || offline}
                       style={[s.btn, offlineGrey(offline)]} onPress={save}>
              <Text style={s.btnText}>Save</Text>
            </Pressable>
            <Pressable accessibilityRole="button" disabled={busy || offline}
                       style={[s.btn, s.btnQuiet, offlineGrey(offline)]}
                       onPress={() => run(client!.txnPeopleClear(txn.id,
                                                                 line))}>
              <Text style={s.btnText}>Use the rules</Text>
            </Pressable>
          </View>
        </View>
      )}
      {!viewer && !demo && live.length > 0 && (() => {
        const picked: SharePart[] = mode === "one"
          ? [{ member: who(one), pct: 100 }]
          : partsForServer(parts);
        // a split that cannot be saved names no one: the form says why
        const unsaveable = mode === "split" && !!splitProblem(parts);
        const whoWords = unsaveable ? "this split"
          : partsWords(picked, (id) =>
              live.find((p) => p.id === id)?.name ?? "someone");
        // on a split charge, the picked line's category
        const category = shortcutCategory(txn.category, txn.split, lines,
                                          line);
        const shortcuts: { kind: "merchant" | "category"; key: string;
                           label: string }[] = [
          ...(txn.merchant_id ? [{ kind: "merchant" as const,
                                   key: txn.merchant_id,
                                   label: txn.payee }] : []),
          ...(category ? [{ kind: "category" as const, key: category,
                            label: catLabel(category) }] : [])];
        const open = shortcuts.find((x) => x.kind === always);
        const nameOf = (id: string) =>
          (q.data?.people ?? []).find((p) => p.id === id)?.name ?? "someone";
        const there = open && findRule(rules.data?.rules ?? [], open.kind,
                                       open.key, catLabel);
        return (<>
          {shortcuts.length > 0 && !open && (
            <View style={[s.row, { marginTop: 8 }]}>
              {shortcuts.map((x) => (
                <Pressable key={x.kind} accessibilityRole="button"
                           disabled={offline}
                           style={[s.chip, offlineGrey(offline)]}
                           onPress={() => { setRuled(null); setAlways(x.kind); }}>
                  <Text style={s.chipText}>{alwaysWords(whoWords, x.label)}</Text>
                </Pressable>))}
            </View>)}
          {open && (
            <PersonRuleForm key={`${open.kind}:${open.key}`} kind={open.kind}
              ruleKey={open.key} label={open.label}
              people={q.data?.people ?? []}
              rule={there} turnOn
              replacing={there ? existingWords(open.label,
                partsWords(there.people, nameOf), there.enabled) : undefined}
              initial={unsaveable ? undefined : picked}
              onDone={(w) => { setAlways(null); setRuled(w); }}
              onCancel={() => setAlways(null)} />)}
          {ruled ? <Text style={s.mut}>{ruled}</Text> : null}
        </>);
      })()}
      {err ? <Note bad style={{ color: C.bad, fontSize: 12 }}
                   onPress={() => setErr(null)}>{err}</Note> : null}
    </Card>
  );
}

const s = StyleSheet.create({
  mut: { color: C.mut, fontSize: 12 },
  val: { color: C.text, fontSize: 15, fontWeight: "600" },
  row: { flexDirection: "row", flexWrap: "wrap", gap: 6,
         alignItems: "center" },
  chip: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
          borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  chipOn: { borderColor: C.accent, backgroundColor: C.hover },
  chipText: { color: C.text, fontSize: 13 },
  dot: { width: 8, height: 8, borderRadius: 4, marginRight: 6 },
  tag: { flexDirection: "row", alignItems: "center", flexShrink: 0,
         borderWidth: 1, borderColor: C.border, borderRadius: 999,
         paddingHorizontal: 6, paddingVertical: 1 },
  tagPart: { flexDirection: "row", alignItems: "center" },
  tagText: { color: C.mut, fontSize: 11, fontWeight: "600" },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 16, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 14, fontWeight: "600" },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14, width: 80,
           paddingHorizontal: 10, paddingVertical: 6 },
});
