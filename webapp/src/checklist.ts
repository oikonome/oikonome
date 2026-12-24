// The Today page's first-run checklist — ONE definition, read by the
// checklist card, by the wizard's Done step (so what the card will say
// is shown before the wizard is left) and by Today's decision to show
// the card at all. Each step is a fact about the household's data, never
// a wizard mark: a step the wizard was walked past with nothing done
// stays open here, which is the point. Mobile keeps the same list in
// components/wizard-logic.ts (checklistSteps).
import type { Onboarding } from "./api/client";
import { parseMoneyDraft, PLANNER_BILLS_FAILED } from "./moneymath.ts";

export type ChecklistStep = {
  key: "accounts" | "history" | "bills" | "budgets" | "checking";
  done: boolean; title: string; text: string; to: string; label: string;
};

/** A household with no checking account at all (cards or savings only)
 *  has nothing to pin, so the step must not hold the checklist open
 *  forever. An older server that omits the candidates is not known to
 *  have none: there only the pin counts. */
function checkingDone(data: Onboarding): boolean {
  if (data.primary_checking_set) return true;
  // with no account at all nothing was picked or ruled out, so the step
  // is not ticked before one exists
  return data.accounts > 0 && Array.isArray(data.checking_candidates)
    && data.checking_candidates.length === 0;
}

export function checklistSteps(data: Onboarding, hosted?: boolean):
  ChecklistStep[] {
  return [
    {
      key: "accounts",
      done: data.accounts > 0,
      title: "Connect your bank — or add an account",
      // hosted connects through Plaid — a hosted account has no way to use
      // SimpleFIN, so it must never be pointed at one
      text: hosted
        ? "Sign in to your bank once and transactions, balances and cards flow in automatically. Prefer not to connect? A manual account plus file imports works completely."
        : "SimpleFIN pulls everything automatically (hourly by default). No aggregator? A manual account plus file imports works completely.",
      to: "/accounts", label: "Accounts",
    },
    {
      key: "history",
      done: data.transactions > 0,
      title: "Bring in your history",
      text: "CSV, OFX/QFX, QIF, PDF statements, or Mint / YNAB / Monarch / Copilot / Simplifi exports. The more history, the smarter the bill detection.",
      to: "/import", label: "Import",
    },
    {
      key: "bills",
      done: data.bills > 0,
      title: "Find your recurring bills",
      text: "One click proposes every bill and paycheck it can prove from your ledger — approve what's right, reject what isn't.",
      to: "/bills", label: "Bills & Income",
    },
    {
      key: "budgets",
      done: data.budgets_set,
      title: "Set your two budgets",
      text: "Food and everything-else, monthly. That's all the verdict needs to tell you every morning whether you're on track.",
      // the Budget page owns the plan — Settings has no budgets editor
      to: "/budget", label: "Budget",
    },
    // with two or more checking accounts the cash forecast guesses the
    // largest balance until one is pinned; the Today card offers the pick
    // under this step (Onboarding.tsx), Accounts keeps the switch
    {
      key: "checking",
      done: checkingDone(data),
      title: "Pick your primary checking",
      text: "The cash forecast anchors on it — the low point and the timeline both read from this one account. Tap the one your bills and paychecks run through.",
      to: "/accounts", label: "Accounts",
    },
  ];
}

/** Has the household saved a budget plan itself? The server's
 *  budgets_saved_by_user: never true for the first-run seed the server
 *  stores on its own once a month has closed, which budgets_set counts.
 *  The setup wizard opens on the saved plan only then. An older server
 *  without the field answers with budgets_set, the rule this replaces
 *  (specs/wizard-budgets-refine.md, "Who saved the plan"). Mobile keeps
 *  the same rule in components/wizard-logic.ts. */
export function planSaved(data: Pick<Onboarding, "budgets_set">
                          & { budgets_saved_by_user?: boolean }): boolean {
  return !!(data.budgets_saved_by_user ?? data.budgets_set);
}

/** The wizard's budgets step is kept — Continue may leave it, and Done
 *  reports its figures: the household saved a plan, and the plan holds
 *  a budget (budgets_set, the verdict's own gate). */
export function budgetsStepKept(data: Pick<Onboarding, "budgets_set">
                                & { budgets_saved_by_user?: boolean }):
  boolean {
  return planSaved(data) && !!data.budgets_set;
}

// ---- the wizard's budgets step, decided without a screen. Mobile keeps
// the same rules in components/wizard-logic.ts; the pure-logic suite
// runs every case against both copies. ----

