// The cards Today opens on their own screens — the setup checklist,
// Savings goals, Monthly budget and Cash timeline — each moved whole from
// the Today screen (specs/today-layout.md). Every figure and sentence is
// the server's; a screen reads the same Today query as the tab, for the
// day on view. Mirrors webapp/src/components/TodayCards.tsx.
import { useQuery } from "@tanstack/react-query";
import { useLocalSearchParams, useRouter } from "expo-router";
import { useCallback, useMemo, useState, type ReactNode } from "react";
import { Pressable, ScrollView, StyleSheet, Text, View,
         useWindowDimensions } from "react-native";

import { FailedLine, StaleLine } from "./loaded";
import PullRefresh from "./pull-refresh";

import MoneyMap, { sentPlanRows, sentPlanTotal } from "./money-map";
import SegmentedControl from "./segmented-control";
import Sparkline from "./sparkline";
import ForecastRecord from "./forecast-record";
import TxnRow from "./txn-row";
import { Meter } from "./ui";
import { checklistSteps } from "./wizard-logic";
import { PrimaryCheckingPick } from "./wizard-primary-checking";
import { disclosure } from "../lib/a11y";
import { setHandedOffTxn, type Onboarding, type Txn,
         type TodayFull } from "../lib/api";
import { shiftYmd } from "../lib/dates";
import { autopayMarks, dueMarks, nearDay,
         noCheckingLinked, planSpare, startingBudgetLine,
         TRANSFERS_NOT_COUNTED } from "../lib/pure";
import { useRefetchWhenShown } from "../lib/focus";
import { useSession } from "../lib/session";
import { C, mmddyy, money } from "../lib/theme";

// dates carry the year, like the web's mmdd() — a truncated 08/10 reads
// wrong the moment a forecast or ETA crosses New Year
const mmdd = mmddyy;

/** The Today payload for the day on view: the tab's own query (same key,
 *  one fetch), so a screen opened from Today paints at once and a past
 *  day shows that day's card. */
export function useTodayDay(date: string | null) {
  const { client } = useSession();
  const q = useQuery({
    queryKey: date ? ["today", date] : ["today"],
    queryFn: () => client!.todayFull(date ?? undefined),
    enabled: !!client,
    placeholderData: (prev) => prev,
  });
  useRefetchWhenShown(q, ["today"]);
  return q;
}

/** The `date` a Today screen was opened with: a past day, or null for
 *  the live one. */
export function dayParam(v: string | string[] | undefined): string | null {
  const one = Array.isArray(v) ? v[0] : v;
  return one && /^\d{4}-\d{2}-\d{2}$/.test(one) ? one : null;
}

/** The frame of a screen Today opens: the day's payload (the `date` the
 *  screen was opened with, or the live day), its loading and failed
 *  lines, pull to refresh, and which day it is when that is not today. */
export function TodayDayScreen({ what, children }:
    { what: string; children: (d: TodayFull) => ReactNode }) {
  const p = useLocalSearchParams<{ date?: string }>();
  const q = useTodayDay(dayParam(p.date));
  const d = q.data;
  return (
    <ScrollView style={s.wrap} contentContainerStyle={s.content}
                refreshControl={<PullRefresh tintColor={C.accent}
                                             colors={[C.accent]}
                                             progressBackgroundColor={C.card}
                                             onRefresh={() => q.refetch()} />}>
      <StaleLine query={q} />
      {!d && !q.isError && <Text style={s.mut}>Loading…</Text>}
      {q.isError && !d && <FailedLine q={q} what={what} />}
      {d && !d.is_today && (
        <Text style={s.mut}>Viewing a past day — {mmdd(d.date)}.</Text>)}
      {d && children(d)}
    </ScrollView>
  );
}

/** The cash ask Today would make, if any: a balance to set, a checking
 *  account to link, or the server's own ask (cash_notice.ask). Null when
 *  cash has nothing to ask — its sentence is then a statement. */
/** A needs-you row's left edge carries how serious it is (the web's
 *  .needsrow classes). */
export const sevColor = (sev: string) => sev === "bad" ? C.bad
  : sev === "good" ? C.good : sev === "info" ? C.accent : C.warn;

