import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type MutableRefObject, type ReactNode, useEffect, useState }
  from "react";
import { api, errText } from "../api/client";
import { SETTINGS_SAVES, saveSettings } from "../api/cache";
import { type BudgetsContinue, keptBudget, MANUAL_BUDGET_WORDS,
         manualBudgetsBody, manualContinue, manualOverIncome, manualTouched,
         planSaved } from "../checklist";
import { inputPhase, isPlanSavingsGoal, parseMoneyDraft, plannerWaits,
         SAVE_WAITS_FAILED, UNKNOWN_FIGURE } from "../moneymath";

// The budgets step on the hand-entry path. The household said it would set
// its own numbers, so a first visit starts blank and the history-based
// suggestion sits beside it as a one-tap chip. Bills are the ones typed in
// the step before, evened out to a month, and savings is what is left — the
// same money model as the full planner, in four boxes.
//
// A budget the household saved (planSaved — never the first-run seed the
// server may have stored) is shown, never hidden
// behind blank boxes: a blank box would otherwise save as $0 and wipe a
// figure the person could not see. For the same reason a box left blank
// over a stored figure (the server's budgets_set — whoever chose it)
// keeps that figure rather than sending zero, and a box nobody changed is
// not sent again. The rules are checklist.ts's (manualBudgetsBody,
// manualContinue), the phone's own.
//
// The wizard's Continue saves through `saveRef` and reads what it may do
// from `onContinue`: with figures stored and nothing changed it leaves
// and writes nothing.

const whole = (n: number) => "$" + Math.round(n).toLocaleString();

/** The server refused a save sent with only_if_budget_unset: a budget
 *  was stored by the time it held the settings lock, and nothing was
 *  written. The error carries the reply as `409: {"detail": {...}}`. */
function budgetSetMeanwhile(e: unknown): boolean {
  const m = /^409:\s*([\s\S]*)$/.exec(e instanceof Error ? e.message : "");
  if (!m) return false;
  try {
    const j = JSON.parse(m[1]);
    return (j?.detail?.error ?? j?.error) === "budget_set_meanwhile";
  } catch { return false; }
}

