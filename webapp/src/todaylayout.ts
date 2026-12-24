// Today's layout, decided without a screen: the order of the page's
// blocks, the one next-thing row, and Detail's three rows
// (specs/today-layout.md). The phone keeps the same rules in
// mobile/src/lib/pure.ts; the pure-logic suite runs every case against
// both copies.

/** Where each Today screen lives on the web. */
export const TODAY_SCREENS = {
  needs: "/needs-you", goals: "/goals-progress",
  budget: "/month-budget", cash: "/cash-timeline" } as const;

/** One block of the Today page, in the order it is drawn. */
export type TodayBlock = "recovery" | "past-day" | "label" | "number"
  | "sentence" | "old-lines" | "set-budget" | "no-plan" | "next-thing"
  | "meter" | "bucket-rows" | "view-toggle" | "supporting" | "goals-row"
  | "budget-row" | "cash-row" | "help";

/** Under Today's main number: what it covers, in one sentence — the
 *  phone's own (pure.ts LEFT_TODAY_COVERS) and the daily email's. */
export const LEFT_TODAY_COVERS = "What you can still spend today on "
  + "everyday things like food, gas and shopping. Bills and savings are "
  + "already set aside.";

/** Today's blocks, top to bottom. The number comes first: above it sit
 *  only the lines that say whether it can be trusted or the account is
 *  safe (a pending two-factor recovery, the past-day banner) and its own
 *  label. Everything a reader does next — the one next-thing row, the
 *  day's meter or per-budget rows, the view toggle, the supporting
 *  lines, the rows that open Savings goals, Monthly budget and Cash
 *  timeline (each only when it has something behind it) — follows it.
 *
 *  `view.headline` is whether the server sent its one sentence; without
 *  it (an older server, or a month with nothing to say) the verdict,
 *  pace and month lines stand in its place. `view.noPlan` is a household
 *  with no budget saved: no hero, one line into setup for whoever runs
 *  it and the reason for everyone else. */
export function todayBlocks(
  view: { isToday: boolean; recovery: boolean; face: "summary" | "detail";
          oneNumber: boolean; noPlan: boolean; headline: boolean;
          nextThing: boolean; goalsRow: boolean; cashRow: boolean },
  role: { owner: boolean; viewer: boolean },
): TodayBlock[] {
  const out: TodayBlock[] = [];
  if (view.recovery) out.push("recovery");
  if (!view.isToday) out.push("past-day");
  if (view.noPlan) out.push(role.owner ? "set-budget" : "no-plan");
  else out.push("label", "number", view.headline ? "sentence" : "old-lines");
  if (view.nextThing) out.push("next-thing");
  // a one-number month has no budgets to meter or list
  if (!view.noPlan && !view.oneNumber)
    out.push(view.face === "detail" ? "bucket-rows" : "meter");
  // the face is saved to the household's settings, which a viewer may not
  if (!role.viewer) out.push("view-toggle");
  if (!view.noPlan) out.push("supporting");
  if (view.face === "detail") {
    if (view.goalsRow) out.push("goals-row");
    if (!view.noPlan) out.push("budget-row");
    if (view.cashRow) out.push("cash-row");
  }
  out.push("help");
  return out;
}

/** Who the reader is to Today: `owner` runs setup (the wizard connects
 *  banks and configures the household, and turns anyone else away), and
 *  `viewer` may change nothing. A member is neither. An unknown role is
 *  nobody's setup and changes nothing, so a control never flashes for
 *  someone it would refuse. (mobile: pure.todayRole) */
export function todayRole(role: string | null | undefined):
    { owner: boolean; viewer: boolean } {
  return { owner: role === "owner",
           viewer: role !== "owner" && role !== "member" };
}

/** The hero slot of an owner with no budget saved. */
export const SET_BUDGET_LINE = "Set your budget to see today's number";

/** The planner, by the same path on the phone and the web: where a
 *  budget is reviewed and set. */
export const PLANNER_SCREEN = "/budget";

/** The two things a reader can do with a starting budget, by the same
 *  words on the phone and the web. */
export const STARTING_BUDGET_REVIEW = "Review";
export const STARTING_BUDGET_ACCEPT = "Looks right";

