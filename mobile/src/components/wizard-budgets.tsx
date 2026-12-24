// "Set your budgets" for a household that chose to enter things itself.
// The automatic path pre-fills the full planner from history; this one
// starts a first visit blank, because "I'll enter them myself" was the
// answer, and offers the history's suggestion as a chip beside each field
// — one tap to take it, nothing taken unasked.
//
// A budget the household saved (planSaved — never the first-run seed the
// server may have stored) is shown, never hidden
// behind blank boxes: a blank box would otherwise save as $0 and wipe a
// figure the person could not see. For the same reason a box left blank
// over a stored figure (the server's budgets_set — whoever chose it)
// keeps that figure rather than sending zero, and a box nobody changed
// is not sent again. The rules live in wizard-logic.ts so plain node can
// pin them.
//
// The wizard's Continue saves through `saveRef` and reads what it may do
// from `onContinue`: with figures stored and nothing changed it leaves
// and writes nothing.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Pressable, Text, TextInput, View } from "react-native";

import { ApiError, errText } from "../lib/api";
import { SETTINGS_SAVES, saveSettings } from "../lib/cache";
import { inputPhase, isPlanSavingsGoal, parseMoneyDraft, plannerWaits,
         SAVE_WAITS_FAILED, UNKNOWN_FIGURE } from "../lib/pure";
import { useSession } from "../lib/session";
import { C } from "../lib/theme";
import { type BudgetsContinue, keptBudget, MANUAL_BUDGET_WORDS,
         manualBudgetsBody, manualBudgetsPrefill, manualBudgetsRefusal,
         manualContinue, manualOverIncome, manualTouched }
  from "./wizard-logic";
import { TAP, ws } from "./wizard-ui";
import { Note } from "./ui";

const whole = (v: number) => `$${Math.round(v).toLocaleString("en-US")}`;

function Field({ label, value, onChange, suggestion, from, kept = 0 }: {
  label: string; value: string; onChange: (v: string) => void;
  suggestion?: number; from?: number; kept?: number;
}) {
  const sug = suggestion && suggestion > 0 ? Math.round(suggestion) : 0;
  return (
    <View style={{ gap: 4 }}>
      <Text style={{ color: C.text, fontSize: 14, fontWeight: "600" }}>
        {label}</Text>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8,
                     flexWrap: "wrap" }}>
        <TextInput style={[ws.input, { flexGrow: 1, minWidth: 120 }]}
                   value={value} onChangeText={onChange}
                   placeholder={kept > 0 ? `${whole(kept)} (kept)` : "$"}
                   placeholderTextColor={C.mut}
                   keyboardType="decimal-pad" accessibilityLabel={label} />
        {sug > 0 && (
          <Pressable accessibilityRole="button" onPress={() => onChange(String(sug))}
                     accessibilityHint="Use the suggestion from your history"
                     style={{ minHeight: TAP, justifyContent: "center",
                              paddingHorizontal: 12, borderRadius: 999,
                              borderWidth: 1, borderColor: C.border }}>
            <Text style={{ color: C.accent, fontSize: 12 }}>
              suggested {whole(sug)}{from ? ` from ${from} months` : ""}
            </Text>
          </Pressable>
        )}
      </View>
    </View>
  );
}