const draftNum = (v: string) => parseMoneyDraft(v) ?? 0;

/** The stored figures the manual budgets step reads and writes. */
export type StoredBudgets = {
  food_monthly?: number | null; other_monthly?: number | null;
  budgeted_income_monthly?: number | null;
};

/** What a box left blank (or at zero) resolves to: the stored figure
 *  when there is a budget to protect, else nothing. `protect` is the
 *  server's budgets_set — figures are stored, whoever chose them; under
 *  a month of history the settings view carries a provisional seed that
 *  is stored nowhere, and that is not counted as kept. */
export function keptBudget(stored: number | null | undefined,
                           protect: boolean): number {
  return protect && stored && stored > 0 ? stored : 0;
}

/** The refusal shown when Save is tapped with no budget in the boxes. A
 *  budget is food or everything-else above zero — the verdict's own test
 *  of "the household has one". */
export function manualBudgetsRefusal(food: string, other: string):
    string | null {
  return draftNum(food) <= 0 && draftNum(other) <= 0
    ? "Enter a food or everything-else budget, or tap a suggestion."
    : null;
}

/** The three boxes of the manual budgets step, as typed. */
export type ManualDraft = { income: string; food: string; other: string };

/** Which boxes the person changed since the step opened: a box that
 *  still holds what it opened with was only looked at. */
export function manualTouched(draft: ManualDraft, opened: ManualDraft):
    { income: boolean; food: boolean; other: boolean } {
  return { income: draft.income.trim() !== opened.income.trim(),
           food: draft.food.trim() !== opened.food.trim(),
           other: draft.other.trim() !== opened.other.trim() };
}

/** The fields the manual budgets save sends, and the Savings goal's
 *  monthly plan computed from the figures that will actually stand.
 *  `hasBudget` is the server's budgets_set, read fresh at save time:
 *  figures are stored. Over stored figures only the boxes the person
 *  changed are sent — a box that opened with the stored figure and was
 *  left alone is not re-sent, and a blank or zero one is left out so the
 *  server keeps that figure. With nothing stored there is nothing to
 *  protect: every figure is written, a blank as none, so a typed Food
 *  never leaves Everything else to be filled in unseen. Income at zero
 *  means "not set" to the server either way, so a blank one is always
 *  left out and a stored figure stands. The Savings plan counts, for
 *  every box that is not sent, the stored figure in `stored` (read fresh
 *  at save time), never what the box happened to open with. `touched`
 *  left out reads every box as changed. `bills` null: the read it comes from has not
 *  answered, and a Savings plan worked out without it is refused rather
 *  than saved as if bills were $0. Mobile keeps the same rule in
 *  components/wizard-logic.ts. */
export function manualBudgetsBody(
  draft: ManualDraft, stored: StoredBudgets, hasBudget: boolean,
  bills: number | null,
  touched: { income: boolean; food: boolean; other: boolean } =
    { income: true, food: true, other: true },
): { body: Record<string, number>; monthlyPlan: number } {
  if (bills === null) throw new Error(PLANNER_BILLS_FAILED);
  const body: Record<string, number> = {};
  const put = (key: string, v: string, s: number | null | undefined,
               changed: boolean) => {
    if (draftNum(v) > 0) {
      if (changed || !hasBudget) {
        body[key] = draftNum(v);
        return draftNum(v);
      }
      // left alone over stored figures: it is not sent, so the figure
      // that stands is the stored one as read now, which another save
      // may have moved since the box opened
      return keptBudget(s, true) || draftNum(v);
    }
    if (!hasBudget) body[key] = 0;
    return keptBudget(s, hasBudget);
  };
  const sendsIncome = draftNum(draft.income) > 0
    && (touched.income || !hasBudget);
  if (sendsIncome) body.budgeted_income_monthly = draftNum(draft.income);
  // an income left alone is not sent either: the stored one stands
  const inc = sendsIncome ? draftNum(draft.income)
    : keptBudget(stored.budgeted_income_monthly, true)
      || draftNum(draft.income);
  const f = put("food_monthly", draft.food, stored.food_monthly,
                touched.food);
  const ot = put("other_monthly", draft.other, stored.other_monthly,
                 touched.other);
  return { body, monthlyPlan: Math.max(0, Math.round(inc - bills - f - ot)) };
}

/** Why Continue waits on the budgets step with nothing to keep. */
export const BUDGETS_NEED_FIGURE = "Type a figure, or skip this step.";

/** What the budgets step's Continue does. "advance" leaves the step
 *  with nothing written; "save" writes first and leaves only when the
 *  write stored a budget. */
