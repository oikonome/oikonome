// The cards Today opens on their own pages — Savings goals, Monthly
// budget and Cash timeline — each moved whole from the Today page
// (specs/today-layout.md). Every figure and sentence is the server's; a
// page reads the same Today query as the home lens, for the day on view.
// The phone keeps the same cards in mobile/src/components/today-cards.tsx.
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { api, dueLabel, mmdd, money, type TodayFull, type Txn,
         catLabel } from "../api/client";
import AreaChart from "./AreaChart";
import MoneyMap from "./MoneyMap";
import { sentPlanRows, sentPlanTotal } from "./PlanBars";
import { FailedLine } from "./Loaded";
import PageSkeleton from "./PageSkeleton";
import SegmentedControl from "./SegmentedControl";
import ForecastRecord from "./ForecastRecord";
import { autopayMarks, dueMarks } from "../pages/Today";
import { noCheckingLinked, startingBudgetLine } from "../todaylayout";
import { planSpare, TRANSFERS_NOT_COUNTED } from "../moneymath";

// one row of the cash timeline after today, as the table prints it
type TimelineRow = {
  date: string; amount: number; label: string; bal_now: number | null;
  bal_stmt: number | null; kind: "event" | "month_end"; card?: string | null;
  // cash after card balances that day (the server's after_cards)
  after_cards?: number | null;
};

// the plan line's arrow, held to the figure after it by a no-break space
function Arrow() {
  return <span className="mut" aria-hidden="true">→{"\u00a0"}</span>;
}

/** The frame of a page Today opens: the day's payload (the `?date=` the
 *  page was opened with, or the live day — the home lens's own query, so
 *  it paints at once), its loading and failed states, the page's name,
 *  and the way back to that day. */
export function TodayDayPage({ title, children }:
    { title: string; children: (d: TodayFull) => React.ReactNode }) {
  const [sp] = useSearchParams();
  const raw = sp.get("date") ?? "";
  const date = /^\d{4}-\d{2}-\d{2}$/.test(raw) ? raw : null;
  const q = useQuery({ queryKey: ["today", date ?? "now"],
                       queryFn: () => api.todayFull(date ?? undefined) });
  if (q.isPending) return <PageSkeleton />;
  if (q.isLoadingError) return <FailedLine q={q} what={title} />;
  const d: TodayFull = q.data;
  return (
    <>
      <div className="lenshead">
        <h1>{title}</h1>
        <Link to={d.is_today ? "/" : `/?lens=today&date=${d.date.slice(0, 10)}`}
              style={{ whiteSpace: "nowrap" }}>‹ Today</Link>
      </div>
      {!d.is_today && (
        <div className="note info" style={{ margin: "1rem 0 0" }}>
          <span style={{ flex: 1 }}>Viewing a past day — {mmdd(d.date)}.</span>
        </div>
      )}
      {children(d)}
    </>
  );
}