export function cashAskOf(d: TodayFull):
    { kind: "balance" | "checking" | "ask"; text?: string;
      state?: string | null } | null {
  if (d.runway?.balance_unreliable) return { kind: "balance" };
  if (noCheckingLinked(d.runway)) return { kind: "checking" };
  const note = d.cash_notice ?? null;
  // the notice's state rides along: it decides how urgent the ask is
  return note?.state && note.ask
    ? { kind: "ask", text: note.ask, state: note.state } : null;
}

/** The setup checklist, whole: every step, the primary-checking picker
 *  under its step, and the bills still waiting for review. */
export function SetupChecklist({ ob }: { ob: Onboarding }) {
  const router = useRouter();
  const steps = checklistSteps(ob);
  return (
    <View style={s.card}>
      <Text style={s.h2}>Welcome — let&apos;s finish setting up</Text>
      {(() => {
        const done = steps.filter((x) => x.done).length;
        return (
          <>
            <Text style={s.mut}>
              {done}/{steps.length} done. Every step is reversible.
            </Text>
            {steps.map((x) => (
              <View key={x.key}>
                <Text style={{ color: x.done ? C.mut : C.accent,
                               fontSize: 13, paddingVertical: 2,
                               textDecorationLine: x.done
                                 ? "line-through" : "none" }}
                      accessibilityRole={x.done ? "text" : "link"}
                      accessibilityLabel={x.done ? `${x.label}, done`
                        : x.label}
                      onPress={x.done ? undefined
                        : () => router.push(x.href as never)}>
                  {x.done ? "☑" : "☐"} {x.label}
                </Text>
                {/* the choice is made here, on the tap — the
                    Accounts edit sheet is the long way round */}
                {!x.done && x.key === "checking" && (
                  <PrimaryCheckingPick compact
                    candidates={ob.checking_candidates ?? []}
                    pinned={ob.primary_checking_id ?? null} />
                )}
              </View>
            ))}
          </>
        );
      })()}
      {ob.pending_proposals > 0 && (
        <Text style={{ color: C.warn, fontSize: 12 }}>
          {ob.pending_proposals} detected bill
          {ob.pending_proposals === 1 ? "" : "s"} await
          review on Bills &amp; Income.
        </Text>
      )}
    </View>
  );
}

/** Savings goals: ledger-verified progress and pace, a row a goal. */
export function GoalsCard({ d }: { d: TodayFull }) {
  return (
    <View style={s.card}>
      <Text style={s.h2}>Savings goals</Text>
      {d.savings_goals.filter((g) =>
          !(g.plan_only && !g.monthly_plan && !g.target)).map((g) => {
        // the web's pace phrase, verbatim priority order — and the
        // web's gate: plan_only alone (a null saved with a real
        // destination is "no contributions", not "plan only")
        const pace = g.needs_account
          ? "match words need an account — pick one on the "
            + "Budget page"
          : g.plan_only
          ? "plan only — set a destination account on the "
            + "Budget page to track progress"
          : g.saved === null
            ? "no contributions in 3 months"
          : !g.target
            ? ((g.saved_90d ?? 0) > 0
                ? `${money(g.saved_90d!, false)} in the last 3 months`
                // a server from before the window net was sent
                : g.saved_90d === undefined && (g.rate_90d ?? 0) > 0
                ? `saving ${money(g.rate_90d!, false)}/mo`
                // withdrawals outweighing deposits is not the
                // same news as nothing arriving
                : g.contributed_90d
                  ? "no net saving in the last 3 months"
                  : "no contributions in 3 months")
          : g.pct != null && g.pct >= 100 ? "funded ✓"
          : g.on_pace === false
            ? `behind schedule for ${mmdd(g.target_date!)}`
          : g.on_pace ? `on track for ${mmdd(g.target_date!)}`
          : g.eta ? `~${mmdd(g.eta)} at the current rate`
          : g.contributed_90d
            ? "no net saving in the last 3 months"
          : "no contributions in 3 months";
        const paceColor = g.on_pace === false ? C.bad
          : g.plan_only || g.saved === null ? C.mut
          : g.pct != null && g.pct >= 100 ? C.good : C.mut;
        return (
        <View key={g.name} style={{ gap: 2, marginTop: 4 }}>
          <View style={s.row}>
            <Text style={{ color: C.text, fontSize: 14,
                           fontWeight: "600" }}>{g.name}</Text>
            <Text style={{ color: C.mut, fontSize: 13 }}>
              {/* the web's figure: a goal with a destination
                  but nothing posted yet reads $0, not its plan */}
              {g.plan_only
                ? `plan ${money(g.monthly_plan, false)}/mo`
                : g.target
                  ? `${money(g.saved ?? 0, false)} of ${
                      money(g.target, false)}${
                      g.pct != null ? ` (${g.pct}%)` : ""}`
                  : `${money(g.saved ?? 0, false)} saved`}
            </Text>
          </View>
          <Text style={{ color: paceColor, fontSize: 12 }}>
            {pace}
          </Text>
          {/* bar only with a target — pct is meaningless without
              one (web rule); pct arrives 0-100, Meter wants 0-1 */}
          {!g.plan_only && !!g.target && g.pct !== null && (
            <Meter frac={Math.min(1, g.pct / 100)} />
          )}
        </View>
        );
      })}
    </View>
  );
}