export function ManualBudgets({ viewer, onSaved, onContinue, saveRef }: {
  viewer: boolean; onSaved: (set: boolean) => void;
  /** what the wizard's Continue does now (manualContinue); null while
   *  the form has not opened */
  onContinue?: (c: BudgetsContinue | null) => void;
  /** the form's own save, for Continue: resolves true when a budget is
   *  stored afterwards */
  saveRef?: { current: (() => Promise<boolean>) | null };
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  const st = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const ob = useQuery({ queryKey: ["onboarding"],
    queryFn: () => client!.onboarding(), enabled: !!client });
  const sug = useQuery({ queryKey: ["budgets-suggest"],
    queryFn: () => client!.budgetsSuggest(), enabled: !!client });
  const [income, setIncome] = useState("");
  const [food, setFood] = useState("");
  const [other, setOther] = useState("");
  const [init, setInit] = useState(false);
  // what the boxes opened with: a box still holding it was not changed
  const [opened, setOpened] = useState({ income: "", food: "", other: "" });
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  useEffect(() => {
    if (init || !st.data || !ob.data) return;
    const p = manualBudgetsPrefill(ob.data, st.data);
    setIncome(p.income); setFood(p.food); setOther(p.other);
    setOpened(p);
    setInit(true);
  }, [init, st.data, ob.data]);

  const num = (v: string) => parseMoneyDraft(v) ?? 0;
  // figures are stored (the server's budgets_set), whoever chose them
  const hasBudget = !!ob.data && !!ob.data.budgets_set;
  const keepIncome = keptBudget(st.data?.budgeted_income_monthly, true);
  const keepFood = keptBudget(st.data?.food_monthly, hasBudget);
  const keepOther = keptBudget(st.data?.other_monthly, hasBudget);
  const eff = (v: string, kept: number) => (num(v) > 0 ? num(v) : kept);
  const s0 = sug.data?.suggestions;
  const months = sug.data?.months?.length ?? 0;
  // Bills come from the suggestion read: until it has answered there is
  // no Bills figure, no savings worked out from it, and no save (the
  // web's rule)
  const waits = plannerWaits(inputPhase(sug), "ready");
  const bills = sug.data ? (sug.data.avg_bills_monthly ?? null) : null;
  const savings = bills === null ? null
    : Math.round(eff(income, keepIncome) - bills
                 - eff(food, keepFood) - eff(other, keepOther));
  const save = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: async (): Promise<boolean> => {
      // the goals list is replaced wholesale on save: carry every other
      // goal through from the server's current copy, and keep the stored
      // Savings goal's own spelling and target. Whether figures are stored
      // is read fresh too — it decides whether a blank box keeps a figure
      // and whether an unchanged one is sent (manualBudgetsBody).
      // With nothing stored the body fills a blank box with zero and
      // sends every box. That read is as old as its answer, so the save
      // asks the server to write it only while still no budget is stored
      // (only_if_budget_unset); when another device stored one in
      // between, nothing is written and the body is built once more from
      // the fresh read, where a blank box keeps the stored figure (the
      // web's ManualBudgets). An older server ignores the key.
      for (let attempt = 0; ; attempt++) {
        const [cur, o] = await Promise.all([client!.settingsFull(),
                                            client!.onboarding()]);
        const others = (cur.savings_goals ?? [])
          .filter((g) => !isPlanSavingsGoal(g.name));
        const curGoal = (cur.savings_goals ?? [])
          .find((g) => isPlanSavingsGoal(g.name));
        const draft = { income, food, other };
        const { body, monthlyPlan } = manualBudgetsBody(
          draft, cur, !!o.budgets_set, bills, manualTouched(draft, opened));
        try {
          await saveSettings(qc, client!, {
            ...body,
            ...(o.budgets_set ? {} : { only_if_budget_unset: true }),
            savings_goals: [...others,
              { ...(curGoal ?? { name: "Savings", target: 0, tokens: [],
                                 start_balance: 0 }),
                monthly_plan: monthlyPlan }],
          }, cur);
          break;
        } catch (e) {
          if (attempt > 0 || !(e instanceof ApiError && e.status === 409
              && (e.body as { error?: unknown } | undefined)?.error
                 === "budget_set_meanwhile")) throw e;
        }
      }
      // "Saved" is only true when the step's own gate now passes; read it
      // back rather than assume, and hand the wizard the fresh answer
      const after = await client!.onboarding();
      qc.setQueryData(["onboarding"], after);
      return !!after.budgets_set;
    },
    onSuccess: (ok) => {
      // what is on screen is now what is stored
      setOpened({ income, food, other });
      setMsg(ok ? { text: "Saved — Continue below." }
        : { text: "Saved, but no food or everything-else budget is stored "
            + "yet — enter one above.", bad: true });
      qc.invalidateQueries({ queryKey: ["today"] });
      // the wizard marks the step from the read-back, never from the tap
      onSaved(ok);
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  // what the wizard's Continue does with the form as it stands
  const cont = !init || viewer ? null : manualContinue({
    stored: hasBudget, draft: { income, food, other }, opened, waits });
  const contKey = cont ? `${cont.action}|${cont.disabled}|${cont.hint ?? ""}`
    : "";
  useEffect(() => {
    onContinue?.(cont);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contKey]);
  useEffect(() => {
    if (!saveRef) return;
    saveRef.current = () => save.mutateAsync();
    return () => { saveRef.current = null; };
  });
  const overIncome = manualOverIncome(eff(income, keepIncome), savings);
  if (!init && ((!st.data && st.isError) || (!ob.data && ob.isError)))
    return (
      <View style={ws.body}>
        <Text style={ws.mut}>{SAVE_WAITS_FAILED}</Text>
        <Text style={{ color: C.accent }}
              onPress={() => { void st.refetch(); void ob.refetch(); }}>
          Try again</Text>
      </View>
    );
  if (!init) return <Text style={ws.mut}>loading…</Text>;
  // an edit makes the last save's line stale
  const edit = (set: (v: string) => void) => (v: string) => {
    set(v); setMsg(null);
  };
  return (
    <View style={ws.body}>
      <Field label={MANUAL_BUDGET_WORDS.income} value={income}
             onChange={edit(setIncome)} suggestion={s0?.income_monthly}
             kept={keepIncome} />
      <View style={[ws.row, { justifyContent: "space-between" }]}>
        <Text style={{ color: C.text, fontSize: 14 }}>Bills (approved)</Text>
        <Text style={{ color: C.text, fontSize: 14 }}>
          {bills === null ? UNKNOWN_FIGURE : whole(bills)}</Text>
      </View>
      <Field label="Food & drink" value={food} onChange={edit(setFood)}
             suggestion={s0?.food_monthly} from={months || undefined}
             kept={keepFood} />
      <Field label="Everything else" value={other} onChange={edit(setOther)}
             suggestion={s0?.other_monthly} kept={keepOther} />
      <View style={[ws.row, { justifyContent: "space-between" }]}>
        <Text style={{ color: C.text, fontSize: 14 }}>
          {MANUAL_BUDGET_WORDS.savings}</Text>
        <Text style={{ color: C.mut, fontSize: 14 }}>
          {savings === null ? UNKNOWN_FIGURE : whole(savings)}</Text>
      </View>
      <Text style={ws.mut}>{MANUAL_BUDGET_WORDS.savingsHelp}</Text>
      {/* only once income has a figure: before one is typed every plan
          is "over" an income of nothing */}
      {overIncome !== null && (
        <Text style={[ws.mut, { color: C.warn }]}>
          The plan is {whole(overIncome)} over income.</Text>
      )}
      {!viewer && (
        <Pressable accessibilityRole="button" style={[ws.btn, { alignSelf: "flex-start" },
                           (save.isPending || !!waits) && { opacity: 0.5 }]}
                   disabled={save.isPending || !!waits}
                   onPress={() => {
                     // over stored figures a blank box keeps its figure,
                     // so there is nothing to refuse
                     const refusal = hasBudget ? null
                       : manualBudgetsRefusal(food, other);
                     if (refusal) { setMsg({ text: refusal, bad: true }); return; }
                     save.mutate();
                   }}>
          <Text style={ws.btnText}>
            {save.isPending ? "Saving…" : "Save budgets"}</Text>
        </Pressable>
      )}
      {!viewer && waits && <Text style={ws.mut}>{waits}</Text>}
      {msg ? <Note bad={!!msg.bad} style={[ws.mut, { color: msg.bad ? C.warn : C.good }]}>
        {msg.text}</Note> : null}
    </View>
  );
}