/** Savings goals: ledger-verified progress and pace, a row a goal. */
export function GoalsCard({ d }: { d: TodayFull }) {
  return (
    <div className="card">
      <div className="sub" style={{ textTransform: "uppercase",
            letterSpacing: ".03em" }}>Savings goals</div>
      {d.savings_goals.filter((g) =>
          !(g.plan_only && !g.monthly_plan && !g.target)).map((g) => (
        <div key={g.name} style={{ marginTop: ".55rem" }}>
          <div style={{ display: "flex", gap: ".6rem", flexWrap: "wrap",
                        alignItems: "baseline" }}>
            <b>{g.name}</b>
            {g.plan_only ? (
              <>
                <span className="mut" style={{ fontSize: 13 }}>
                  plan {money(g.monthly_plan)}/mo</span>
                <span className="mut" style={{ fontSize: 13,
                      marginLeft: "auto" }}>
                  {g.needs_account
                    ? "match words need an account — pick one on the "
                      + "Budget page"
                    : "plan only — set a destination account on the "
                      + "Budget page to track progress"}</span>
              </>
            ) : (
              <>
                {/* open-ended goal (no target): "$X saved" + what
                    the last 3 months saved — never "of $0" */}
                <span className="mut" style={{ fontSize: 13 }}>
                  {money(g.saved ?? 0)}{g.target ? <> of {money(g.target)}
                  </> : " saved"}
                  {g.pct != null && <> ({g.pct}%)</>}</span>
                <span className="mut" style={{ fontSize: 13,
                      marginLeft: "auto" }}>
                  {!g.target
                    ? ((g.saved_90d ?? 0) > 0
                        ? `${money(g.saved_90d!)} in the last 3 months`
                        // withdrawals outweighing deposits is not
                        // the same news as nothing arriving
                        : g.contributed_90d
                          ? "no net saving in the last 3 months"
                          : "no contributions in 3 months")
                    : g.pct != null && g.pct >= 100 ? "funded ✓"
                    : g.on_pace === false
                      ? <b className="neg">behind schedule for {mmdd(g.target_date!)}</b>
                    : g.on_pace ? `on track for ${mmdd(g.target_date!)}`
                    : g.eta ? `~${mmdd(g.eta)} at the current rate`
                    : g.contributed_90d
                      ? "no net saving in the last 3 months"
                    : "no contributions in 3 months"}</span>
              </>
            )}
          </div>
          {!g.plan_only && !!g.target && (
            <span className="bartrack" style={{ display: "block",
                marginTop: ".25rem" }}>
              <i style={{ position: "absolute", inset: "0 auto 0 0",
                  background: "var(--green)",
                  width: `${Math.min(100, g.pct ?? 0)}%` }} />
            </span>
          )}
        </div>
      ))}
    </div>
  );
}

/** The month's plan as one line — monthly facts, so it leads the Monthly
 *  budget page instead of sitting under the day's number. */
function PlanLine({ d }: { d: TodayFull }) {
  const one = d.one_number ?? null;
  // a one-number month's plan is the sum itself, in the server's words
  // (one_number.line)
  if (one?.line) return (
    <div className="planflow sub"
         style={{ fontSize: 13, display: "flex", gap: ".55rem",
                  flexWrap: "wrap", alignItems: "baseline" }}>
      <span>Plan: <span style={{ color: "var(--ink)" }}>{one.line}</span></span>
      <Link to="/budget" style={{ marginLeft: "auto", fontSize: 12 }}>
        budget →</Link>
    </div>);
  // the terms in the whole dollars the server rounded to the printed
  // excess (plan_line), so the line adds up as printed; no plan line (no
  // income yet) prints nothing in its place
  if (one || !d.plan_line) return null;
  const pl = d.plan_line;
  return (
    <div className="planflow"
         style={{ fontSize: 13, display: "flex", gap: ".55rem",
                  flexWrap: "wrap", alignItems: "baseline" }}>
        <span className="sub">Plan:</span>
        <span className="sub"><b style={{ color: "var(--ink)" }}>{money(pl.income)}</b> in</span>
        {/* each arrow rides with the figure it leads to, so a wrapped
            line never ends on an arrow or starts a figure without one */}
        {/* the plan's own figures — bills evened over the year, the
            budgets as set — the basis the excess is computed from,
            so the chain adds up (same figures and words as the email) */}
        <span className="sub"><Arrow /><b style={{ color: "var(--ink)" }}>{money(pl.bills)}</b> {d.plan_bills_label ?? "bills"}
          {/* this month against the average — the server's words */}
          {d.bills_weight && <> ({d.bills_weight})</>}</span>
        <span className="sub"><Arrow /><b style={{ color: "var(--ink)" }}>{money(pl.to_spend)}</b> to spend</span>
        {pl.saved !== null && (
          <span className="sub"><Arrow /><b style={{ color: "var(--ink)" }}>{money(pl.saved)}</b> saved</span>)}
        {/* the excess in the Budget summary's words and tone — "planned
            excess", "· none this month" once the overrun has used it
            up (todayview.plan_excess_words) */}
        <span className="sub"><Arrow /><b className={d.plan_excess_words
            ? d.plan_excess_words.tone : pl.excess >= 0 ? "pos" : "neg"}>
          {planSpare(d.plan_excess_words, money(pl.excess)).figure}</b>
          {" "}{planSpare(d.plan_excess_words, money(pl.excess)).text}</span>
        {/* sweep goals sit beside the chain, not inside it — the
            sentence is server-composed so no surface can drift */}
        {d.sweep_line && (
          <span className="sub">· {d.sweep_line}</span>
        )}
        <Link to="/budget" style={{ marginLeft: "auto", fontSize: 12 }}
          title="rework income, budgets, carve-outs and the savings plan">
          balance the budget →</Link>
      </div>
  );
}

