// The setup wizard's decisions that need no screen: the step list, the
// history pills, the Adjust form's diff and the Done step's summary
// lines. Kept free of React Native so plain node can test them
// (scripts/pure-logic-tests.mjs) — the words here are the web wizard's,
// and a test pins each one.
import { cadencePick, keptDay, TWICE_A_MONTH } from "../lib/monthdays.ts";
import { cadenceWords, money, numv, parseMoneyDraft,
         PLANNER_BILLS_FAILED } from "../lib/pure.ts";

export type WizardStep =
  "appearance" | "connect" | "bills" | "budgets" | "email" | "finish";

// Six steps on every instance. Mail delivery is a choice every household
// makes (email, push, who receives it), so the email step is no longer a
// self-host-only SMTP detour; a self-hosted instance only adds one line
// about its outbound mail account. MUST mirror the web's step keys — the
// done/skipped marks are shared, and a wizard started in a browser
// resumes here at the same step.
export const WIZARD_STEPS: WizardStep[] =
  ["appearance", "connect", "bills", "budgets", "email", "finish"];

/** What Settings → Restart sends: every step mark the server keeps,
 *  cleared, so the restarted wizard opens on its first step rather than
 *  skipping one whose mark survived. */
export function wizardRestartMarks(): Record<string, null> {
  // built from the step list, so a step added later is cleared too; sync
  // and import are older steps the server still keeps marks for
  const marks: Record<string, null> = { sync: null, import: null };
  for (const k of WIZARD_STEPS) marks[k] = null;
  return marks;
}

/** The history gate fails open only when the import status could never be
 *  read. A background poll that fails keeps its last answer, which still
 *  says history is arriving, so opening on it would seed bills and the
 *  budget from the first month alone. */
export function backfillFailsOpen(
  q: { isError: boolean; data?: unknown },
): boolean {
  return q.isError && q.data === undefined;
}

export type ThemeChoice = "auto" | "light" | "dark";
export const THEME_LABEL: Record<ThemeChoice, string> =
  { auto: "Auto", light: "Light", dark: "Dark" };

/** The Appearance step's pre-selection: the theme the household pinned,
 *  or Auto when it never chose one — Auto is the default now, so a new
 *  household starts on it rather than on dark. */
export function wizardThemeChoice(stored: unknown): ThemeChoice {
  return stored === "light" || stored === "dark" ? stored : "auto";
}

export type HistoryMonths = 1 | 3 | 6 | 12 | null;

/** The Connect step's "How much history should come in?" pills, in the
 *  web's order; null is "Everything available", the default. */
export const HISTORY_CHOICES: [HistoryMonths, string][] = [
  [1, "Last month"], [3, "3 months"], [6, "6 months"], [12, "1 year"],
  [null, "Everything available"],
];

/** A stored history_months as one of the pills. Anything the pills do
 *  not offer reads as Everything, the server's own default. */
export function historyMonthsOf(v: unknown): HistoryMonths {
  return v === 1 || v === 3 || v === 6 || v === 12 ? v : null;
}

/** The pill's words mid-sentence ("2 connected · 6 months"). */
export function historyPhrase(m: HistoryMonths): string {
  const hit = HISTORY_CHOICES.find(([v]) => v === m);
  const label = hit ? hit[1] : "Everything available";
  return label.charAt(0).toLowerCase() + label.slice(1);
}

/** Is a bank's window narrower than the household's choice? A bank
 *  linked with a shorter window keeps it (Plaid fixes the window when
 *  the Item is created), so a wider choice made afterwards reaches that
 *  bank only through a relink. null = everything. The web's
 *  HistoryChoice.windowNarrower. */
export function windowNarrower(linked: HistoryMonths | undefined,
                               household: HistoryMonths | undefined): boolean {
  if (linked === null || linked === undefined) return false;
  return household === null || household === undefined || linked < household;
}