export default function ManualBudgets({ onSaved, onContinue, saveRef }: {
  onSaved?: () => void;
  /** what the wizard's Continue does now (manualContinue); null while
   *  the form has not opened */
  onContinue?: (c: BudgetsContinue | null) => void;
  /** the form's own save, for Continue: resolves true when a budget is
   *  stored afterwards */
  saveRef?: MutableRefObject<(() => Promise<boolean>) | null>;
}) {
  const qc = useQueryClient();
  const s = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const ob = useQuery({ queryKey: ["onboarding"], queryFn: api.onboarding });
  const sug = useQuery({ queryKey: ["budgets-suggest"],
                         queryFn: api.budgetsSuggest });
  const [income, setIncome] = useState("");
  const [food, setFood] = useState("");
  const [other, setOther] = useState("");
  const [init, setInit] = useState(false);
  // what the boxes opened with: a box still holding it was not changed
  const [opened, setOpened] = useState({ income: "", food: "", other: "" });
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  // a plan this household already has — saved here, on the Budget page, or
  // before the wizard was restarted — comes back as it is stored; only a
  // household with no budget starts blank
  useEffect(() => {
    if (init || !s.data || !ob.data) return;
    if (ob.data.wizard_steps?.budgets === "done" || planSaved(ob.data)) {
      const str = (v: number | null | undefined) => (v && v > 0 ? String(v) : "");
      const o = { income: str(s.data.budgeted_income_monthly),
                  food: str(s.data.food_monthly),
                  other: str(s.data.other_monthly) };
      setIncome(o.income); setFood(o.food); setOther(o.other);
      setOpened(o);
    }
    setInit(true);
  }, [init, s.data, ob.data]);

  const num = (v: string) => parseMoneyDraft(v) ?? 0;
  // what a box left blank (or at zero) resolves to: the stored figure when
  // figures are stored (the server's budgets_set), else nothing. Under a
  // month of history the settings view carries a provisional seed that is
  // stored nowhere, and that is not counted as kept.
  const hasBudget = !!ob.data && !!ob.data.budgets_set;
  const keepIncome = keptBudget(s.data?.budgeted_income_monthly, true);
  const keepFood = keptBudget(s.data?.food_monthly, hasBudget);
  const keepOther = keptBudget(s.data?.other_monthly, hasBudget);
  const eff = (v: string, kept: number) => (num(v) > 0 ? num(v) : kept);
  // Bills come from the suggestion read: until it has answered there is
  // no Bills figure, no savings worked out from it, and no save
  const waits = plannerWaits(inputPhase(sug), "ready");
  const bills = sug.data ? sug.data.avg_bills_monthly : null;
  const savings = bills === null ? null
    : Math.round(eff(income, keepIncome) - bills
                 - eff(food, keepFood) - eff(other, keepOther));
  const overIncome = manualOverIncome(eff(income, keepIncome), savings);
  const n = sug.data?.months?.length ?? 0;
  const basis = n ? ` from ${n} month${n === 1 ? "" : "s"}` : "";
  const sugg = sug.data?.suggestions;

  const save = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: async (): Promise<boolean> => {
      // a savings plan worked out from a missing Bills figure is never saved
      if (bills === null) throw new Error(waits ?? SAVE_WAITS_FAILED);
      // the goals list is replaced wholesale on save: carry every other
      // goal through from the server's current copy, and keep the stored
      // Savings goal's own spelling and target. Whether figures are stored
      // is read fresh too — it decides whether a blank box keeps a figure
      // and whether an unchanged one is sent (manualBudgetsBody).
      // With nothing stored the body fills a blank box with zero and
      // sends every box, as a first budget is written. That read is as old
      // as its answer, so the save asks the server to write it only while
      // still no budget is stored (only_if_budget_unset); when another
      // device stored one in between, nothing is written and the body is
      // built once more from the fresh read, where a blank box keeps the
      // stored figure. An older server ignores the key.
      for (let attempt = 0; ; attempt++) {
        const [cur, o] = await Promise.all([api.settings(), api.onboarding()]);
        const others = (cur.savings_goals ?? [])
          .filter((g) => !isPlanSavingsGoal(g.name));
        const goal = (cur.savings_goals ?? [])
          .find((g) => isPlanSavingsGoal(g.name));
        const draft = { income, food, other };
        const built = manualBudgetsBody(draft, cur, !!o.budgets_set, bills,
                                        manualTouched(draft, opened));
        const body: Record<string, unknown> = { ...built.body };
        body.savings_goals = [...others,
          { ...(goal ?? { name: "Savings", target: 0, tokens: [],
                          start_balance: 0 }),
            monthly_plan: built.monthlyPlan }];
        if (!o.budgets_set) body.only_if_budget_unset = true;
        try {
          await saveSettings(qc, body, cur);
          break;
        } catch (e) {
          if (attempt > 0 || !budgetSetMeanwhile(e)) throw e;
        }
      }
      // "Saved" is only true when the step's own gate now passes; read it
      // back rather than assume, and hand the wizard the fresh answer
      const after = await api.onboarding();
      qc.setQueryData(["onboarding"], after);
      return !!after.budgets_set;
    },
    onSuccess: (ok) => {
      // what is on screen is now what is stored
      setOpened({ income, food, other });
      setMsg(ok ? { text: "Saved — Continue below." }
        : { text: "Saved, but no food or everything-else budget is stored "
            + "yet — enter one above.", bad: true });
      qc.invalidateQueries({ queryKey: ["onboarding"] });
      qc.invalidateQueries({ queryKey: ["today"] });
      onSaved?.();
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  // what the wizard's Continue does with the form as it stands
  const cont = !init ? null : manualContinue({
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
  const submit = () => {
    // a budget is food or everything-else above zero — the verdict's own
    // test of "the household has one", and the phone's rule for this step.
    // Over stored figures a blank box keeps its figure, so there is
    // nothing to refuse.
    if (!hasBudget && num(food) <= 0 && num(other) <= 0) {
      setMsg({ text: "Enter a food or everything-else budget, or tap a "
        + "suggestion.", bad: true });
      return;
    }
    save.mutate();
  };

  if (!init && ((!s.data && s.isError) || (!ob.data && ob.isError)))
    return (
      <p className="mut">{SAVE_WAITS_FAILED}{" "}
        <button type="button"
                onClick={() => { void s.refetch(); void ob.refetch(); }}>
          Try again</button></p>
    );
  if (!init) return <span className="mut">loading…</span>;
  // `name` is the field's spoken name: the label's words, without the
  // suggestion chip that shares its line
  const field = (label: ReactNode, name: string, val: string,
                 set0: (v: string) => void, suggestion?: number, kept = 0) => {
    // an edit makes the last save's line stale
    const set = (v: string) => { set0(v); setMsg(null); };
    return (
    <div className="wiz-field">
      <span>{label}
        {!!suggestion && suggestion > 0 && (
          <>{" "}<button type="button" className="wiz-chip"
              title="use the suggestion"
              onClick={() => set(String(Math.round(suggestion)))}>
            suggested {whole(suggestion)}{basis}</button></>)}
      </span>
      <input aria-label={name} inputMode="decimal"
             placeholder={kept > 0 ? `${whole(kept)} (kept)` : "$"}
             value={val} onChange={(e) => set(e.target.value)} />
    </div>
    );
  };
  return (
    <div>
      {field(MANUAL_BUDGET_WORDS.income, MANUAL_BUDGET_WORDS.income,
             income, setIncome,
             sugg?.income_monthly, keepIncome)}
      <div className="wiz-field">
        <span>Bills (approved)</span>
        <input value={bills === null ? UNKNOWN_FIGURE : whole(bills)} disabled
               aria-label="Bills per month" />
      </div>
      {field(<b>Food &amp; drink</b>, "Food & drink", food, setFood,
             sugg?.food_monthly,
             keepFood)}
      {field(<b>Everything else</b>, "Everything else", other, setOther,
             sugg?.other_monthly, keepOther)}
      <div className="wiz-field">
        <span>{MANUAL_BUDGET_WORDS.savings}{" "}
          <small className="mut">{MANUAL_BUDGET_WORDS.savingsHelp}</small>
        </span>
        <input value={savings === null ? UNKNOWN_FIGURE : whole(savings)}
               disabled aria-label={MANUAL_BUDGET_WORDS.savings} />
      </div>
      {/* only once income has a figure: before one is typed every plan
          is "over" an income of nothing */}
      {overIncome !== null && (
        <p className="neg" style={{ fontSize: 13, margin: ".3rem 0 0" }}>
          The plan is {whole(overIncome)} over income.</p>)}
      <div style={{ marginTop: ".6rem", display: "flex", gap: ".6rem",
                    alignItems: "center", flexWrap: "wrap" }}>
        <button className="pri" disabled={save.isPending || !!waits}
                onClick={submit}>
          {save.isPending ? "saving…" : "Save budgets"}</button>
        {waits && <span className="mut">{waits}</span>}
        {msg && <span className={msg.bad ? "neg" : "mut"}>{msg.text}</span>}
      </div>
    </div>
  );
}