/** The verdict's words and the tone they are coloured by, as the server
 *  decided them (`verdict_label` / `verdict_tone`,
 *  todayview.verdict_words). A server from before those fields sends
 *  neither: then `old` — the words this screen printed before — and the
 *  stored verdict's own tone stand in. `neutral` is a starting budget,
 *  which is named and not judged; it only ever comes from the server.
 *  (mobile: pure.verdictShown) */
export type VerdictTone = "over" | "under" | "on" | "neutral";
export function verdictShown(
  d: { verdict?: string | null; verdict_label?: string | null;
       verdict_tone?: string | null } | null | undefined,
  old: string,
): { label: string; tone: VerdictTone } {
  const enumTone: VerdictTone = d?.verdict === "OVER BUDGET" ? "over"
    : d?.verdict === "UNDER BUDGET" ? "under" : "on";
  const label = d?.verdict_label;
  if (!label) return { label: old, tone: enumTone };
  const t = d?.verdict_tone;
  return { label,
           tone: t === "over" || t === "under" || t === "on"
             || t === "neutral" ? t : enumTone };
}

/** The line under Today's sentence when the budget is the app's guess
 *  (the server's `budget_origin` and its own words, `starting_budget`):
 *  null for any other budget, and whenever the server sent no words (an
 *  older server sends neither field, so nothing new is drawn). `links`
 *  is whether Review and Looks right ride the line: someone who may
 *  change nothing, and the shared demonstration household, read the
 *  sentence only. (mobile: pure.startingBudgetLine) */
export function startingBudgetLine(
  d: { budget_origin?: string | null;
       starting_budget?: { text?: string | null } | null } | null | undefined,
  who: { viewer: boolean; demo: boolean },
): { text: string; links: boolean } | null {
  if (!d || d.budget_origin !== "starting") return null;
  const text = d.starting_budget?.text;
  if (!text) return null;
  return { text, links: !who.viewer && !who.demo };
}

/** Today for someone who cannot run setup (a member or viewer) while the
 *  household has no budget: the reason the page has no numbers yet.
 *  (mobile: pure.PLAN_NOT_SET_UP) */
export const PLAN_NOT_SET_UP = "This household's budget isn't set up "
  + "yet. Today's numbers appear here once the owner finishes setup.";

/** The one row under the number: the single most important thing to do. */
export type TodayNext = {
  kind: "alerts" | "cash" | "setup";
  /** the row's bold lead; empty when the message stands alone */
  lead: string;
  text: string;
  /** the left edge's colour, as the Alerts rows carry it */
  severity: string;
  /** how many other things wait behind this one */
  more: number;
  to: string;
};

// the most serious alert leads the row (the Alerts page's order)
const NEXT_SEV: Record<string, number> = { bad: 3, warn: 2, info: 1, good: 0 };

/** What Today asks for next, as ONE row; null when nothing waits. First
 *  that applies: an alert that is a warning or worse (the most serious
 *  one's message), a cash ask whose notice is critical, any other
 *  alert, any other cash ask (a balance to set, a checking account to
 *  link, or the server's own ask), setup still open. Cash about to run
 *  out is more urgent than news, so it is not queued behind it; the
 *  row's edge takes the colour of what it says. Setup is a now-fact, so
 *  a past day shows none.
 *
 *  Alone, a thing opens where it always did: Alerts, Accounts or Bills,
 *  the wizard while it is unfinished, the checklist's screen after.
 *  With more than one waiting the row is the first one's message with a
 *  single count of the rest, and the whole row opens What needs you,
 *  where all of them are listed. */