export type BudgetsContinue = { action: "advance" | "save";
                                disabled: boolean; hint?: string };

/** Continue on the manual form. Figures already stored (`stored`, the
 *  server's budgets_set) and no box changed: it leaves and saves
 *  nothing. A changed box: it saves the changed boxes, then leaves.
 *  Nothing stored: it saves what was typed, and waits only while food
 *  and everything else are both blank or zero. `waits` is the form's own
 *  reason a save cannot run yet (its bills figure has not loaded). */
export function manualContinue(o: {
  stored: boolean; draft: ManualDraft; opened: ManualDraft;
  waits?: string | null;
}): BudgetsContinue {
  const t = manualTouched(o.draft, o.opened);
  const changed = t.income || t.food || t.other;
  if (o.stored && !changed) return { action: "advance", disabled: false };
  if (!o.stored && manualBudgetsRefusal(o.draft.food, o.draft.other))
    return { action: "save", disabled: true, hint: BUDGETS_NEED_FIGURE };
  if (o.waits) return { action: "save", disabled: true, hint: o.waits };
  return { action: "save", disabled: false };
}

/** Continue on the planner. A kept plan (budgetsStepKept) with nothing
 *  changed on screen: it leaves and saves nothing. Otherwise it runs the
 *  planner's own whole save — the figures the screen opened with are the
 *  suggestion a first run accepts, so they never hold it shut. It waits
 *  only while the planner cannot save (`waits`: a figure still loading)
 *  or holds no food or everything-else figure above zero. */
export function plannerContinue(o: {
  kept: boolean; dirty: boolean; hasFigure: boolean; waits?: string | null;
}): BudgetsContinue {
  if (o.kept && !o.dirty) return { action: "advance", disabled: false };
  if (o.waits) return { action: "save", disabled: true, hint: o.waits };
  if (!o.hasFigure)
    return { action: "save", disabled: true, hint: BUDGETS_NEED_FIGURE };
  return { action: "save", disabled: false };
}

/** Continue's save on the planner, decided at the tap. The screen said
 *  "save" from what it last read; `keptNow` is budgetsStepKept of
 *  /api/onboarding read again at that moment. Nothing changed on screen
 *  and a plan kept now: someone else in the household saved one since
 *  the screen opened, and the figures here are only the suggestion — it
 *  writes nothing and the stored plan stands. Figures the person changed
 *  are saved as always. Mobile keeps the same rule in
 *  components/wizard-logic.ts. */
export function plannerContinueWrites(o: {
  dirty: boolean; keptNow: boolean;
}): boolean {
  return o.dirty || !o.keptNow;
}

/** The line that closes the budgets step's opening words. */
export const BUDGETS_CLOSING =
  "Your daily number counts everyday spending, not bills.";

/** The budgets step's opening words, from what the server says is
 *  there. Nothing connected (no bank, no imported rows): type two
 *  figures. A bank linked with under a month of history: the figures on
 *  screen are early ones. Only when whole months stand behind the
 *  figures, and the planner filled them in, are they called pre-filled
 *  from real data. `history` is the suggestion read
 *  (not_enough_history, history_scaled); null while it has not answered.
 *  `kept` is a plan the household saved: the screen shows that, not
 *  history. Mobile keeps the same words in
 *  components/wizard-logic.ts. */
export function budgetsStepBlurb(o: {
  mode: "auto" | "manual" | null;
  connected: boolean | null;
  kept: boolean;
  history: { not_enough_history?: boolean; history_scaled?: boolean }
    | null | undefined;
}): string {
  const plain = "Your monthly plan: income and bills from the last step, "
    + "a figure for each kind of spending, and what's left as savings. ";
  if (o.kept) return plain + BUDGETS_CLOSING;
  if (o.connected === false)
    return "Type what you spend each month on food and on everything "
      + "else, or skip this until a bank is linked.";
  if (o.connected === null || !o.history) return plain + BUDGETS_CLOSING;
  if (o.history.not_enough_history)
    return "Your bank's history is still arriving. Type what you spend "
      + "each month on food and on everything else, or skip this step.";
  if (o.history.history_scaled)
    return "Your bank's history is still arriving. These are early "
      + "figures — change them or type your own.";
  if (o.mode === "manual")
    return plain + "The figures start blank — tap a suggestion from your "
      + "history to use it. " + BUDGETS_CLOSING;
  return "Your monthly plan, pre-filled from your real data: income and "
    + "bills from the last step, a figure for each kind of spending from "
    + "your history, and what's left as savings. " + BUDGETS_CLOSING;
}