/** A linked bank a wider choice does not reach, which its row can relink:
 *  a removed link, or one an export brought back without its bank sign-in,
 *  has nothing to relink (the server refuses it) and is linked afresh.
 *  The web's HistoryChoice.tsx keeps the same rule. */
export function shortOfHistory(c: {
  aggregator?: string | null; status?: string | null;
  status_kind?: string; history_months?: HistoryMonths | null;
}, household: HistoryMonths | null | undefined): boolean {
  return c.aggregator === "plaid" && c.status_kind !== "gone"
    && (c.status || "") !== "reaped"
    && windowNarrower(c.history_months, household);
}

/** The row's words for a bank's own window ("history: last month"). */
export function historyRowNote(m: HistoryMonths | undefined): string {
  return `history: ${historyPhrase(m ?? null)}`;
}

/** The manual add form's cadences — the four the web's form offers, in
 *  the server's FREQ:interval wire format, never the words. */
export const MANUAL_CADENCES: [string, string][] = [
  ["MONTHLY:1", "monthly"], ["WEEKLY:1", "weekly"],
  ["WEEKLY:2", "every 2 weeks"], ["YEARLY:1", "yearly"],
];

export function ordinal(n: number): string {
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return `${n}th`;
  return `${n}${({ 1: "st", 2: "nd", 3: "rd" } as Record<number, string>)[
    n % 10] ?? "th"}`;
}

/** The day of the month a YYYY-MM-DD falls on, or null. */
export function dueDayOf(iso: string | null | undefined): number | null {
  if (!iso || !/^\d{4}-\d{2}-\d{2}/.test(iso)) return null;
  return Number(iso.slice(8, 10)) || null;
}

/** A typed due day, 1–31, or null when it is not one. */
export function parseDueDay(s: string): number | null {
  const t = s.trim();
  if (!/^\d{1,2}$/.test(t)) return null;
  const n = Number(t);
  return n >= 1 && n <= 31 ? n : null;
}

const pad = (n: number) => String(n).padStart(2, "0");

/** The next date a bill due on `day` falls on, counting today: the bill
 *  save takes a date, the form asks for a day of the month. A day the
 *  month lacks (the 31st in April) lands on the month's last day, as the
 *  server's own month rollover does. */
export function nextDueForDay(day: number, todayIso: string): string {
  const y = Number(todayIso.slice(0, 4));
  const m = Number(todayIso.slice(5, 7));
  const d = Number(todayIso.slice(8, 10));
  const last = (yy: number, mm: number) => new Date(yy, mm, 0).getDate();
  let yy = y, mm = m;
  if (Math.min(day, last(y, m)) < d) {
    mm = m === 12 ? 1 : m + 1;
    yy = m === 12 ? y + 1 : y;
  }
  return `${yy}-${pad(mm)}-${pad(Math.min(day, last(yy, mm)))}`;
}

/** What the hand-entry form sends for a due day: the next date it falls on
 *  and, for a monthly cadence, the day itself. The date alone would lose it:
 *  the 31st asked for in February is dated the 28th, and the server would
 *  read the bill as due on the 28th of every month. */
export function dueDayFields(cadence: string, day: number, todayIso: string):
    { next_due: string; by_month_day?: number[] } {
  return { next_due: nextDueForDay(day, todayIso),
           ...(cadence.startsWith("MONTHLY:") ? { by_month_day: [day] } : {}) };
}

/** A proposal's cadence as the select value the bill forms use, or null
 *  when it has none to edit (an envelope pools by month, no cycle). */
export function proposalCadenceValue(p: {
  frequency?: string | null; interval?: number | null;
  bill_type?: string | null;
  by_month_day?: number[] | null }): string | null {
  if (!p.frequency || p.bill_type === "envelope") return null;
  const n = p.interval && p.interval > 0 ? p.interval : 1;
  return cadencePick(`${p.frequency.toUpperCase()}:${n}`, p.by_month_day);
}

/** Whether a bill on this cadence has a day of the month to set. Only
 *  monthly and yearly bills are anchored to one; a weekly or daily cycle
 *  repeats every so many days, which a day of the month does not pin, a
 *  one-time bill has a date rather than a day, and an envelope (or a
 *  proposal with no cadence) has no due date at all. */