/** The month's plan as one line — monthly facts, so it leads the Monthly
 *  budget screen instead of sitting under the day's number. */
function PlanLine({ d }: { d: TodayFull }) {
  const router = useRouter();
  const one = d.one_number ?? null;
  // a one-number month's plan is the sum itself, in the server's words
  // (one_number.line)
  if (one?.line) return (
    <Text style={s.mut}>
      {"Plan: "}<Text style={{ color: C.text }}>{one.line}</Text>
      {"   "}
      <Text style={{ color: C.accent }}
            onPress={() => router.push("/budget" as never)}>
        budget →
      </Text>
    </Text>);
  if (one || !d.plan_line || !d.buckets) return null;
  const pl = d.plan_line;
  return (
    <Text style={s.mut}>
      {/* the terms in the whole dollars the server rounded to
          the printed excess (plan_line), so the line adds up as
          printed; an older server that sends none shows no line
          rather than this screen picking other figures */}
      {/* each arrow is held to the figure after it by a no-break
          space, so a wrapped line never ends on an arrow */}
      Plan: <B>{money(pl.income, false)}</B> in {"→\u00a0"}
      {/* the plan's own figures, the basis the excess is
          computed from (same figures and words as web) */}
      <B>{money(pl.bills, false)}</B>{" "}
      {/* "bills & envelopes" with a pool; older-server path:
          stands in for `plan_bills_label` — "bills" */}
      {d.plan_bills_label ?? "bills"}
      {/* this month against the average — the server's words */}
      {d.bills_weight ? ` (${d.bills_weight})` : ""} {"→\u00a0"}
      <B>{money(pl.to_spend, false)}</B> to spend {"→\u00a0"}
      {pl.saved !== null ? (
        <>
          <B>{money(pl.saved, false)}</B> saved {"→\u00a0"}
        </>
      ) : null}
      {/* the excess in the Budget screen's words and tone
          (todayview.plan_excess_words) */}
      <Text style={{ color: d.plan_excess_words !== undefined
                       && d.plan_excess_words !== null
                       ? (d.plan_excess_words.tone === "neg" ? C.bad
                          : d.plan_excess_words.tone === "mut" ? C.mut
                          : C.good)
                       // older-server path: stands in for `plan_excess_words`
                       : pl.excess >= 0 ? C.good : C.bad,
                     fontWeight: "700" }}>
        {planSpare(d.plan_excess_words, money(pl.excess, false)).figure}
      </Text> {planSpare(d.plan_excess_words, money(pl.excess, false)).text}
      {/* sweep goals sit beside the chain, not inside it — the
          sentence is server-composed so no surface can drift */}
      {d.sweep_line ? <> · {d.sweep_line}</> : null}
      {"   "}
      <Text style={{ color: C.accent, fontWeight: "400" }}
            onPress={() => router.push("/budget" as never)}>
        balance the budget →
      </Text>
    </Text>
  );
}

/** Monthly budget: the plan line, then the money map with its footnotes
 *  (non-monthly bills, bills not yet posted, charges the bank withdrew). */