/** The bills step's name and its two answers, by the same words on the
 *  phone and the web: each answer says what it decides. */
export const BILLS_STEP_LABEL = "Bills & paychecks";
export const BILLS_STEP_QUESTION =
  "Bills & paychecks — how do you want to set them up?";
export const SETUP_CHOICE_TITLES = {
  auto: "Find them for me, I'll adjust",
  manual: "I'll enter them myself — bills and budget start blank",
} as const;

/** The manual budgets form's labels. */
export const MANUAL_BUDGET_WORDS = {
  income: "Take-home pay per month",
  savings: "Left for savings",
  savingsHelp: "Saved as your Savings goal.",
} as const;

/** "The plan is $X over income", only once income has a figure: before
 *  one is typed every plan is "over" an income of nothing. */
export function manualOverIncome(income: number, savings: number | null):
    number | null {
  return income > 0 && savings !== null && savings < 0 ? -savings : null;
}

/** Is any step still open? Today shows the card while one is. */
export function checklistOpen(data: Onboarding): boolean {
  return checklistSteps(data).some((s) => !s.done);
}

/** The Done step's one-line account of the checklist: "5/5 done", or
 *  what is still open, by name, so the person leaves the wizard knowing
 *  what the Today page will ask next. */
export function checklistSummary(data: Onboarding): string {
  const steps = checklistSteps(data);
  const open = steps.filter((s) => !s.done);
  if (!open.length) return `${steps.length}/${steps.length} done`;
  return `${steps.length - open.length}/${steps.length} done — still open: `
    + open.map((s) => s.title.replace(/ — .*$/, "")).join(", ");
}

/** How many checklist steps are still open; null while the setup state
 *  is unread. */
export function checklistLeft(data: Onboarding | null | undefined):
    number | null {
  return data ? checklistSteps(data).filter((s) => !s.done).length : null;
}

/** The Done step's heading: "Done" only when nothing on the checklist is
 *  open; with steps left it counts them, so the heading never contradicts
 *  the list under it. Unread setup state claims nothing either way.
 *  Mobile keeps the same words in components/wizard-logic.ts. */
export function finishTitle(open: number | null): string {
  if (open === null) return "Last step";
  if (open === 0) return "Done";
  return `Almost there — ${open} ${open === 1 ? "thing" : "things"} left`;
}

/** The Done step's opening: "That's everything" only when nothing is
 *  open; with steps left the sentence says where they wait. */
export function finishLead(open: number | null): string {
  return (open === 0 ? "That's everything. " : "")
    + "The Today page carries your daily verdict from here on"
    + (open ? " and keeps the list of what is left" : "");
}

/** A progress dot's class: the step on screen, one finished, one walked
 *  past with "Skip this step" (drawn hollow, never as finished), or one
 *  not reached. `mark` is the server's wizard_steps value. */
export function wizardDot(mark: unknown, current: boolean):
    "on" | "done" | "skipped" | "" {
  if (current) return "on";
  return mark === "skipped" ? "skipped" : mark ? "done" : "";
}

/** The bills step's opening sentence. "Your history is in" is said only
 *  when transactions arrived; a household that skipped connecting is told
 *  there is nothing to read yet instead. */
export function billsQuestionBlurb(transactions: number | null | undefined):
    string {
  return (transactions ?? 0) > 0
    ? "Your history is in. Oikonome can read it and propose your "
      + "recurring bills, paychecks and a starting budget — or you can "
      + "enter them yourself."
    : "No transactions are in yet, so there is nothing to find bills "
      + "from. You can enter your bills and paychecks yourself now, or "
      + "have them found later, once an account is connected or a file "
      + "is imported.";
}

/** The wizard's bills step leaves either done or, with proposals still
 *  pending, skipped — so the Today checklist and the wizard's own marks
 *  agree. The button says which. */
export function billsContinue(pending: number):
  { label: string; state: "done" | "skipped"; hint?: string } {
  if (pending <= 0) return { label: "Continue →", state: "done" };
  return {
    label: `Leave ${pending} pending →`, state: "skipped",
    hint: `${pending} proposal${pending === 1 ? "" : "s"} still await`
      + " your approve or dismiss — this step finishes when none are left",
  };
}

/** The connect step's way out when the primary checking is a question:
 *  with two or more eligible checking accounts and no pin, the step asks
 *  before it is left; with one, the server pins it on the way out. */
export function connectDoneHint(candidates: number, pinned: boolean):
  string | undefined {
  return candidates > 1 && !pinned
    ? "pick your primary checking below" : undefined;
}