export function cadenceTakesDueDay(cadence: string | null | undefined):
    boolean {
  const freq = (cadence ?? "").split(":")[0].toUpperCase();
  return freq === "MONTHLY" || freq === "YEARLY";
}

/** Whether a finder offer can be adjusted before it is approved. Only an
 *  offer to ADD a bill or income has fields of its own; a fee, merchant,
 *  removal or amount-change offer changes a bill that already exists, and
 *  the server refuses an adjust on any of them. Those keep Approve and
 *  Dismiss, as on the web. */
export function proposalAdjustable(p: { kind?: string | null }): boolean {
  return p.kind === "add";
}

/** One setting's saves, one at a time, the last tap winning.
 *
 *  Two saves of the same setting sent together race on the server: the
 *  one that commits last wins, which need not be the one tapped last, so
 *  the stored value can differ from the screen — and the history window
 *  is what a bank link's token is minted from, for good. So a tap made
 *  while a save is in flight waits behind it, and a later tap replaces
 *  any tap still waiting: at most one request is ever in flight and the
 *  last one sent is the last one tapped. `settled` runs once the queue
 *  drains, for that last value only — an earlier save's failure is moot,
 *  because the one after it rewrites the setting. */
export function latestWins<T>(
  send: (v: T) => Promise<unknown>,
  hooks: { busy?: (b: boolean) => void;
           settled?: (v: T, failed: boolean, error?: unknown) => void } = {},
): { save: (v: T) => void; pending: () => boolean } {
  let inFlight = false;
  let waiting: { v: T } | null = null;
  const run = (v: T) => {
    inFlight = true;
    hooks.busy?.(true);
    let p: Promise<unknown>;
    try { p = Promise.resolve(send(v)); } catch (e) { p = Promise.reject(e); }
    p.then(() => done(v, false), (e) => done(v, true, e));
  };
  const done = (v: T, failed: boolean, error?: unknown) => {
    inFlight = false;
    if (waiting) {
      const next = waiting.v;
      waiting = null;
      run(next);
      return;
    }
    hooks.busy?.(false);
    hooks.settled?.(v, failed, error);
  };
  return {
    save: (v: T) => { if (inFlight) waiting = { v }; else run(v); },
    pending: () => inFlight,
  };
}

export type AdjustForm = { name: string; amount: string; cadence: string;
                           dueDay: string };
export type ProposalAdjust = { name?: string; amount?: number;
                               cadence?: string; due_day?: number;
                               by_month_day?: number[] };

/** What the Adjust form changed, as the approve's `adjust` — only the
 *  fields the person actually moved, so an untouched field keeps the
 *  finder's own value (and its evidence) exactly. */
export function adjustOf(
  p: { payee: string; amount: number; next_due?: string | null;
       frequency?: string | null; interval?: number | null;
       bill_type?: string | null; by_month_day?: number[] | null },
  f: AdjustForm,
): { adjust: ProposalAdjust } | { error: string } {
  const out: ProposalAdjust = {};
  const name = f.name.trim();
  if (!name) return { error: "Give it a name." };
  if (name !== p.payee) out.name = name;
  const amt = numv(f.amount);
  if (!(amt > 0)) return { error: "Enter an amount above zero." };
  if (Math.round(amt * 100) !== Math.round(Math.abs(p.amount) * 100))
    out.amount = Math.round(amt * 100) / 100;
  if (f.cadence && f.cadence !== proposalCadenceValue(p))
    out.cadence = f.cadence;
  // a due day the form hid for this cadence is not sent: it would move
  // the date of a bill whose schedule a day of the month does not set
  if (f.dueDay.trim()
      && cadenceTakesDueDay(f.cadence || proposalCadenceValue(p))) {
    const day = parseDueDay(f.dueDay);
    if (day === null) return { error: "Due day is a day of the month, 1–31." };
    if (day !== dueDayOf(p.next_due)) out.due_day = day;
  }
  // leaving the offer's two days for one is the explicit ask to drop one
  if (proposalCadenceValue(p) === TWICE_A_MONTH && f.cadence === "MONTHLY:1")
    out.by_month_day = [keptDay(p.by_month_day, p.next_due, out.due_day)];
  return { adjust: out };
}

