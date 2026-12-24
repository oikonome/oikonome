// Today — what is left to spend today, first; one sentence on how the
// month is going; the one next thing to do; the rest a tap away
// (specs/today-layout.md). The order of the page is todayBlocks'; Savings
// goals, Monthly budget and Cash timeline are rows that open their own
// pages (components/TodayCards.tsx). Cash notices (quiet until it
// matters) and the Why block sit with the lines behind the number.
import { Fragment, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { checklistLeft, checklistOpen } from "../checklist";
import { api, errText, mmdd, money, type TodayFull } from "../api/client";
import { patchQueries, useQueuedSettingsSave } from "../api/cache";
import { Track } from "../components/MoneyMap";
import { FailedLine } from "../components/Loaded";
import { canEdit } from "../role";
import { localDayOf } from "../moneymath";
import PageSkeleton from "../components/PageSkeleton";
import SegmentedControl from "../components/SegmentedControl";
import Note from "../components/Note";
import { tightMonthLine } from "../moneymath";
import { cashAskOf, cashCardShown, nextThingMore, noCheckingLinked,
         PLAN_NOT_SET_UP, PLANNER_SCREEN, SET_BUDGET_LINE,
         STARTING_BUDGET_ACCEPT, STARTING_BUDGET_REVIEW, startingBudgetLine,
         LEFT_TODAY_COVERS, todayBlocks,
         todayDetailRows, todayNextThing, todayRole, todayScreenHref,
         type TodayBlock, verdictShown } from "../todaylayout";

/** Card autopays as chart marks: the series is one point per day starting
 *  today, so a due date is found by its own index. A date the window does
 *  not cover is dropped rather than clamped to an edge — a line on the last
 *  day would claim a payment lands there. Several cards due the same day
 *  collapse into one line naming them all, because two labels at the same x
 *  are a smear. Shared with the Month lens and mirrored in the app's
 *  sparkline and the email chart. */
export function autopayMarks(series: [string, number][],
                             autopay: [string, number, string][] | undefined) {
  const at = new Map<number, string[]>();
  for (const [date, , name] of autopay ?? []) {
    const i = series.findIndex(([d]) => d === date);
    if (i < 0) continue;
    at.set(i, [...(at.get(i) ?? []), name]);
  }
  return [...at.entries()].map(([i, names]) => ({
    i, label: names.length > 2 ? `${names.length} autopays`
      : names.join(" + ") + " autopay",
  }));
}

/** the server's card due-date marks (todayview.due_marks) as chart events:
 *  one line per card per due date, its caption and the hovered day's line
 *  in the server's words */
export function dueMarks(series: [string, number][],
                         marks: { date: string; label: string; words: string }[]) {
  return marks.flatMap((m) => {
    const i = series.findIndex(([d]) => d === m.date);
    return i < 0 ? [] : [{ i, label: m.label, note: m.words }];
  });
}

// shared with the Month/Year lenses
export const VERDICT = {
  "OVER BUDGET": { cls: "r", label: "OVER BUDGET" },
  "UNDER BUDGET": { cls: "g", label: "UNDER BUDGET" },
  // on plan is GOOD news — amber would read as a warning for the one
  // verdict that means everything is fine
  "ON BUDGET": { cls: "g", label: "ON PLAN" },
} as const;

/** A verdict as its pill: the server's words and tone
 *  (todaylayout.verdictShown), on the pill palette. The map above is
 *  what a server from before those fields is read by. A starting
 *  budget's pill is the muted one: it is named, not judged. */
export function verdictPill(
  d: { verdict?: string | null; verdict_label?: string | null;
       verdict_tone?: string | null },
): { cls: "r" | "g" | "m"; label: string } {
  const old = (VERDICT[d.verdict as keyof typeof VERDICT]
               ?? VERDICT["ON BUDGET"]).label;
  const v = verdictShown(d, old);
  return { cls: v.tone === "over" ? "r" : v.tone === "neutral" ? "m" : "g",
           label: v.label };
}

// where a demo instance keeps the hero face, since it cannot keep it on
// the account (see the toggle below)
const FACE_KEY = "oiko-today-face";

// the next-thing row's edge carries the severity the way the Alerts
// page's rows do
const sevClass = (sev: string) =>
  sev === "bad" || sev === "info" || sev === "good" ? sev : "";

// date = a past day (YYYY-MM-DD) the user stepped back to; null = live
// today. The cache key must carry the date — every day is its own payload.
export default function Today({ date = null }: { date?: string | null }) {
  const qc = useQueryClient();
  // two face taps a moment apart commit in the order they were made
  const saveQueued = useQueuedSettingsSave(qc);
  const q = useQuery({ queryKey: ["today", date ?? "now"],
                       queryFn: () => api.todayFull(date ?? undefined) });
  const ob = useQuery({ queryKey: ["onboarding"], queryFn: api.onboarding });
  // dismissing an alert is a tenant-wide write — editor chrome only
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  // hero face override while the settings write lands — the server's
  // today_view is the durable value (mobile follows it; the daily
  // email's face is the separate email_schedule.daily.summary setting)
  const [faceOverride, setFaceOverride] = useState<"summary" | "detail" | null>(null);
  // fail CLOSED while /api/me loads — an editor briefly missing a control
  // beats a viewer flashing one that 403s (mobile's useViewer posture)
  const mayEdit = canEdit(me);
  // setup is the owner's alone (todayRole): the wizard turns a member away
  const runsSetup = todayRole(me.data?.role).owner;
  // A demo instance refuses EVERY settings write (shared printed
  // credentials — one visitor must not re-face the page for everyone
  // after them), so the durable path would 403 here and the toggle would
  // flip and snap straight back. The choice is a view preference, not
  // household state, so on a demo it lives per-device instead: same
  // control, same instant response, remembered in localStorage across
  // navigations, never written to the server.
  const demo = !!me.data?.demo;
  // Read once, and never let Storage take the page down with it: access
  // THROWS under Safari's "block all cookies", some MDM policies and
  // partitioned iframes, this runs in render, and the SPA has no error
  // boundary — an unguarded read would blank the whole app for a
  // privacy-hardened visitor.
  // wizardexit.ts guards its own Storage calls for the same reason.
  const [perDevice] = useState<"summary" | "detail" | null>(() => {
    try {
      return localStorage.getItem(FACE_KEY) as "summary" | "detail" | null;
    } catch {
      return null;                      // storage blocked — session-only
    }
  });
  if (q.isPending) return <PageSkeleton />;
  if (q.isLoadingError) return <FailedLine q={q} what="Today" />;
  const d: TodayFull = q.data;
  // the stored face is the OWNER's own per-device choice, so it is read
  // back only for them: a viewer on a demo still sees the household's
  // saved face, which is the same contract the hidden toggle states.
  const adv = (faceOverride ?? (demo && mayEdit ? perDevice : null)
               ?? d.today_view) === "detail";
  const setFace = (f: "summary" | "detail") => {
    setFaceOverride(f);                       // instant; the write follows
    if (demo) {
      // per-device IS the persistence here; blocked storage just means the
      // choice lasts the session, which is still better than a 403
      try { localStorage.setItem(FACE_KEY, f); } catch { /* no storage */ }
      return;
    }
    // a view preference moves nothing in the verdict — seed the saved
    // settings and the cached faces directly rather than recomputing the
    // whole Today payload to learn a value we just wrote
    saveQueued({ today_view: f })
      .then(() => patchQueries<TodayFull>(qc, ["today"],
                                          (t) => ({ ...t, today_view: f })))
      .catch((e) => {
        setFaceOverride(null);                // failed write ≠ new truth
        // silent snap-back looks like nothing happened — say so, the way
        // the alert-dismiss handler already does
        window.dispatchEvent(new CustomEvent("oiko-toast",
          { detail: `Couldn't save the view: ${errText(e)}` }));
      });
  };
  // a budget the app guessed says so under the sentence (the server's
  // budget_origin and words); "Looks right" keeps it as the household's
  const starting = startingBudgetLine(d, { viewer: !mayEdit, demo });
  const acceptStarting = () => {
    api.budgetStartingAccept()
      // the line with the two links goes at once; the words the server
      // derives from the budget's origin (the sentence, its pill and
      // colour, the Month lens's) are fetched again, or they keep saying
      // "Starting budget" until the next refetch
      .then((r) => patchQueries<TodayFull>(qc, ["today"], (t) => ({
        ...t, budget_origin: r.budget_origin, starting_budget: null })))
      .then(() => Promise.all([
        qc.invalidateQueries({ queryKey: ["today"] }),
        qc.invalidateQueries({ queryKey: ["lens-month"] }),
        qc.invalidateQueries({ queryKey: ["onboarding"] })]))
      .catch((e) => {
        window.dispatchEvent(new CustomEvent("oiko-toast",
          { detail: `Couldn't save that: ${errText(e)}` }));
      });
  };
  const v = verdictPill(d);
  // the hero's month figure: what is left of the month's spendable share,
  // and the words after it, composed once on the server (hero_face)
  const remaining = d.month_remaining_paced;
  const rw = d.runway;
  // no checking account (card-only or savings-only): cash ahead is
  // unknown, not $0 — the forecast's walk starts from nothing, so it is
  // not shown and no alarm is drawn from it. The runway says so outright;
  // an older payload by its null checking balance. (The server sends no
  // forecast at all for such a household.) (mobile: noCheckingLinked)
  const noChecking = noCheckingLinked(rw);
  const fc = noChecking ? null : d.forecast;

  // setup is the owner's work — the wizard connects banks and configures
  // the household, and tells anyone else only that the owner runs it, so
  // a member's or a viewer's row into it could only dead-end them (the
  // phone's rule)
  const setupOpen = runsSetup && !!ob.data && checklistOpen(ob.data);

  // ---- cash: quiet until it matters — the notice the server decided
  // (todayview: state, the dollar it quotes, the date it runs to). The
  // forecast low still dates the timeline's cut below. ----
  const p0 = fc?.pace_stmt ?? null;
  // the usual card payments' low point, the figure the Cash timeline
  // card shows first (older-server path: stands in for `scenarios`)
  const scens = fc?.scenarios !== undefined ? (fc?.scenarios ?? []) : null;
  const low = scens
    ? scens.find((x) => x.key === "usual") ?? scens[0] ?? null : p0;
  const note = noChecking ? null : (d.cash_notice ?? null);
  // per-category tiles: X / Y — what's left TODAY of the daily rate that
  // finishes the month on budget — one framing, combined
  // the one-number month (budget.one_number_month): the household budgets
  // against one figure, so the hero prints the server's two sentences and
  // no category tile; null by category, and from an older server
  const one = d.one_number ?? null;
  const tiles = ([["Food", d.allow.food], ["Everything else", d.allow.other],
    ...d.allow_kids.map((k) => [k.name, k] as const)] as const)
    // a parent whose whole budget went to its carve-outs would read
    // "$0 of $0"; it carries nothing, so the day's totals do not move
    .filter(([, a]) => a && !(a as { empty?: boolean }).empty);
  // the month on view, for the links a label opens
  // asOf: the day on view — a past day's tiles are that day's figures, so
  // the rows a label opens stop on that day too
  const period = { y: Number(d.date.slice(0, 4)), m: Number(d.date.slice(5, 7)),
                   asOf: d.date.slice(0, 10) };
  const ym = `&y=${period.y}&m=${period.m}&as_of=${period.asOf}`;
  // A tile's number is a verdict BUCKET, not a category: Food also counts
  // the food-override rows of merchants filed elsewhere (a warehouse club, an online store),
  // a custom tile is a plan label no transaction carries, and "Everything
  // else" is what the carve-outs left. So the label opens the ledger by
  // bucket — the same rows the number was summed from.
  const tileTo = (label: string) =>
    `/transactions?bucket=${encodeURIComponent(
      label === "Food" ? "food"
      // in a one-number month "Everything else" is the whole pool
      : label === "Everything else" ? (one ? "variable" : "other")
      : label)}${ym}`;

  // top-pane bars are DAY-scoped: today's spend against today's
  // allowance (todayview.simple_day_meter, the same bar as the email).
  // The month gauges live in the Monthly budget card. Rendered with the
  // map's Track so overspend keeps the divider + stripes idiom.
  const daySpent = d.day_meter?.spent ?? 0;
  const dayAllow = d.day_meter?.allow ?? 0;
  const dayRow = (spent: number, allow: number) => ({
    // an exhausted allowance with spend on it must read OVER (red past the
    // divider), not "unbudgeted" amber — floor the budget off zero
    label: "", judged: false, actual: spent, expected: 0,
    budget: spent > 0.005 ? Math.max(allow, 0.01) : allow,
  });


  // no budget saved (and the setup state has answered so): with no plan
  // the engine still produces a perfectly consistent "$0 of $0 left · $0
  // to spend today", which is arithmetic, not news. Undefined onboarding
  // data (still loading) keeps the hero, so it never flashes away. A
  // one-number household keeps it too: it carries the one sentence that
  // says what to add.
  const noPlan = !!ob.data && !ob.data.budgets_set && !one;

  // ---- the one next thing (todayNextThing): any alert, then the cash
  // ask, then setup — one row under the number, never a card over it
  const cashAsk = cashAskOf(d);
  const next = todayNextThing({
    isToday: d.is_today, alerts: d.alerts, cashAsk,
    setup: setupOpen ? { wizardDone: !!ob.data!.wizard_done,
                         left: checklistLeft(ob.data) ?? 0 } : null,
  });
  // the past day on view rides along to the pages Detail opens
  const dayOnView = d.is_today ? null : d.date.slice(0, 10);
  const detailRows = todayDetailRows({
    isToday: d.is_today, noPlan, date: dayOnView, mayEdit,
    goals: d.savings_goals ?? [],
    budget: { remaining,
              // a one-number month is told in its own sentence
              monthWords: one ? null : d.month_words,
              // with no income its "sentence" is an ask, not a figure
              oneHeadline: one && one.state !== "no_income"
                ? one.headline || null : null },
    cash: { shown: cashCardShown(d),
            balanceUnreliable: !!rw?.balance_unreliable, noChecking,
            low: low ? { min: low.min, min_date: low.min_date } : null,
            // the card's own recent window (TodayCards.CashCard)
            recentFrom: d.yesterday ?? d.date },
  }, money, mmdd);
  const blocks = todayBlocks({
    isToday: d.is_today, recovery: !!me.data?.factor_reset_pending,
    face: adv ? "detail" : "summary", oneNumber: !!one, noPlan,
    headline: !!d.headline, nextThing: !!next,
    goalsRow: detailRows.some((r) => r.key === "goals"),
    cashRow: detailRows.some((r) => r.key === "cash"),
    // the line into setup is for whoever runs it; everyone else is told
    // why the page has no numbers yet
  }, { owner: runsSetup, viewer: !mayEdit });
  // the cash sentence when it is a statement; an ask is the next-thing row
  const cashLine = cashAsk ? null
    : note?.state && note.text
      ? { text: note.text, bad: note.state === "critical" }
    : d.cash_band ? { text: d.cash_band.text, bad: false } : null;
  const hasSupporting = (!one && d.is_today)
    || (d.bill_cards ?? []).length > 0
    || !!d.variable_scale || !!cashLine || (d.why_chips ?? []).length > 0;

  const detailRow = (key: "goals" | "budget" | "cash") => {
    const r = detailRows.find((x) => x.key === key);
    if (!r) return null;
    return (
      <Link to={r.to} className="needsrow plain">
        <b style={{ flexShrink: 0 }}>{r.title}</b>
        <span className="needsrow-msg">{r.detail ? `— ${r.detail}` : ""}</span>
        <span className="needsrow-go" aria-hidden="true">›</span>
      </Link>
    );
  };

  // the hero's own lines, drawn inside its card in the order todayBlocks
  // gives them
  const heroPart: Partial<Record<TodayBlock, () => ReactNode>> = {
    // the server's label verbatim; a one-number month's figure says what
    // it is, so it has none. (The day stepper is the lens head's: one
    // stepper per client.)
    label: () => one ? null : (
      <div className="sub hero-todaylbl" style={{ marginTop: 0 }}>
        {d.left_label}</div>
    ),
    number: () => one ? (
      // ONE NUMBER: what a day may spend for the days left, the server's
      // words (the same line as the email and the widget)
      one.day_line ? (
        <div className="hero-remaining" style={{ fontSize: "1.5rem" }}>
          {one.day_line}</div>) : null
    ) : (
      // the one total, on both faces: what is still spendable today
      // across every budget (d.simple, the email's figure)
      <div className="hero-remaining">{money(d.simple.left_today)}</div>
    ),
    sentence: () => (<>
      {/* how the month is going, the server's one sentence
          (todayview.headline): its colour is the verdict's, and it opens
          Monthly budget for the day on view, where that month's plan and
          money map are */}
      <Link to={todayScreenHref("budget", dayOnView)}
            className="hero-sentence"
            style={{ color: v.cls === "m" ? "var(--ink)"
                       : d.headline!.tone === "over"
                         ? "var(--red)" : "var(--green)" }}
            aria-label={one ? `${v.label}. ${d.headline!.text}` : undefined}
            title="the month's budget, bar by bar">
        {d.headline!.text}
      </Link>
      {/* directly under it: a budget nobody chose is called a guess,
          with the two things to do about it (the email carries the
          sentence alone) */}
      {starting && (
        <div className="sub" style={{ marginTop: ".3rem" }}>
          {starting.text}
          {starting.links && (<>
            {" "}<Link to={PLANNER_SCREEN} style={{ fontWeight: 600 }}>
              {STARTING_BUDGET_REVIEW} ›</Link>
            {" · "}
            <button type="button" className="linkish"
                    style={{ fontWeight: 600 }} onClick={acceptStarting}>
              {STARTING_BUDGET_ACCEPT}</button>
          </>)}
        </div>
      )}
    </>),
    // older-server path: stands in for `headline` — the verdict word, the
    // pace line and the month line, as they read before the sentence
    "old-lines": () => (
      <div className="hero-verdict">
        {/* a one-number month with no income to start from has no
            verdict to give: the sentence beside it asks for the paycheck */}
        {one?.state !== "no_income" && (
        <span className={`hv-state ${v.cls === "r" ? "neg"
                                     : v.cls === "m" ? "mut" : "pos"}`}>
          {d.verdict_label
            ?? (d.verdict === "OVER BUDGET" ? "Over budget"
              : d.verdict === "UNDER BUDGET" ? "Under budget" : "On budget")}
        </span>)}
        {/* pace carries the same good/bad color as the verdict word —
            it is the same signal, said in dollars */}
        {d.pace_line && (
          <span className={`hv-delta ${v.cls === "r" ? "neg"
                                     : v.cls === "m" ? "mut" : "pos"}`}>
            {d.pace_line}</span>
        )}
        {/* the month's one figure on Today; its bars and the plan
            live on Budget, so the figure opens it */}
        {/* (a one-number month's sentence already is the month's
            figure; its link to Budget rides with the lines below) */}
        {!one && (
        <Link to="/budget" className="hv-month sub"
              style={{ color: "var(--mut)", textDecoration: "none" }}
              title="the month's budget, bar by bar">
          <b className={remaining < 0 ? "neg" : ""}>
            {money(Math.abs(remaining))}</b>
          {" "}{d.month_words} ›
        </Link>)}
      </div>
    ),
  };
  const HERO_PARTS: TodayBlock[] = ["label", "number", "sentence", "old-lines"];

  // every block of the page; todayBlocks decides which are drawn and in
  // what order
  const draw: Partial<Record<TodayBlock, () => ReactNode>> = {
    // a two-factor recovery pending on this account — the notice can
    // still be undone, and only Settings → Your account cancels it
    recovery: () => me.data?.factor_reset_pending && (
      <Note tone="bad" style={{ margin: "1rem 0 0" }}>
        <span style={{ flex: 1 }}>
          Someone asked for a recovery that removes this account's
          two-factor methods. It lands {mmdd(localDayOf(me.data.factor_reset_pending))}.
          {" "}Not you?{" "}
          <Link to="/settings/security">Cancel it under Your account</Link>
        </span>
      </Note>
    ),
    // past-day view (back-nav): the banner is THE way home. The
    // forward-looking facts — cash ahead, alerts, the cash notice — are
    // now-facts, not that-day facts; the server already sends them empty,
    // so the blocks below hide without forking.
    "past-day": () => (
      <div className="note info" style={{ margin: "1rem 0 0" }}>
        <span style={{ flex: 1 }}>
          Viewing a past day — {mmdd(d.date)}. Cash forecast and alerts
          are hidden (they describe now, not this day).
        </span>
        <Link to="/" style={{ whiteSpace: "nowrap", fontWeight: 600 }}>
          ‹ back to today</Link>
      </div>
    ),
    // no budget saved: whoever runs setup gets one line straight to the
    // planner, where a budget is set …
    "set-budget": () => (
      <Link to={PLANNER_SCREEN} className="needsrow setup">
        <b style={{ flex: 1 }}>{SET_BUDGET_LINE}</b>
        <span className="needsrow-go" aria-hidden="true">›</span>
      </Link>
    ),
    // … and someone who cannot is told why the page has no numbers,
    // instead of being left with a blank one (the phone's card)
    "no-plan": () => (
      <div className="card"><p className="mut" style={{ margin: 0 }}>
        {PLAN_NOT_SET_UP}</p></div>
    ),
    // THE hero: the label, the number, the one sentence — nothing else
    // shares the first screen with them
    label: () => (
      <div className="card">
        {blocks.filter((b) => HERO_PARTS.includes(b)).map((b) => (
          <Fragment key={b}>{heroPart[b]?.()}</Fragment>))}
        {one && (
          // a one-number month's own second line, and the doors behind
          // its total
          <div>
            {one.note && (
              <div className="sub" style={{ marginTop: ".3rem" }}>
                {one.state === "no_income"
                  ? <>{one.note} · <Link to="/bills">Bills &amp; Income ›</Link></>
                  : one.note}</div>)}
            <div className="sub" style={{ marginTop: ".4rem", fontSize: 12 }}>
              <Link className="catlink" to={tileTo("Everything else")}>
                what it was spent on ›</Link>
              {" · "}<Link to="/budget">budget ›</Link>
            </div>
          </div>
        )}
      </div>
    ),
    // the one next thing, as ONE row: what it is and, when more wait, a
    // single count of the rest — opening where it is dealt with
    "next-thing": () => next ? (
      <Link to={next.to} className={`needsrow ${sevClass(next.severity)}`}>
        {next.lead && <b style={{ flexShrink: 0 }}>{next.lead}</b>}
        <span className="needsrow-msg">{next.text}</span>
        {next.more > 0 && (
          <span className="sub" style={{ flexShrink: 0 }}>
            {nextThingMore(next.more)}</span>)}
        <span className="needsrow-go" aria-hidden="true">›</span>
      </Link>
    ) : null,
    // SUMMARY: a full-width map-height track, DAY-scoped (no pace tick:
    // the day is the unit), and a chip per budget. The chip strings come
    // composed from the server (d.simple), the same ones the daily email
    // renders, so the surfaces cannot drift.
    meter: () => (
      <div className="card">
        <span style={{ display: "block" }}
              title={`spent ${money(daySpent)} of ${money(dayAllow)} today`}>
          <Track row={dayRow(daySpent, dayAllow)} />
        </span>
        <div className="hw-chips" style={{ marginTop: ".7rem" }}>
          {d.simple.chips.map((c) => (
            <span key={c.text} className={`hw-chip ${c.tone}`}>
              {c.text}</span>
          ))}
        </div>
        {d.sweep_line && (
          <div className="sub" style={{ marginTop: ".4rem", fontSize: 12 }}>
            {d.sweep_line}</div>
        )}
      </div>
    ),
    // DETAIL: under the total, a row a budget
    "bucket-rows": () => (
      <div className="card">
        {tiles.map(([label, a]) => {
          const overT = a!.left_today < -0.5;
          // nothing to hand out and nothing spent (server-decided): ONE
          // line, not a big $0 over an empty bar and a caption saying it
          // again. Same words in the email and the app.
          if (a!.zero_day && !overT) return (
            <div key={label} style={{ marginTop: ".7rem", fontSize: 13 }}>
              <Link className="catlink" to={tileTo(label)}><b>{a.title ?? label}</b></Link>
              <span className="sub"> $0 today</span>
              {a!.daily_note && (<>
                <span className="sub"> · </span>
                <span className={`sub ${a!.rate < a!.plan ? "neg" : "pos"}`}>
                  {a!.daily_note}</span>
              </>)}
              {a!.recover_note && (
                <span className="sub"> · {a!.recover_note}</span>)}
            </div>
          );
          // meter is DAY-scoped, not month-scoped: fill = today's spend
          // of today's allowance. The month gauges already live in the
          // Monthly budget card, so a month meter up here would say the
          // same thing twice. Numbers stack under the label — the whole pane keeps
          // one left-aligned anatomy, matching the simple face.
          return (
            <div key={label} className="drow" style={{ marginTop: ".7rem" }}>
              {/* the label opens the rows behind the number: the
                  category's ledger for the month on view */}
              <div className="drow-l"><Link className="catlink" to={tileTo(label)}><b>{a.title ?? label}</b></Link></div>
              {/* the number keeps the tiles' 26px weight — the row
                  layout is free to change, the number's prominence is
                  not */}
              {/* an over-budget row says so in the figure's place at
                  every width, as the app does; the lines under it are
                  the same at every width */}
              <div className={`htile-big drow-n ${overT ? "neg" : ""}`}>
                {overT ? <>over by {money(-a!.left_today)}</>
                  : money(a!.left_dollars)}</div>
              {/* the line under the figure — the server's words, shown at
                  every width, as the app and the email show them */}
              <div className={`sub drow-s ${overT ? "neg" : ""}`}
                   style={{ fontSize: 12 }}>{a!.day_line}</div>
              <span style={{ display: "block", marginTop: 3 }}
                    title={`spent ${money(a!.spent_today)} of ${
                      money(a!.today_allowance)} today`}>
                <Track row={dayRow(a!.spent_today, a!.today_allowance)} />
              </span>
              {/* what this category's daily budget was and what the
                  month's spending has moved it to — server-composed,
                  same words in the email. Colored by
                  the note's own polarity: a reduced daily is bad news,
                  a raised one good. rate < plan is exactly the server's
                  "reduced" (rounding is monotonic), so no string peeking */}
              {a!.daily_note && (
                <div className={`sub ${
                  a!.rate < a!.plan ? "neg" : "pos"}`}
                     style={{ fontSize: 12, marginTop: 1 }}>{a!.daily_note}</div>
              )}
              {/* the question a reduced daily raises — how many no-spend
                  days bring it back — server-composed, same words in
                  the email */}
              {a!.recover_note && (
                <div className="sub" style={{ fontSize: 12, marginTop: 1 }}>
                  {a!.recover_note}</div>
              )}
            </div>
          );
        })}
      </div>
    ),
    // the face toggle scopes the WHOLE page: summary = the number, its
    // sentence and the day's meter; detail adds the per-budget rows and
    // the doors to goals, the month's budget and the cash timeline. A
    // preference, not information, so it sits below the first screenful.
    // Remembered server-side, so mobile follows the same choice — except
    // on a demo, which refuses settings writes, where it is per-device.
    // Hidden from a viewer: today_view saves through /api/settings, which
    // the server refuses for them, so an unguarded toggle would flip and
    // silently snap back.
    "view-toggle": () => (
      <div style={{ display: "flex", justifyContent: "flex-end",
                    alignItems: "center", gap: ".5rem", marginTop: "1rem" }}>
        {/* a bare pair of words reads as a caption; the label and the
            capitals make it a control */}
        <span className="sub" id="today-view-label">View</span>
        <SegmentedControl labelledBy="today-view-label" size="sm"
          value={adv ? "detail" : "summary"} onChange={setFace}
          options={[{ value: "summary", label: "Summary" },
                    { value: "detail", label: "Detail" }]} />
      </div>
    ),
    // what stands behind the number: pinned bills, the auto-scale note,
    // the cash sentence, what is driving an overrun
    supporting: () => hasSupporting ? (
      <div className="card">
        {/* what the number covers, once, in plain words — the phone's
            sentence and the email's */}
        {!one && d.is_today && (
          <div className="sub" style={{ marginTop: 0 }}>
            {LEFT_TODAY_COVERS}</div>
        )}
        {/* PINNED BILLS — bills flagged "pin to Today" in their settings.
            Envelope pins say what's left in the pool this period; fixed
            pins say what's still to go out and when. Sentences are
            server-composed (bill_cards) — same words in the email. */}
        {(d.bill_cards ?? []).length > 0 && (
          <>
            <div className="sub hero-todaylbl" style={{ marginTop: ".8rem" }}>
              Pinned bills</div>
            <div>
              {d.bill_cards.map((c) => (
                <div key={c.label} style={{ marginTop: ".7rem" }}>
                  {/* number under the label, left — the pane's one
                      anatomy; the label opens the bill's history */}
                  <div><Link className="catlink"
                             to={"/bills/history?payee=" + encodeURIComponent(c.label)}>
                    <b>{c.label}</b></Link></div>
                  <div className={`htile-big ${c.over ? "neg" : ""}`}>
                    {money(c.left)}</div>
                  <div className="sub" style={{ fontSize: 12 }}>
                    {c.kind === "envelope" ? "left · " : "to go · "}{c.sub}
                  </div>
                  {/* post tick at today's position in the card's period
                      (month, or year for annual pools) — the money map's
                      pace idiom; full-width row like the category rows
                      above */}
                  <span style={{ position: "relative", display: "block",
                                 marginTop: 3 }}>
                    <span className="bartrack" style={{ display: "block" }}>
                      <i style={{ position: "absolute",
                                  inset: "0 auto 0 0",
                                  background: c.over
                                    ? "var(--red)" : "var(--green)",
                                  width: `${Math.max(3, c.frac * 100)}%` }} />
                    </span>
                    <i className="bartick"
                       style={{ left: `${Math.min(99, c.pace_frac * 100)}%` }} />
                  </span>
                  {c.status && (
                    <div className={`sub ${c.status_tone ?? ""}`}
                         style={{ fontSize: 12, marginTop: 1 }}>
                      {c.status}</div>
                  )}
                </div>
              ))}
            </div>
          </>
        )}
        {d.variable_scale && (
          <div className="sub" style={{ marginTop: ".4rem", color: "var(--amber)" }}>
            {tightMonthLine(d.variable_scale,
              `Variable budgets auto-scaled from ${money(d.variable_scale.static_total)} to fit this month's bills.`)}</div>
        )}
        {cashLine && (
          // the sentence is the server's (todayview.cash_sentence, or the
          // quiet heavier-month line): the app and both emails print the
          // same words
          <div className={`hero-watch ${cashLine.bad ? "bad" : ""}`}>
            <span className="wdot" /><span>{cashLine.text}</span>
          </div>
        )}
        {/* the WHY, over-budget only — a good day is QUIET, so this does
            not render on every verdict: one scannable row of merchant
            chips, the full
            per-category sentences behind an expander. Chips and sentences
            are server-composed so the three surfaces cannot drift. */}
        {(d.why_chips ?? []).length > 0 && (
          <div className="hero-why">
            <div className="hw-line">
              <span className="hw-k">Biggest spends:</span>
              <span className="hw-chips">
                {d.why_chips!.map((c) => (
                  <span key={c.payee} className="hw-chip" title={c.payee}>
                    <span className="hw-payee">{c.payee}</span>{" "}
                    <b className="neg">{money(c.amount)}</b>
                    {c.count > 1 && <span className="sub"> {c.count}×</span>}
                  </span>
                ))}
              </span>
            </div>
            {d.why && d.why.entries.length > 0 && (
              <details className="hw-more">
                <summary>by category ▸</summary>
                {d.why.entries.map((e) => (
                  <div key={e.name} style={{ margin: ".15rem 0" }}>
                    {/* the line's bucket is a tile's bucket: same door */}
                    <Link className="catlink" to={tileTo(e.name)}><b>{e.title ?? e.name}</b></Link>{" "}
                    <span className={e.tone === "over" ? "neg"
                      : e.tone === "under" ? "pos" : "sub"}>{e.text}</span>
                  </div>
                ))}
                {/* the server writes a recovery sentence when over;
                    mobile renders it too */}
                {d.why.recovery && (
                  <div className="sub" style={{ marginTop: ".3rem" }}>
                    {d.why.recovery}
                  </div>
                )}
              </details>
            )}
          </div>
        )}
      </div>
    ) : null,
    "goals-row": () => detailRow("goals"),
    "budget-row": () => detailRow("budget"),
    "cash-row": () => detailRow("cash"),
    // the header's ? is this page's help link
    help: () => null,
  };

  return (
    <>
      {blocks.filter((b) => b === "label" || !HERO_PARTS.includes(b))
        .map((b) => (
          <Fragment key={b}>
            {draw[b]?.()}
            {/* an unread setup state is not "setup finished": the failed
                line sits where the setup row would, under the hero */}
            {(b === "label" || b === "set-budget" || b === "no-plan")
              && d.is_today && runsSetup && ob.data === undefined
              && ob.isError && (
              <FailedLine q={ob} what="the setup progress" />)}
          </Fragment>
        ))}
    </>
  );
}