export function BudgetCard({ d }: { d: TodayFull }) {
  // the footnote's two kinds of missed bill: never posted, and posted then
  // withdrawn by the bank feed (the fourth slot; an older server omits it)
  const lateBills = (d.overdue_unpaid ?? []).filter((o) => !o[3]);
  const goneBills = (d.overdue_unpaid ?? []).filter((o) => !!o[3]);
  const starting = startingBudgetLine(d, { viewer: true, demo: false });
  return (
    <View style={s.card}>
      <Text style={s.h2}>Monthly budget</Text>
      {/* a budget the app guessed says so here too, in the server's
          words (Today carries the two links) */}
      {starting && (
        <Text style={{ color: C.mut, fontSize: 13, marginBottom: 6 }}>
          {starting.text}</Text>)}
      <PlanLine d={d} />
      <MoneyMap
        // the server's rows (todayview._plan_rows), the web's and
        // the email's
        rows={sentPlanRows(d.plan_rows ?? [])}
        total={sentPlanTotal(d.plan_total)}
        footnote={((d.overdue_unpaid ?? []).length > 0
                   || (d.irregular_bills ?? []).length > 0) ? (
          <Text style={{ color: C.mut, fontSize: 12, marginTop: 4,
                         lineHeight: 17 }}>
            {(d.irregular_bills ?? []).length > 0 && (
              <>
                Non-monthly bills this month:{" "}
                {d.irregular_bills!.slice(0, 4).map((x, k) => (
                  <Text key={k}>
                    {x.payee} <B>{money(x.amount, false)}</B> ({x.label})
                    {k < Math.min(d.irregular_bills!.length, 4) - 1
                      ? " · " : ""}
                  </Text>
                ))}
              </>
            )}
            {(d.irregular_bills ?? []).length > 0
              && lateBills.length > 0 && "\n"}
            {lateBills.length > 0 && (
              <>
                Scheduled but not yet posted:{" "}
                {lateBills.slice(0, 4).map(([p, a, due], k) => (
                  <Text key={k}>
                    {p} {money(a, false)} (due {mmdd(due)})
                    {k < Math.min(lateBills.length, 4) - 1
                      ? ", " : ""}
                  </Text>
                ))}
              </>
            )}
            {/* a charge the bank feed withdrew is not a bill that
                never posted — its own line, as on the web */}
            {((d.irregular_bills ?? []).length > 0
              || lateBills.length > 0)
              && goneBills.length > 0 && "\n"}
            {goneBills.length > 0 && (
              <Text style={{ color: C.warn }}>
                withdrawn by the bank feed:{" "}
                {goneBills.slice(0, 4).map(([p, a, , on], k) => (
                  <Text key={k}>
                    {p} {money(a, false)} ({mmdd(on)})
                    {k < Math.min(goneBills.length, 4) - 1
                      ? ", " : ""}
                  </Text>
                ))}
              </Text>
            )}
          </Text>
        ) : undefined}
      />
      {/* the money that moves without being spent, and how to count one
          that was (the web's line) */}
      <Text style={{ color: C.mut, fontSize: 12, marginTop: 8,
                     lineHeight: 17 }}>
        {TRANSFERS_NOT_COUNTED}</Text>
    </View>
  );
}

/** Does the Cash timeline card have anything to show for this day? */
export function cashCardShown(d: TodayFull): boolean {
  const fc = noCheckingLinked(d.runway) ? null : d.forecast ?? null;
  return !!fc || d.recent.length > 0 || (d.forecast_rows ?? []).some(
    (r) => r.bal_now === null && r.bal_stmt === null && r.date <= d.date);
}

/** Cash timeline: cash's one home — the figures, the chart for the card
 *  scenario on view, and recent activity flowing into the scheduled
 *  events across a TODAY divider. The scenario and "all events" are this
 *  card's own controls. */