/** Monthly budget: the plan line, then the money map with its footnotes
 *  (non-monthly bills, bills not yet posted, charges the bank withdrew). */
export function BudgetCard({ d }: { d: TodayFull }) {
  // the footnote's two kinds of missed bill: never posted, and posted then
  // withdrawn by the bank feed (the fourth slot; an older server omits it)
  const lateBills = d.overdue_unpaid.filter((o) => !o[3]);
  const goneBills = d.overdue_unpaid.filter((o) => !!o[3]);
  const starting = startingBudgetLine(d, { viewer: true, demo: false });
  return (
    <div className="card">
      <h2>Monthly budget</h2>
      {/* a budget the app guessed says so here too, in the server's
          words (Today carries the two links) */}
      {starting && (
        <div className="sub" style={{ margin: "0 0 .4rem" }}>
          {starting.text}</div>)}
      <PlanLine d={d} />
        <MoneyMap
          rows={sentPlanRows(d.plan_rows ?? [])}
          total={sentPlanTotal(d.plan_total)}
          footnote={(d.overdue_unpaid.length > 0 || d.irregular_bills.length > 0) && (
            <div className="sub" style={{ fontSize: 12, marginTop: ".2rem" }}>
              {d.irregular_bills.length > 0 && (
                <>Non-monthly bills this month:{" "}
                  {d.irregular_bills.slice(0, 4).map((i, k) => (
                    <span key={k}>{i.payee} <b>{money(i.amount)}</b> ({i.label})
                      {k < Math.min(d.irregular_bills.length, 4) - 1 ? " · " : ""}</span>
                  ))}</>
              )}
              {d.irregular_bills.length > 0 && lateBills.length > 0 && <br />}
              {lateBills.length > 0 && (
                <>Scheduled but not yet posted:{" "}
                  {lateBills.slice(0, 4).map(([p, a, due], i) => (
                    <span key={i}>{p} {money(a)} (due {mmdd(due)})
                      {i < Math.min(lateBills.length, 4) - 1 ? ", " : ""}</span>
                  ))}</>
              )}
              {/* a charge the bank feed withdrew is not a bill that never
                  posted — its own line, in the email's words */}
              {(d.irregular_bills.length > 0 || lateBills.length > 0)
                && goneBills.length > 0 && <br />}
              {goneBills.length > 0 && (
                <span style={{ color: "var(--amber)" }}>withdrawn by the bank feed:{" "}
                  {goneBills.slice(0, 4).map(([p, a, , on], i) => (
                    <span key={i}>{p} {money(a)} ({mmdd(on)})
                      {i < Math.min(goneBills.length, 4) - 1 ? ", " : ""}</span>
                  ))}</span>
              )}
            </div>
          )} />
      {/* the money that moves without being spent, and how to count one
          that was */}
      <div className="sub" style={{ fontSize: 12, marginTop: ".5rem" }}>
        {TRANSFERS_NOT_COUNTED}</div>
      </div>
  );
}

/** Cash timeline: cash's ONE home — checking / cards / month-end KPIs,
 *  the chart, and recent activity flowing into the scheduled events
 *  across a TODAY divider. Events show through the forecast low point;
 *  the rest behind the expander. The card scenario and "all events" are
 *  this card's own controls. */