export function todayNextThing(o: {
  isToday: boolean;
  alerts: { severity: string; message: string }[];
  cashAsk: { kind: "balance" | "checking" | "ask"; text?: string;
             /** the cash notice's state behind a server ask */
             state?: string | null } | null;
  /** setup the reader may run and has open; null otherwise */
  setup: { wizardDone: boolean; left: number } | null;
}): TodayNext | null {
  const setup = o.isToday ? o.setup : null;
  const things = o.alerts.length + (o.cashAsk ? 1 : 0) + (setup ? 1 : 0);
  if (things === 0) return null;
  const kinds = (o.alerts.length ? 1 : 0) + (o.cashAsk ? 1 : 0)
    + (setup ? 1 : 0);
  const several = kinds > 1;
  const rest = { more: several ? things - 1 : 0 };
  const worst = [...o.alerts].sort((x, y) =>
    (NEXT_SEV[y.severity] ?? 2) - (NEXT_SEV[x.severity] ?? 2))[0] ?? null;
  const cashState = o.cashAsk?.state ?? null;
  const cashUrgent = cashState === "critical" || cashState === "bad";
  // an unknown severity counts as a warning, as the sort above has it
  const alertsLead = !!worst
    && (!cashUrgent || (NEXT_SEV[worst.severity] ?? 2) >= 2);
  if (worst && alertsLead) {
    const n = o.alerts.length;
    return { kind: "alerts",
             // the rest are counted once, at the row's end
             lead: several ? ""
               : n === 1 ? "1 thing needs you" : `${n} things need you`,
             text: worst.message, severity: worst.severity, ...rest,
             to: several ? TODAY_SCREENS.needs : "/alerts" };
  }
  if (o.cashAsk) {
    const c = o.cashAsk;
    const words = c.kind === "balance"
      ? { lead: "Cash forecast is waiting on your balance",
          text: "Set today's checking balance on Accounts", to: "/accounts" }
      : c.kind === "checking"
      ? { lead: "No checking account linked",
          text: "Link your checking account on Accounts", to: "/accounts" }
      : { lead: "", text: c.text ?? "", to: "/bills" };
    return { kind: "cash", lead: words.lead, text: words.text,
             severity: cashUrgent ? "bad"
               : cashState === "tight" || cashState === "warn" ? "warn"
               : "info",
             ...rest, to: several ? TODAY_SCREENS.needs : words.to };
  }
  // setup is last, so nothing else waits behind it
  const s = setup!;
  return s.wizardDone
    ? { kind: "setup", severity: "info", text: "", more: 0,
        lead: `${s.left} setup step${s.left === 1 ? "" : "s"} left`,
        to: TODAY_SCREENS.needs }
    : { kind: "setup", severity: "info", text: "", more: 0,
        // no arrow of its own: the row ends in one
        lead: "Resume setup", to: "/welcome" };
}

/** The next-thing row's one count: "· 3 more", or nothing. */
export function nextThingMore(more: number): string {
  return more > 0 ? `· ${more} more` : "";
}

/** The four screens Today opens, by the same name on the phone and the
 *  web. */
export const TODAY_SCREEN_TITLES = {
  needs: "What needs you", goals: "Savings goals",
  budget: "Monthly budget", cash: "Cash timeline" } as const;

/** A Today screen's address for the day on view: a past day rides along
 *  as `date`, so the screen shows that day's card. */
export function todayScreenHref(screen: keyof typeof TODAY_SCREENS,
                                date: string | null): string {
  return TODAY_SCREENS[screen] + (date ? `?date=${date}` : "");
}

export type TodayDetailRow = {
  key: "goals" | "budget" | "cash"; title: string; detail: string;
  to: string };

/** The goals Today's Savings goals card speaks for: one with a
 *  destination to measure, or one asking for an account. A household
 *  whose goals are all plan-only markers never had the card, so it gets
 *  no row and no screen of them either. */
export function goalsCardShown(
  goals: { plan_only?: boolean; needs_account?: boolean }[],
): boolean {
  return goals.some((g) => !g.plan_only || !!g.needs_account);
}

/** Detail's three rows, each one line with one figure, each opening the
 *  card it stands for on its own screen, for the day on view. Every
 *  figure is one the server sent; `money` and `mmdd` are the client's own formatters.
 *
 *  - Savings goals: shown when the card would be (goalsCardShown): how
 *    many of the goals with a target date are on pace (a funded one
 *    is); just the name when none has a date. With no goals at all,
 *    whoever may add one gets an invitation that opens Budget; anyone
 *    else gets no row.
 *  - Monthly budget: what is left of the month, in the words the hero's
 *    month line used; a one-number month in its own sentence. Absent
 *    while no budget is saved.
 *  - Cash timeline: the usual card payments' low point, or why there is
 *    none yet. A past day has no cash ahead, so its row names the
 *    card's recent window for that day instead. Absent when the card
 *    would have nothing to show. */