export function CashCard({ d }: { d: TodayFull }) {
  const { client } = useSession();
  const router = useRouter();
  const { width } = useWindowDimensions();
  const [allEvents, setAllEvents] = useState(false);
  // the forecast's explanatory sentences, folded away until asked for
  const [aboutOpen, setAboutOpen] = useState(false);
  // the card scenario the cash chart and timeline show (the web's
  // selector); "usual" is the server's headline and the default
  const [scenKey, setScenKey] = useState<string>("usual");
  // no checking account: cash ahead is unknown, not $0 — the forecast's
  // walk starts from nothing, so it is not shown and no alarm is drawn
  // from it (the web's rule, and the email's)
  const noChecking = noCheckingLinked(d.runway);
  const fc = noChecking ? null : d.forecast ?? null;
  const p0 = fc?.pace_stmt ?? null;
  // ---- cash timeline: paid ✓ rows arrive in forecast_rows with no
  // balance; future events show through the low point by default ----
  // the three card scenarios as sent (your usual, pay all cards now, pay
  // on the due date), each with its walk, low point in words, chart lines
  // and rows; null from an older server
  const scens = fc && fc.scenarios !== undefined ? (fc.scenarios ?? []) : null;
  const scen = scens?.find((x) => x.key === scenKey) ?? scens?.[0] ?? null;
  const { paidRows, futureRows } = useMemo(() => {
    const all = d.forecast_rows ?? [];
    const paid = new Set(all.filter(
      (r) => r.bal_now === null && r.bal_stmt === null && r.date <= d.date));
    // the selected scenario's rows after today; an older server's
    // forecast_rows otherwise (older-server path: stands in for `scenarios`)
    const future = scen
      ? scen.rows.map((r) => ({ date: r.date, amount: r.amount ?? 0,
                                label: r.label, bal_now: r.balance,
                                bal_stmt: r.balance, kind: r.kind,
                                card: r.card ?? null }))
      : all.filter((r) => !paid.has(r));
    return { paidRows: [...paid], futureRows: future };
  }, [d, scen]);
  const openTxn = useCallback((x: Txn) => {
    setHandedOffTxn(x);
    router.push({ pathname: "/txn", params: { id: x.id } });
  }, [router]);
  // the month-end row always shows: the tile above quotes its balance
  const lowDate = (scen ?? p0)?.min_date ?? null;
  const preLow = lowDate
    ? futureRows.filter((r) => r.kind === "month_end"
                        || r.date <= lowDate) : futureRows;
  const shownFuture = allEvents || preLow.length === 0
    ? futureRows : preLow;
  // the recent window's variable spending: the server's sum, the
  // figure the email prints
  const recentSum = d.recent_variable_spending ?? 0;
  // the web's converged rule: the two card scenarios collapse to one
  // line only when min AND min_date agree (same trough on a different
  // day is still two stories)
  const lows = fc ? [
    { label: "pay all cards now", short: "cards now", s: fc.pace_now },
    { label: "autopay statement", short: "autopay", s: fc.pace_stmt },
  ] : [];
  const converged = lows.length > 0 &&
    lows.every((l) => l.s.min === lows[0].s.min
                      && l.s.min_date === lows[0].s.min_date);
  // the server's own day before, which never reaches into the previous
  // month; computed here only for a server that does not send it
  const yesterday = d.yesterday ?? shiftYmd(d.date, -1);
  return (
    <View style={s.card}>
      <Text style={s.h2}>
        Cash timeline{" "}
        <Text style={[s.mut, { fontWeight: "400" }]}>
          {fc ? `recent activity & next ${fc.days} days`
              : `(${mmdd(yesterday)} – ${mmdd(d.date)} · variable `
                + `spending ${money(recentSum, false)})`}
        </Text>
      </Text>
      {fc && (
        <View style={{ flexDirection: "row", flexWrap: "wrap",
                       gap: 14 }}>
          <Kpi label="checking now" value={fc.checking} />
          <Kpi label="card debt" value={fc.card_debt} plain />
          {/* paychecks still due, then the balance the month
              ends on — the same day the timeline's month-end row
              shows (todayview.month_end_left), with the server's
              note under it. An older server sends no month-end
              figure, and the tile is left out. */}
          {typeof d.income_due_total === "number" && (
            <View>
              <Text style={s.kpiLbl}>paychecks still due</Text>
              <Text style={[s.kpi, { color: C.good }]}>
                +{money(d.income_due_total, false)}</Text>
              {(d.income_due_dates ?? []).length > 0 && (
                <Text style={{ color: C.mut, fontSize: 10 }}>
                  {(d.income_due_dates ?? []).slice(0, 3).map(mmdd).join(", ")}
                </Text>)}
            </View>
          )}
          {typeof d.month_end_left === "number" && (
            <View style={{ maxWidth: 220 }}>
              {/* the server's label (older-server path: stands in for `month_end_label`) */}
              <Kpi label={d.month_end_label !== undefined
                            ? (d.month_end_label ?? "")
                            : "left at month end"}
                   value={d.month_end_left} signed />
              {/* its notes (what it counts, what the cards hold
                  then) are in "About this forecast" below: a phone
                  keeps the figures up top and the sentences a tap
                  away */}
            </View>
          )}
          {/* the card scenarios' lows: the selected view's, under
              the selector below (the web shows all three side by
              side; a phone shows the one being looked at) */}
          {scens ? null : converged ? (
            <View>
              <Text style={s.kpiLbl}>low point</Text>
              <Text style={[s.kpi,
                            p0!.min < 0 && { color: C.bad }]}>
                {money(p0!.min, false)}{" "}
                <Text style={s.mut}>{mmdd(p0!.min_date)}</Text>
              </Text>
              {(() => {
                const negs = lows.filter((l) => l.s.negative_date);
                if (!negs.length) return null;
                return (
                  <Text style={{ color: C.mut, fontSize: 11 }}>
                    {negs.every((l) => l.s.negative_date
                        === negs[0].s.negative_date)
                      ? `negative from ${
                          mmdd(negs[0].s.negative_date!)}`
                      : "negative from: " + negs.map((l) =>
                          `${l.short} ${
                            mmdd(l.s.negative_date!)}`).join(" · ")}
                  </Text>
                );
              })()}
            </View>
          ) : lows.map((l) => (
            <View key={l.label}>
              <Text style={s.kpiLbl}>low — {l.label}</Text>
              <Text style={[s.kpi,
                            l.s.min < 0 && { color: C.bad }]}>
                {money(l.s.min, false)}{" "}
                <Text style={s.mut}>{mmdd(l.s.min_date)}</Text>
              </Text>
              {l.s.negative_date && (
                <Text style={{ color: C.mut, fontSize: 11 }}>
                  negative from {mmdd(l.s.negative_date)}
                </Text>
              )}
            </View>
          ))}
        </View>
      )}
      {/* one selector for the chart and the timeline below it */}
      {fc && scens && scens.length > 1 && (
        <SegmentedControl label="Card payments" size="sm"
          value={scen?.key ?? null} onChange={setScenKey}
          style={{ marginTop: 6 }}
          options={scens.map((x) => ({ value: x.key, label: x.label }))} />
      )}
      {/* the selected view's low point, in the server's words, with
          what that walk still holds on the cards that day */}
      {fc && scens && scens.filter((x) => x.key === scen?.key).map((x) => (
        <View key={x.key} style={{ marginTop: 6 }}>
          <Text style={s.kpiLbl}>low — {x.label.toLowerCase()}</Text>
          <Text style={[s.mut, { fontSize: 13 },
                        x.min < 0 && { color: C.bad }]}>
            {x.low_words}</Text>
          {x.low_cards_note ? (
            <Text style={{ color: C.mut, fontSize: 10 }}>
              {x.low_cards_note}
            </Text>
          ) : null}
        </View>
      ))}
      {fc && scen && (
        <Sparkline width={width - 24 - 28} height={120}
          subject={`Cash timeline for the next ${fc.days} days, ${scen.label.toLowerCase()}`}
          data={scen.series}
          markX={(() => {
            const i = scen.series.findIndex(([, v]) => v < 0);
            return i === -1 ? null : i;
          })()}
          markLabel={scen.runs_out_label}
          // each card's due dates in every scenario, the web's
          // (older-server path: stands in for `due_marks`)
          events={scen.due_marks !== undefined
            ? dueMarks(scen.series, scen.due_marks ?? [])
            : autopayMarks(scen.series, scen.marks)}
          // the range the forecast's own past misses suggest,
          // landed, shaded, when the server sends it
          band={scen.band ?? undefined}
          // older-server path: stands in for `band` — the same
          // walk in a heavier month, dashed beside it
          second={scen.band ? undefined : scen.heavy ?? undefined}
          // the second line's name up to its dash ("heavier
          // month"); the whole label is under "About this forecast"
          legend={[scen.label, (scen.band
                             // older-server path: stands in for `band_label`
                             ? scen.band_label ?? ""
                             : scen.heavy_label ?? "").split(" — ")[0]]} />
      )}
      {/* older-server path: stands in for `scenarios` */}
      {fc && !scens && (
        <Sparkline width={width - 24 - 28} height={120}
          subject={`Cash timeline for the next ${fc.days} days, autopay statement balance`}
          data={fc.pace_stmt.series}
          second={fc.pace_now.series}
          markX={(() => {
            const i = fc.pace_stmt.series
              .findIndex(([, v]) => v < 0);
            return i === -1 ? null : i;
          })()}
          // the server's mark, in the page's MM/DD/YY (an older
          // server sends none, and the chart draws no label)
          markLabel={fc.runs_out_label ?? ""}
          events={autopayMarks(fc.pace_stmt.series, fc.card_autopay)}
          legend={["autopay statement balance",
                   "pay all cards now"]} />
      )}
      {/* how close the forecast has landed
          (todayview.score_sentences), printed as sent; an older
          server sends no `score` and the phone prints none
          (older-server path: stands in for `score` — nothing) */}
      {fc?.score?.text && client ? (
        <ForecastRecord client={client} text={fc.score.text}
                        width={width - 24 - 28} />
      ) : null}
      {/* a paycheck the forecast leaves out because it stopped
          arriving: said outright, not folded away — the walk is
          missing income the person may expect (the web's line) */}
      {fc?.stopped_paychecks_note ? (
        <Text style={{ color: C.warn, fontSize: 11, marginTop: 4 }}>
          {fc.stopped_paychecks_note}
        </Text>
      ) : null}
      {/* every sentence about how the forecast is made, one tap
          away: a phone's screen is for the figures and the chart.
          All of it is the server's words, the web's lines. */}
      {fc && (
        <Pressable {...disclosure(aboutOpen, "About this forecast")}
                   onPress={() => setAboutOpen(!aboutOpen)}
                   style={{ marginTop: 6 }}>
          <Text style={{ color: C.mut, fontSize: 11 }}>
            {aboutOpen ? "▾ " : "▸ "}About this forecast</Text>
        </Pressable>
      )}
      {fc && aboutOpen && (
        <View>
          {d.month_end_note ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {/* the month-end tile's label, then its two notes */}
              {d.month_end_label ?? "left at month end"}: {d.month_end_note}
              {d.month_end_cards_note ? ` ${d.month_end_cards_note}` : ""}
            </Text>
          ) : null}
          {scen && !scen.band && scen.heavy_label ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {scen.heavy_label}
            </Text>
          ) : null}
          {/* the one-offs the daily pace leaves out — the server's
              sentence, the web's and the email's */}
          {fc?.pace_note ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {fc.pace_note}
            </Text>
          ) : null}
          {/* the band's sentence while it is drawn — the server's */}
          {scen?.band_text ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {scen.band_text}
            </Text>
          ) : null}
          {fc?.score?.bias_text ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {fc.score.bias_text}
            </Text>
          ) : null}
          {/* how close the quoted low has landed — absent from an
              older server */}
          {fc?.score?.low_text ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {fc.score.low_text}
            </Text>
          ) : null}
          {fc?.score?.note ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {fc.score.note}
            </Text>
          ) : null}
          {/* card spending the selected walk still owes at its end */}
          {scen?.cards_note ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {scen.cards_note}
            </Text>
          ) : null}
          {/* when card spending reaches checking — the server's words */}
          {fc?.card_timing_note ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {fc.card_timing_note}
            </Text>
          ) : null}
          {/* money the walk moves that no bill names — the
              server's words (the web's line); an older server
              sends none */}
          {fc?.counted_note ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {fc.counted_note}
            </Text>
          ) : null}
          {/* own-account transfers the forecast leaves out — the
              server's words (the web's line) */}
          {fc?.transfers_note ? (
            <Text style={{ color: C.mut, fontSize: 11, marginTop: 4 }}>
              {fc.transfers_note}
            </Text>
          ) : null}
        </View>
      )}
      {/* column headers, like the web's cash-tl table at phone
          width: the rows' after_cards (the web's hide-m column,
          headed fc.after_cards_label) is not printed here */}
      {(fc || paidRows.length > 0 || shownFuture.length > 0) && (
        <View style={[s.tlRow, { marginTop: 8 }]}>
          <Text style={[s.tlDate, { color: C.mut, fontSize: 10 }]}>
            Date</Text>
          <Text style={[s.tlLabel, { color: C.mut, fontSize: 10 }]}>
            Event</Text>
          <Text style={[s.tlAmt, { color: C.mut, fontSize: 10 }]}>
            Amount</Text>
          {fc && (
            <Text style={[s.tlBal, { color: C.mut, fontSize: 10 }]}>
              Balance</Text>
          )}
        </View>
      )}
      {paidRows.map((r, i) => (
        <View key={`p${i}`} style={s.tlRow}>
          <Text style={s.tlDate} numberOfLines={1}>{mmdd(r.date)}</Text>
          <Text style={[s.tlLabel, { color: C.mut }]}
                numberOfLines={1}>{r.label}</Text>
          <Text style={s.tlAmt}>{money(r.amount, false)}</Text>
        </View>
      ))}
      {d.recent.map((t) => (
        <TxnRow key={t.id} t={t} onPress={openTxn} />))}
      {fc && (
        <View style={s.todayRow}>
          <Text style={{ color: C.accent, fontSize: 12,
                         fontWeight: "700" }}>
            TODAY
            <Text style={[s.mut, { fontWeight: "400" }]}>
              {"  checking "}{money(fc.checking, false)} · recent
              everyday spending {money(recentSum, false)}
            </Text>
          </Text>
        </View>
      )}
      {shownFuture.map((r, i) => (
        <View key={`f${i}`} style={s.tlRow}>
          <Text style={s.tlDate} numberOfLines={1}>
            {nearDay(r.date, d.date) ?? mmdd(r.date)}</Text>
          {/* a bill on a card moves no checking balance: greyed */}
          <Text style={[s.tlLabel,
                        (r.bal_now === null || !!r.card) && { color: C.mut }]}
                numberOfLines={1}>{r.label}</Text>
          {/* a bill on a card greys its amount too, as the web's
              does: it moves no checking balance that day */}
          <Text style={[s.tlAmt, r.bal_now !== null && !r.card
                          && r.amount > 0 && { color: C.good },
                        (r.bal_now === null || !!r.card)
                          && { color: C.mut }]}>
            {/* the month-end row is a balance with no amount */}
            {r.kind === "month_end" ? "" : money(r.amount, false)}
          </Text>
          {/* without checking the walk's balances start from
              nothing — the events stand, their balances do not */}
          <Text style={[s.tlBal, !noChecking && r.bal_stmt !== null
                          && r.bal_stmt < 0 && { color: C.bad }]}>
            {!noChecking && r.bal_stmt !== null
              ? money(r.bal_stmt, false) : "·"}
          </Text>
        </View>
      ))}
      {futureRows.length > shownFuture.length && !allEvents && (
        <Pressable accessibilityRole="button" onPress={() => setAllEvents(true)}>
          <Text style={{ color: C.accent, fontSize: 13,
                         marginTop: 4 }}>
            all {futureRows.length} events →
          </Text>
        </Pressable>
      )}
    </View>
  );
}