/** A bill's line in the wizard's lists: "monthly · $1,000.00 · 1st". */
export function billLine(amount: number, cadence: string,
                         due: string | null | undefined): string {
  const words = /^[A-Z_]+:\d+$/.test(cadence) ? cadenceWords(cadence)
                                               : cadence;
  const day = dueDayOf(due);
  return [words, money(Math.abs(amount)), day ? ordinal(day) : null]
    .filter(Boolean).join(" · ");
}

const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

/** The manual pane's tally under the added list. */
export function manualTally(bills: number, income: number): string {
  return `${plural(bills, "bill", "bills")} · ${income} income.`;
}

/** "7:00 am" — the send-at hour as the web writes it. */
export function clockHour(h: number): string {
  const hh = ((h % 24) + 24) % 24;
  const twelve = hh % 12 === 0 ? 12 : hh % 12;
  return `${twelve}:00 ${hh < 12 ? "am" : "pm"}`;
}

export type Delivery = "email" | "push" | "both" | "off";

/** Who the daily message reaches, as the server worked it out
 *  (notify/reach.py: mutes, a mail relay, the browsers and phones
 *  registered) — the settings view's `email_reach.daily`. */
export type DailyReach = {
  on: boolean; email: number; push: number; sms: boolean;
  receiving: boolean; warn: boolean; text: string };

/** What the first daily message is, or null when none will arrive: only a
 *  channel the server counts as reaching someone is promised (the web's
 *  firstMessage). */
export function firstMessage(r: DailyReach | null | undefined):
    "email" | "notification" | "text" | null {
  if (!r || !r.on || !r.receiving) return null;
  return r.email > 0 ? "email" : r.push > 0 ? "notification"
    : r.sms ? "text" : null;
}

/** The Done step's and the Email & push step's line: the server's words,
 *  marked when the schedule is on and nobody receives it. */
export function reachLine(r: DailyReach | null | undefined): string | null {
  return r ? (r.warn ? "⚠ " : "") + r.text : null;
}

/** The Done step's blurb: when the first message arrives, named for the
 *  channel that reaches someone — a push-only household gets a
 *  notification, not an email, and a schedule that is off or reaches
 *  nobody is promised nothing. `open` is how many Today-checklist steps
 *  are still open (null while the setup state is unread): "That's
 *  everything" is said only when none is, and with some left the
 *  sentence says where they wait. The web's words (src/checklist.ts). */
export function finishBlurb(reach: DailyReach | null | undefined,
                            hour: number, open: number | null = 0): string {
  const first = firstMessage(reach);
  return (open === 0 ? "That's everything. " : "")
    + "The Today page carries your daily verdict from here on"
    + (open ? " and keeps the list of what is left" : "")
    + (first === null ? ""
      : `; the first ${first} arrives tomorrow at ${clockHour(hour)}`)
    + ".";
}

/** The Done step's heading: "Done" only when nothing on the Today
 *  checklist is open; with steps left it counts them, so the heading
 *  never contradicts the list under it. Unread setup state claims
 *  nothing either way. */
export function finishTitle(open: number | null): string {
  if (open === null) return "Last step";
  if (open === 0) return "Done";
  return `Almost there — ${open} ${open === 1 ? "thing" : "things"} left`;
}

/** How many Today-checklist steps are still open; null while the setup
 *  state is unread. */
export function checklistLeft(ob: ChecklistInput | null | undefined):
    number | null {
  return ob ? checklistSteps(ob).filter((s) => !s.done).length : null;
}