export function CashCard({ d }: { d: TodayFull }) {
  const [allEvents, setAllEvents] = useState(false);
  // the card scenario the cash chart and timeline show; "Your usual" is
  // the server's headline and the default
  const [scenKey, setScenKey] = useState<string>("usual");
  // no checking account (card-only or savings-only): cash ahead is
  // unknown, not $0 — the forecast's walk starts from nothing, so it is
  // not shown
  const noChecking = noCheckingLinked(d.runway);
  const fc = noChecking ? null : d.forecast;
  const p0 = fc?.pace_stmt ?? null;
  // the three card scenarios as the server sent them (your usual, pay all
  // cards now, pay on the due date), each with its walk, low point in
  // words, chart lines and timeline rows — printed, never worked out here
  const scens = fc?.scenarios !== undefined ? (fc?.scenarios ?? []) : null;
  const scen = scens?.find((x) => x.key === scenKey) ?? scens?.[0] ?? null;
  // start of the recent window: yesterday, or today itself on the 1st
  const yesterday = d.yesterday ?? d.date;
  // the recent window's variable spending: the server's sum, the figure
  // the email prints
  const recentSum = d.recent_variable_spending ?? null;
  // ---- cash timeline: recent activity + scheduled events, one table ----
  // Past = the month's paid ✓ bill rows (they arrive in forecast_rows with
  // no balance) and the recent variable transactions; future = the
  // scheduled events, shown through the forecast low point by default.
  const paidRows = d.forecast_rows.filter(
    (r) => r.bal_now === null && r.bal_stmt === null && r.date <= d.date);
  // the selected scenario's rows after today; an older server's
  // forecast_rows otherwise (older-server path: stands in for `scenarios`)
  const futureRows: TimelineRow[] = scen
    ? scen.rows.map((r) => ({ date: r.date, amount: r.amount ?? 0, label: r.label,
                              bal_now: r.balance, bal_stmt: r.balance, kind: r.kind,
                              card: r.card ?? null, after_cards: r.after_cards }))
    : d.forecast_rows.filter((r) => !paidRows.includes(r));
  const lowDate = (scen ?? p0)?.min_date ?? null;
  // the month-end row always shows: the tile above quotes its balance
  const preLow = lowDate
    ? futureRows.filter((r) => r.kind === "month_end" || r.date <= lowDate)
    : futureRows;
  const shownFuture = allEvents || preLow.length === 0 ? futureRows : preLow;
  const hiddenCount = futureRows.length - shownFuture.length;
  // The card scenarios differ only in payment TIMING — converged lows mean
  // one balance column tells the whole story (mirrors the KPI collapse).
  const lows = fc ? [
    { label: "pay all cards now", short: "cards now", s: fc.pace_now },
    { label: "autopay statement", short: "autopay", s: fc.pace_stmt },
  ] : [];
  const converged = scen !== null || (lows.length > 0 &&
    lows.every((l) => l.s.min === lows[0].s.min
                      && l.s.min_date === lows[0].s.min_date));
  // balance columns: none without a forecast (every cell would be a dot —
  // the set-your-balance prompt in the hero already says why), one when
  // the card scenarios agree, two when they differ
  // cash after card balances beside the selected scenario's balance,
  // headed in the server's words; absent from an older server's rows
  const afterLabel = scen && fc?.after_cards_label
    && scen.rows.some((r) => r.after_cards != null) ? fc.after_cards_label : null;
  const balCols = !fc ? 0 : converged ? (afterLabel ? 2 : 1) : 2;
  const pastBal = balCols === 1
    ? <td className="num mut c-bal c-none">·</td>
    : balCols === 2
      ? <><td className="num mut hide-m">·</td>
          <td className="num mut c-bal c-none">·</td></>
      : null;

  const txnLabel = (r: Txn) =>
    r.item_summary ? <>{r.payee} — <i>{r.item_summary}</i></> : r.payee;

  return (
    <div className="card">
      <h2>Cash timeline{" "}
        <span className="sub" style={{ fontWeight: 400 }}>
          {fc ? <>recent activity &amp; next {fc.days} days</>
              : <>({mmdd(yesterday)} – {mmdd(d.date)} · everyday spending {money(recentSum)})</>}
        </span></h2>
      {fc && (
        <div style={{ display: "flex", gap: "1.4rem", flexWrap: "wrap", alignItems: "baseline" }}>
          <div><span className="sub">checking now</span>
            <div className={`kpi sm ${fc.checking < 0 ? "neg" : ""}`}>{money(fc.checking)}</div></div>
          <div><span className="sub">card debt</span>
            <div className="kpi sm">{money(fc.card_debt)}</div></div>
          {/* paychecks still due, then the balance the month ends on —
              the same day the timeline's month-end row shows
              (todayview.month_end_left), with the server's note under
              it: what it is after, or why no paycheck is counted */}
          {typeof d.income_due_total === "number" && (
            <div><span className="sub" title="paychecks still due this month">
                paychecks still due</span>
              <div className="kpi sm pos">+{money(d.income_due_total)}</div>
              {(d.income_due_dates ?? []).length > 0 && (
                <div className="sub" style={{ fontSize: 11 }}>
                  {(d.income_due_dates ?? []).slice(0, 3).map(mmdd).join(", ")}</div>)}
            </div>
          )}
          {typeof d.month_end_left === "number" && (
            <div><span className="sub">{d.month_end_label ?? "left at month end"}</span>
              <div className={`kpi sm ${d.month_end_left >= 0 ? "pos" : "neg"}`}>
                {money(d.month_end_left)}</div>
              {d.month_end_note && (
                <div className="sub" style={{ fontSize: 11, maxWidth: "16rem" }}>
                  {d.month_end_note}</div>)}
              {/* what the cards still hold then, and the next card
                  payment after the month (todayview.month_end_left) */}
              {d.month_end_cards_note && (
                <div className="sub" style={{ fontSize: 11, maxWidth: "16rem" }}>
                  {d.month_end_cards_note}</div>)}
            </div>
          )}
          {/* each card scenario's low point, side by side in the
              server's words (todayview.low_words) */}
          {scens ? scens.map((x) => (
            <div key={x.key}><span className="sub">low — {x.label.toLowerCase()}</span>
              <div className={`kpi sm ${x.min < 0 ? "neg" : ""}`}
                   style={{ fontSize: 14 }}>{x.low_words}</div>
              {/* what that walk still holds on the cards on its low
                  day (todayview.low_cards_note) */}
              {x.low_cards_note && (
                <div className="sub" style={{ fontSize: 11, maxWidth: "16rem" }}>
                  {x.low_cards_note}</div>)}
            </div>
          )) : converged ? (() => {
            const s = lows[0].s;
            const negs = lows.filter((l) => l.s.negative_date);
            return (
              <div><span className="sub">low point</span>
                <div className={`kpi sm ${s.min < 0 ? "neg" : ""}`}>
                  {money(s.min)} <span className="sub">{mmdd(s.min_date)}</span></div>
                {negs.length > 0 && (
                  <div className="sub" style={{ fontSize: 11 }}>
                    {/* one shared date collapses too — "full balance
                        7/16 · cards now 7/16 · autopay 7/16" is noise */}
                    {negs.every((l) =>
                        l.s.negative_date === negs[0].s.negative_date)
                      ? `negative from ${mmdd(negs[0].s.negative_date!)}`
                      : "negative from: " + negs.map((l) =>
                          `${l.short} ${mmdd(l.s.negative_date!)}`).join(" · ")}
                  </div>
                )}
              </div>
            );
          })() : lows.map((l) => (
            <div key={l.label}><span className="sub">low — {l.label}</span>
              <div className={`kpi sm ${l.s.min < 0 ? "neg" : ""}`}>
                {money(l.s.min)} <span className="sub">{mmdd(l.s.min_date)}</span></div>
              {l.s.negative_date && (
                <div className="sub" style={{ fontSize: 11 }}>
                  negative from {mmdd(l.s.negative_date)}</div>
              )}
            </div>
          ))}
        </div>
      )}
      {/* fc_chart as a static line: h=220, zero_line, fill,
          critical-date marker (todayview.build_context):
          autopay statement is the primary series */}
      {/* one selector for the chart and the timeline below it */}
      {fc && scens && scens.length > 1 && (
        <SegmentedControl label="Card payments" size="sm"
          value={scen?.key ?? null} onChange={setScenKey}
          style={{ margin: ".4rem 0 .2rem" }}
          options={scens.map((x) => ({ value: x.key, label: x.label }))} />
      )}
      {fc && scen && (
        <AreaChart variant="static" height={220}
          subject={`Cash timeline for the next ${fc.days} days, ${scen.label.toLowerCase()}`}
          points={scen.series}
          zeroLine
          markX={(() => { const i = scen.series.findIndex(([, v]) => v < 0);
                          return i === -1 ? null : i; })()}
          markLabel={scen.runs_out_label}
          // each card's due dates in every scenario; the dated payments
          // (older-server path: stands in for `due_marks`)
          events={scen.due_marks !== undefined
            ? dueMarks(scen.series, scen.due_marks ?? [])
            : autopayMarks(scen.series, scen.marks)}
          // the range the forecast's own past misses suggest,
          // shaded, once the server sends it; the same walk in a
          // heavier month, dashed beside it, until then
          band={scen.band ?? undefined}
          second={scen.band ? undefined : scen.heavy ?? undefined}
          labels={[scen.label, scen.band ? scen.band_label ?? ""
                                         : scen.heavy_label ?? ""]}
          // the hovered day lists the other scenarios' balances too
          tipExtra={(scens ?? []).filter((x) => x.key !== scen.key)
            .map((x) => ({ name: x.label, points: x.series }))} />
      )}
      {/* older-server path: stands in for `scenarios` */}
      {fc && !scens && (
        <AreaChart variant="static" height={220}
          subject={`Cash timeline for the next ${fc.days} days, autopay statement balance`}
          points={fc.pace_stmt.series}
          second={fc.pace_now.series}
          zeroLine
          markX={(() => { const i = fc.pace_stmt.series.findIndex(([, v]) => v < 0);
                          return i === -1 ? null : i; })()}
          // the server's mark, in the page's MM/DD/YY
          markLabel={fc.runs_out_label}
          events={autopayMarks(fc.pace_stmt.series, fc.card_autopay)}
          labels={["autopay statement balance", "pay all cards now"]} />
      )}
      {/* the one-offs the daily pace leaves out — the server's
          sentence, the app's and the email's */}
      {fc?.pace_note && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.pace_note}</div>
      )}
      {/* the band's sentence while it is drawn — the server's */}
      {scen?.band_text && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {scen.band_text}</div>
      )}
      {/* how close the forecast has landed (todayview.score_sentences):
          the line opens the record; the lean and the first weeks'
          note print as sent */}
      {fc?.score?.text && <ForecastRecord text={fc.score.text} />}
      {fc?.score?.bias_text && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.score.bias_text}</div>
      )}
      {/* how close the quoted low has landed — absent from an older
          server */}
      {fc?.score?.low_text && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.score.low_text}</div>
      )}
      {fc?.score?.note && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.score.note}</div>
      )}
      {/* card spending the selected walk still owes when it ends */}
      {scen?.cards_note && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {scen.cards_note}</div>
      )}
      {/* when card spending reaches checking — the server's words */}
      {fc?.card_timing_note && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.card_timing_note}</div>
      )}
      {/* a paycheck the forecast leaves out because it stopped
          arriving — the server's words */}
      {fc?.stopped_paychecks_note && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.stopped_paychecks_note}</div>
      )}
      {/* money the walk moves that no bill names (the bank's usual
          transfer to savings) — the server's words
          (todayview.counted_note); an older server sends none */}
      {fc?.counted_note && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.counted_note}</div>
      )}
      {/* own-account transfers the forecast leaves out — the
          server's words (todayview.transfers_note) */}
      {fc?.transfers_note && (
        <div className="sub" style={{ fontSize: 12, marginTop: ".3rem" }}>
          {fc.transfers_note}</div>
      )}
      {/* .cash-tl + per-td c-* classes: index.css restacks each row
          into a two-line card at phone widths (the TxnTable pattern) —
          the nowrap/ellipsis cells otherwise squeeze the Event column
          to nothing on a phone. Desktop rendering is untouched. */}
      <table className="cash-tl" style={{ marginTop: ".6rem" }}>
        <thead><tr><th>Date</th><th>Event</th><th className="num">Amount</th>
          {afterLabel ? <><th className="num hide-m">{afterLabel}</th>
                <th className="num">Balance</th></>
            : balCols === 1 ? <th className="num">Balance</th>
            : balCols === 2 ? <><th className="num hide-m">Pay cards now</th>
                <th className="num">Autopay stmt</th></> : null}
        </tr></thead>
        <tbody>
          {paidRows.map((r, i) => (
            <tr key={`p${i}`}>
              <td className="mut c-date" style={{ whiteSpace: "nowrap", width: "1%" }}>{mmdd(r.date)}</td>
              <td className="mut c-label" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.label}</td>
              <td className="num mut c-amt" style={{ whiteSpace: "nowrap" }}>{money(r.amount)}</td>
              {pastBal}
            </tr>
          ))}
          {d.recent.map((r) => (
            <tr key={r.id}>
              <td className="mut c-date" style={{ whiteSpace: "nowrap", width: "1%" }}>{mmdd(r.date)}</td>
              <td className="c-label" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                <Link to="/transactions">{txnLabel(r)}</Link>
                {r.pending ? <span className="pill m" style={{ marginLeft: 6 }}>pend</span> : null}
                {/* its own line on a phone (.tl-cat), where a dot
                    would otherwise end the line above it */}
                <span className="sub tl-cat"><span className="tl-dot"> · </span>{catLabel(r.category)}</span>
              </td>
              <td className={`num c-amt ${r.amount < 0 ? "pos" : ""}`}
                  style={{ whiteSpace: "nowrap" }}>{money(-r.amount, true)}</td>
              {pastBal}
            </tr>
          ))}
          {fc && (
            <tr className="tr-today">
              <td colSpan={3 + balCols}
                  style={{ borderBottom: "1px solid var(--blue)",
                           padding: ".3rem .55rem" }}>
                <b style={{ fontSize: 12, color: "var(--blue)" }}>TODAY</b>
                <span className="sub"> · checking {money(fc.checking)} ·
                  recent everyday spending {money(recentSum)}</span>
              </td>
            </tr>
          )}
          {shownFuture.map((r, i) => (
            <tr key={`f${i}`}>
              <td className="mut c-date" style={{ whiteSpace: "nowrap", width: "1%" }}>{dueLabel(r.date, d.date)}</td>
              {/* a bill on a card is listed on its day and moves no
                  checking balance: greyed like a paid row */}
              <td className={`c-label ${r.bal_now === null || r.card ? "mut" : ""}`}
                  style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.label}</td>
              {/* the month-end row is a balance with no amount */}
              <td className={`num c-amt ${r.bal_now === null || r.card || r.kind === "month_end" ? "mut" : r.amount > 0 ? "pos" : ""}`}
                  style={{ whiteSpace: "nowrap" }}>{r.kind === "month_end" ? "" : money(r.amount)}</td>
              {/* without checking the walk's balances start from
                  nothing — the events stand, their balances do not */}
              {converged ? (
                <>
                  {afterLabel && (
                    <td className={`num hide-m ${!noChecking && r.after_cards != null && r.after_cards < 0 ? "neg" : "mut"}`}
                        style={{ whiteSpace: "nowrap" }}>{!noChecking && r.after_cards != null ? money(r.after_cards) : "·"}</td>
                  )}
                  <td className={`num c-bal ${r.bal_stmt !== null && r.bal_stmt < 0 ? "neg" : "mut"}`}
                      style={{ whiteSpace: "nowrap" }}>{r.bal_stmt !== null ? money(r.bal_stmt) : "·"}</td>
                </>
              ) : (
                <>
                  <td className={`num hide-m ${!noChecking && r.bal_now !== null && r.bal_now < 0 ? "neg" : "mut"}`}
                      style={{ whiteSpace: "nowrap" }}>{!noChecking && r.bal_now !== null ? money(r.bal_now) : "·"}</td>
                  <td className={`num c-bal ${!noChecking && r.bal_stmt !== null && r.bal_stmt < 0 ? "neg" : "mut"}`}
                      style={{ whiteSpace: "nowrap" }}>{!noChecking && r.bal_stmt !== null ? money(r.bal_stmt) : "·"}</td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {hiddenCount > 0 && !allEvents && (
        <button style={{ marginTop: ".55rem", borderRadius: 999,
                         padding: ".22rem .8rem", fontSize: 13 }}
                onClick={() => setAllEvents(true)}>
          all {futureRows.length} events →</button>
      )}
    </div>
  );
}