// bold-ink inline number, the web planflow's <b> — Text nesting keeps it
function B({ children }: { children: React.ReactNode }) {
  return (
    <Text style={{ color: C.text, fontWeight: "700" }}>{children}</Text>
  );
}

function Kpi({ label, value, plain, signed }:
    { label: string; value: number; plain?: boolean; signed?: boolean }) {
  const color = plain ? C.text
    : signed ? (value >= 0 ? C.good : C.bad)
    : value < 0 ? C.bad : C.text;
  return (
    <View>
      <Text style={s.kpiLbl}>{label}</Text>
      <Text style={[s.kpi, { color }]}>{money(value, false)}</Text>
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  content: { padding: 12, gap: 10 },
  card: { backgroundColor: C.card, borderColor: C.border, borderWidth: 1,
          borderRadius: 12, padding: 14, gap: 6 },
  row: { flexDirection: "row", justifyContent: "space-between",
         alignItems: "center" },
  h2: { color: C.text, fontSize: 16, fontWeight: "600" },
  mut: { color: C.mut, fontSize: 13 },
  kpiLbl: { color: C.mut, fontSize: 11 },
  kpi: { color: C.text, fontSize: 17, fontWeight: "700",
         fontVariant: ["tabular-nums"] },
  tlRow: { flexDirection: "row", alignItems: "center", gap: 8,
           borderTopColor: C.border,
           borderTopWidth: StyleSheet.hairlineWidth,
           paddingVertical: 5 },
  // wide enough for a dated-with-year 09/08/26 on one line — the column
  // was sized for 09/08 and wrapped the year onto a second line
  tlDate: { color: C.mut, fontSize: 12, width: 64 },
  tlLabel: { color: C.text, fontSize: 13, flex: 1 },
  tlAmt: { color: C.text, fontSize: 13, fontVariant: ["tabular-nums"] },
  tlBal: { color: C.mut, fontSize: 13, fontVariant: ["tabular-nums"],
           width: 64, textAlign: "right" },
  todayRow: { borderBottomColor: C.accent, borderBottomWidth: 1,
              paddingVertical: 5, marginTop: 2 },
});