/** A progress dot's state: the step on screen, one finished, one walked
 *  past with "Skip this step" (drawn hollow, never as finished), or one
 *  not reached. `mark` is the server's wizard_steps value. */
export type WizardDot = "current" | "done" | "skipped" | "todo";
export function wizardDot(mark: unknown, current: boolean): WizardDot {
  if (current) return "current";
  return mark === "skipped" ? "skipped" : mark ? "done" : "todo";
}

/** The bills step's opening sentence. "Your history is in" is said only
 *  when transactions arrived; a household that skipped connecting is told
 *  there is nothing to read yet instead. The web's words. */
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

/** The Today screen's first-run checklist — ONE definition, read by the
 *  Today card, by the wizard's Done step (so what the card will say is
 *  shown before the wizard is left) and by Today's decision to show the
 *  card at all. Each step is a fact about the household's data, never a
 *  wizard mark: a step walked past with nothing done stays open here.
 *  The web's src/checklist.ts, same five steps in the same order. */
export type ChecklistInput = {
  accounts: number; transactions: number; bills: number;
  budgets_set: boolean; primary_checking_set: boolean;
  /** the checking accounts that could be pinned as primary; absent from
   *  an older server */
  checking_candidates?: string[];
};
export type ChecklistStep = { key: string; done: boolean; label: string;
                              href: string };
export function checklistSteps(ob: ChecklistInput): ChecklistStep[] {
  return [
    { key: "accounts", done: ob.accounts > 0,
      label: `Connect or add accounts (${ob.accounts})`, href: "/accounts" },
    { key: "history", done: ob.transactions > 0,
      label: `Bring in transactions (${ob.transactions})`, href: "/imports" },
    { key: "bills", done: ob.bills > 0,
      label: `Confirm recurring bills (${ob.bills})`, href: "/bills" },
    { key: "budgets", done: ob.budgets_set, label: "Set your budgets",
      href: "/budget" },
    // a household with no checking account has nothing to pin, and the
    // step must not hold the checklist (and the wizard) open forever —
    // but with no account at all nothing was picked or ruled out, so the
    // step is not ticked before one exists
    { key: "checking",
      done: ob.primary_checking_set
        || (ob.accounts > 0 && Array.isArray(ob.checking_candidates)
            && ob.checking_candidates.length === 0),
      label: "Pick your primary checking", href: "/accounts" },
  ];
}

/** Is any step still open? Today shows the card while one is. */
export function checklistOpen(ob: ChecklistInput): boolean {
  return checklistSteps(ob).some((s) => !s.done);
}

/** The Done step's one-line account of the checklist: "5/5 done", or
 *  what is still open, by name. */
export function checklistSummary(ob: ChecklistInput): string {
  const steps = checklistSteps(ob);
  const open = steps.filter((s) => !s.done);
  if (!open.length) return `${steps.length}/${steps.length} done`;
  return `${steps.length - open.length}/${steps.length} done — still open: `
    + open.map((s) => s.label.replace(/ \(\d+\)$/, "")).join(", ");
}

/** The wizard's bills step leaves either done or, with proposals still
 *  pending, skipped — so the Today checklist and the wizard's own marks
 *  agree. The button says which. The web's words. */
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

/** Done step: the Accounts line. */
export function accountsSummary(connections: number, accounts: number,
                                history: HistoryMonths): string {
  const head = connections > 0 ? `${connections} connected`
    : accounts > 0 ? `${plural(accounts, "account", "accounts")} from files`
    : "none yet";
  return `${head} · ${historyPhrase(history)}`;
}

/** Done step: the Bills & income line — the tracked (not disabled)
 *  bills and paychecks, however they were added. */
export function billsSummary(bills: number, income: number): string {
  return `${plural(bills, "bill", "bills")}, `
    + `${plural(income, "paycheck", "paychecks")} approved`;
}

const dollars = (v: number | null | undefined) =>
  v && v > 0 ? `$${Math.round(v).toLocaleString("en-US")}` : null;