export function todayDetailRows(
  o: {
    isToday: boolean; noPlan: boolean;
    /** may this reader add a goal (an editor)? */
    mayEdit: boolean;
    /** the past day on view; null or absent for the live day */
    date?: string | null;
    goals: { plan_only?: boolean; needs_account?: boolean;
             monthly_plan?: number | null;
             target?: number | null; target_date?: string | null;
             on_pace?: boolean | null; pct?: number | null }[];
    budget: { remaining: number | null | undefined;
              monthWords: string | null | undefined;
              oneHeadline: string | null | undefined };
    cash: { shown: boolean; balanceUnreliable: boolean; noChecking: boolean;
            low: { min: number; min_date: string } | null;
            /** the first day of the card's recent window */
            recentFrom?: string | null };
  },
  money: (n: number) => string,
  mmdd: (iso: string) => string,
): TodayDetailRow[] {
  const rows: TodayDetailRow[] = [];
  if (goalsCardShown(o.goals)) {
    const dated = o.goals.filter((g) => !g.plan_only && !!g.target_date);
    const onPace = dated.filter((g) =>
      (g.pct != null && g.pct >= 100) || g.on_pace === true).length;
    rows.push({ key: "goals", title: TODAY_SCREEN_TITLES.goals,
                detail: dated.length
                  ? `${onPace} of ${dated.length} on track` : "",
                to: todayScreenHref("goals", o.date ?? null) });
  } else if (o.goals.length === 0 && o.mayEdit) {
    rows.push({ key: "goals", title: TODAY_SCREEN_TITLES.goals,
                detail: "none yet, add one", to: "/budget" });
  }
  if (!o.noPlan) {
    const b = o.budget;
    rows.push({ key: "budget", title: TODAY_SCREEN_TITLES.budget,
                detail: b.oneHeadline ? b.oneHeadline
                  : b.remaining != null && b.monthWords
                    ? `${money(Math.abs(b.remaining))} ${b.monthWords}` : "",
                to: todayScreenHref("budget", o.date ?? null) });
  }
  if (o.cash.shown) {
    const c = o.cash;
    const day = o.date ?? null;
    rows.push({ key: "cash", title: TODAY_SCREEN_TITLES.cash,
                detail: !o.isToday
                  ? (day ? `activity ${mmdd(c.recentFrom ?? day)}–${
                      mmdd(day)}` : "")
                  : c.balanceUnreliable ? "waiting on your balance"
                  : c.noChecking ? "link checking to see it"
                  : c.low ? `low point ${money(c.low.min)} on ${
                      mmdd(c.low.min_date)}` : "",
                to: todayScreenHref("cash", o.date ?? null) });
  }
  return rows;
}

/** No checking account linked (card-only or savings-only): cash ahead is
 *  unknown, not $0, so no forecast is shown and no alarm drawn from it.
 *  The runway says so outright; an older payload by its null checking
 *  balance. (mobile: pure.noCheckingLinked) */
export function noCheckingLinked(
  runway: { checking?: number | null; no_checking?: boolean } | null
    | undefined,
): boolean {
  return !!runway?.no_checking || (!!runway && runway.checking == null);
}

/** The cash ask Today would make, if any: a balance to set, a checking
 *  account to link, or the server's own ask (cash_notice.ask). Null when
 *  cash has nothing to ask — its sentence is then a statement. */
export function cashAskOf(d: {
  runway?: { checking?: number | null; no_checking?: boolean;
             balance_unreliable?: boolean } | null;
  cash_notice?: { state?: string | null; ask?: string | null } | null;
}): { kind: "balance" | "checking" | "ask"; text?: string;
     state?: string | null } | null {
  if (d.runway?.balance_unreliable) return { kind: "balance" };
  if (noCheckingLinked(d.runway)) return { kind: "checking" };
  const note = d.cash_notice ?? null;
  // the notice's state rides along: it decides how urgent the ask is
  return note?.state && note.ask
    ? { kind: "ask", text: note.ask, state: note.state } : null;
}

/** Does the Cash timeline card have anything to show for this day? */
export function cashCardShown(d: {
  date: string;
  runway?: { checking?: number | null; no_checking?: boolean } | null;
  forecast?: unknown;
  recent: unknown[];
  forecast_rows: { bal_now: number | null; bal_stmt: number | null;
                   date: string }[];
}): boolean {
  const fc = noCheckingLinked(d.runway) ? null : d.forecast ?? null;
  return !!fc || d.recent.length > 0 || d.forecast_rows.some(
    (r) => r.bal_now === null && r.bal_stmt === null && r.date <= d.date);
}