/** Done step: the Budgets line — the figures only once the household
 *  saved a budget of its own (budgetsStepKept); a first-run seed is the
 *  app's guess, not the person's plan. */
export function budgetsSummary(set: boolean, food: number | null | undefined,
                               other: number | null | undefined): string {
  if (!set) return "not set yet (Budget page any time)";
  // the month's total first: the stored "other" still holds every category
  // carved out of it, which is not the Everything else row Today shows
  return `${dollars((food ?? 0) + (other ?? 0)) ?? "$0"} a month · Food `
    + (dollars(food) ?? "$0");
}

/** What the wizard reads to tell a plan the household saved from the
 *  first-run seed the server stores on its own. */
export type PlanSavedInput = { budgets_set?: boolean;
                               budgets_saved_by_user?: boolean };

/** Has the household saved a budget plan itself? The server's
 *  budgets_saved_by_user: never true for the first-run seed the server
 *  stores on its own once a month has closed, which budgets_set counts.
 *  The setup wizard opens on the saved plan only then. An older server
 *  without the field answers with budgets_set, the rule this replaces
 *  (specs/wizard-budgets-refine.md, "Who saved the plan"). The web keeps
 *  the same rule in src/checklist.ts. */
export function planSaved(ob: PlanSavedInput): boolean {
  return !!(ob.budgets_saved_by_user ?? ob.budgets_set);
}

/** The wizard's budgets step is kept — Continue may leave it, and Done
 *  reports its figures: the household saved a plan, and the plan holds
 *  a budget (budgets_set, the verdict's own gate). */
export function budgetsStepKept(ob: PlanSavedInput): boolean {
  return planSaved(ob) && !!ob.budgets_set;
}

/** The stored figures the manual budgets step reads and writes. */
export type StoredBudgets = {
  food_monthly?: number | null; other_monthly?: number | null;
  budgeted_income_monthly?: number | null;
};

/** The manual budgets step's boxes on arrival. A plan this household
 *  already has — saved here, on the Budget page, or before the wizard
 *  was restarted — comes back as it is stored; only a household with no
 *  budget starts blank. A blank box would otherwise save as $0 and wipe
 *  a figure the person could not see. */
export function manualBudgetsPrefill(
  ob: PlanSavedInput & { wizard_steps?: Record<string, string> },
  s: StoredBudgets,
): { income: string; food: string; other: string } {
  if (!(ob.wizard_steps?.budgets === "done" || planSaved(ob)))
    return { income: "", food: "", other: "" };
  const str = (v: number | null | undefined) => (v && v > 0 ? String(v) : "");
  return { income: str(s.budgeted_income_monthly), food: str(s.food_monthly),
           other: str(s.other_monthly) };
}

const draftNum = (v: string) => parseMoneyDraft(v) ?? 0;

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
 *  than saved as if bills were $0. The web keeps the same rule in
 *  src/checklist.ts. */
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
 *  are saved as always. The web keeps the same rule in
 *  src/checklist.ts. */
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
 *  history. The web keeps the same words in src/checklist.ts. */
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

export const DELIVERY_WORDS: Record<Delivery, string> = {
  email: "Email", push: "Push", both: "Email and push", off: "Off" };

/** Done step: the Email & push line. The owner always receives, so the
 *  count is never below one. */
export function deliverySummary(delivery: Delivery, hour: number,
                                recipients: number): string {
  return DELIVERY_WORDS[delivery]
    + (delivery === "off" ? "" : ` at ${clockHour(hour)}`)
    + (recipients > 0
      ? ` · ${plural(recipients, "recipient", "recipients")}`
      : " · nobody");
}

/** "Who gets the email": the word beside each address. */
export function recipientRole(r: { owner?: boolean; via?: string;
                                   member?: boolean;
                                   invite?: string | null }): string {
  return r.owner ? "owner"
    : r.member || r.via === "member" ? "member"
    : r.invite === "accepted" ? "accepted"
    : r.invite === "invited" ? "invitation sent"
    : r.invite ? `invitation ${r.invite}` : "added";
}
