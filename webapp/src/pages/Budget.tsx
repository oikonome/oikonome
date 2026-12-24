// the Budget page — the plan and its performance in one place.
// Top: the same planner the setup wizard uses (edit the plan). Below:
// this month's actuals in the plan's own language (shared PlanBars, so
// Today/Month/Week can never drift from it).
// every budget control lives here, not split with Settings —
// fine-tuning, income scenarios and the bill tweaks that feed the plan —
// so there is one place to answer "what is my budget".
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import BudgetFineTune from "../components/BudgetFineTune";
import BudgetHistoryCard from "../components/BudgetHistoryCard";
import BudgetPlanner from "../components/BudgetPlanner";
import IncomeScenarioCard from "../components/IncomeScenarioCard";
import PlanBars, { sentPlanRows } from "../components/PlanBars";
import BillTweaksCard from "../components/BillTweaksCard";
import SavingsGoalsCard from "../components/SavingsGoalsCard";
import SegmentedControl from "../components/SegmentedControl";
import ViewerLock from "../components/ViewerLock";
import { FailedLine, StaleLine } from "../components/Loaded";
import { api, errText, mmdd, money, type BudgetPerson,
         type TodayFull } from "../api/client";
import { BUDGET_STYLE_LINES, parseMoneyDraft, planSpare, tightMonthLine }
  from "../moneymath";
import { startingBudgetLine } from "../todaylayout";
import { saveSettings } from "../api/cache";
import PersonPicker, { PersonDot, partKey } from "../components/PersonPicker";
import { canEdit } from "../role";
import { liveDayKey } from "../byPerson";

const toast = (m: string) =>
  window.dispatchEvent(new CustomEvent("oiko-toast", { detail: m }));

// a minimized pane: one summary line closed, the real card open. The
// children stay MOUNTED either way (display, not unmount) so a draft in
// progress survives a stray toggle.
function Collapsible({ title, sub, children }: {
  title: string; sub: string; children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <div className="card" style={{ display: open ? "none" : undefined }}>
        <h2 style={{ margin: 0, fontSize: "1rem" }}>
          <button className="linklike"
                  style={{ background: "none", border: "none", padding: 0,
                           cursor: "pointer", font: "inherit",
                           color: "inherit" }}
                  aria-expanded={false}
                  onClick={() => setOpen(true)}>
            ▸ {title}
          </button>
          <span className="sub" style={{ fontWeight: 400 }}> — {sub}</span>
        </h2>
      </div>
      <div style={{ display: open ? undefined : "none" }}>
        <p className="sub" style={{ margin: ".5rem .2rem 0" }}>
          <button className="linklike"
                  style={{ background: "none", border: "none", padding: 0,
                           cursor: "pointer", font: "inherit",
                           color: "inherit" }}
                  aria-expanded
                  onClick={() => setOpen(false)}>
            ▾ {title} — minimize
          </button>
        </p>
        {children}
      </div>
    </>
  );
}

export default function Budget() {
  const qc = useQueryClient();
  // the page's one read of the live day: while the people list (as
  // cached, never waited for) says by person is shown it asks with
  // by=person under its own key, which the planner and goals cards on
  // this page share — so the page asks once, and Today never cuts
  const peopleQ = useQuery({ queryKey: ["people"], queryFn: api.people });
  const byPerson = peopleQ.data?.shown === true;
  const q = useQuery({ queryKey: liveDayKey(byPerson),
                       queryFn: () => api.todayFull(undefined, byPerson),
                       placeholderData: (prev) => prev });
  const s = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const ob = useQuery({ queryKey: ["onboarding"], queryFn: api.onboarding });
  const d = q.data;
  // the plan's controls are editor chrome (writes are 403'd
  // server-side too); a viewer still reads the plan and this month.
  const mayEdit = canEdit(me);

  // The planner, the fine-tune card and the goals card all write config
  // lists, and each seeds its form once on mount. So after one saves, the
  // others' state is stale. Remount the siblings once the settings refetch
  // has actually landed — keyed off a real save, never off a background
  // refetch. A sibling holding UNSAVED edits is skipped (the
  // remount would silently discard the draft); every card merges against
  // the server's live state at save time, so skipping stays safe.
  const [plannerKey, setPlannerKey] = useState(0);
  const [tuneKey, setTuneKey] = useState(0);
  const [goalsKey, setGoalsKey] = useState(0);
  const dirty = useRef({ planner: false, tune: false, goals: false });
  const mark = (k: keyof typeof dirty.current) =>
    (v: boolean) => { dirty.current[k] = v; };
  const remount = (...targets: (keyof typeof dirty.current)[]) => {
    if (targets.includes("planner") && !dirty.current.planner)
      setPlannerKey((k) => k + 1);
    if (targets.includes("tune") && !dirty.current.tune)
      setTuneKey((k) => k + 1);
    if (targets.includes("goals") && !dirty.current.goals)
      setGoalsKey((k) => k + 1);
  };
  // The settings refetch is awaited on purpose — it is what the sibling
  // remount keys off. The wizard's progress and the budgets prefill only
  // move when the PLAN is written; an income scenario or a goal changes
  // the verdict and the forecast calendar, nothing the wizard reads.
  const refresh = async (plan = true) => {
    await qc.invalidateQueries({ queryKey: ["settings"] });
    qc.invalidateQueries({ queryKey: ["today"] });
    qc.invalidateQueries({ queryKey: ["calendar"] });
    // the lenses carry the plan savings goal (their Savings row)
    qc.invalidateQueries({ queryKey: ["lens-month"] });
    qc.invalidateQueries({ queryKey: ["lens-year"] });
    if (plan) {
      qc.invalidateQueries({ queryKey: ["onboarding"] });
      qc.invalidateQueries({ queryKey: ["budgets-suggest"] });
    }
  };

  // BUDGET STYLE — one number, or budgets by category. The view on
  // screen is the server's answer (the live day's budget_mode), never a
  // local guess: a refused switch leaves the page where it was, with the
  // server's sentence under the control.
  const one = d?.one_number ?? null;
  const oneMode = d?.budget_mode === "one_number";
  const starting = startingBudgetLine(d, { viewer: true, demo: false });
  // the budget whose "which purchases count" editor the planner's ✎ asked
  // for
  const [openCounts, setOpenCounts] = useState<
    { name: string; n: number } | null>(null);
  const [styleBusy, setStyleBusy] = useState(false);
  const [styleErr, setStyleErr] = useState("");
  const setStyle = async (mode: string) => {
    if (styleBusy || !d || mode === (oneMode ? "one_number" : "categories"))
      return;
    setStyleBusy(true); setStyleErr("");
    try {
      await saveSettings(qc, { budget_mode: mode });
      await refresh();
      // every card below seeded its form under the other style
      remount("planner", "tune", "goals");
      toast(mode === "one_number" ? "Budgeting by one number."
                                  : "Budgeting by category.");
    } catch (e) {
      setStyleErr(errText(e));
    } finally { setStyleBusy(false); }
  };
  // the one typed income of a household whose income is not read from
  // its paychecks: the one-number view's only figure to type
  const [incomeDraft, setIncomeDraft] = useState<string | null>(null);
  const saveIncome = async () => {
    const v = parseMoneyDraft(incomeDraft ?? "");
    if (v === null || v < 0) { setStyleErr("Enter a monthly income."); return; }
    setStyleErr("");
    try {
      await saveSettings(qc, { budgeted_income_monthly: v });
      setIncomeDraft(null);
      await refresh();
      toast("Income saved.");
    } catch (e) { setStyleErr(errText(e)); }
  };

  return (
    <>
      <h1>Budget</h1>
      {/* a budget the app guessed says so, in the server's words; saving
          the plan below makes it the household's */}
      {starting && <p className="sub" style={{ marginTop: 0 }}>
        {starting.text}</p>}
      {/* ONE NUMBER: the month in the server's words — the same headline
          and sum Today and the email print (budget.one_number_month) */}
      {d && oneMode && one && (
        <div className="card">
          <div style={{ fontSize: "1.25rem", fontWeight: 600 }}
               className={one.state === "over" ? "neg" : ""}>
            {one.headline}</div>
          {one.day_line && <div className="sub">{one.day_line}</div>}
          {one.note && <div className="sub">{one.note}</div>}
          {one.line && (
            <div style={{ marginTop: ".5rem" }}>{one.line}</div>)}
          {/* a typed income is this view's one figure to type; paychecks
              and scenarios are edited where they live */}
          {mayEdit && (one.state === "no_income"
                       || one.income_source === "typed") ? (
            <div className="sub" style={{ marginTop: ".6rem", display: "flex",
                                          gap: ".5rem", flexWrap: "wrap",
                                          alignItems: "center" }}>
              <label htmlFor="one-income">Monthly income</label>
              <input id="one-income" inputMode="decimal" style={{ width: "8rem" }}
                value={incomeDraft ?? (one.legs?.income != null
                  ? String(one.legs.income) : "")}
                onChange={(e) => setIncomeDraft(e.target.value)} />
              <button disabled={incomeDraft === null}
                      onClick={() => void saveIncome()}>Save</button>
              <span>or <Link to="/bills">add your paycheck under Bills
                &amp; Income ›</Link></span>
            </div>
          ) : (
            <div className="sub" style={{ marginTop: ".6rem" }}>
              Income comes from your {one.income_source === "scenario"
                ? "income scenario (below)" : "paychecks"} ·{" "}
              <Link to="/bills">manage bills &amp; income ›</Link></div>
          )}
        </div>
      )}
      {/* the plan and this month are one read: a failed one says so in
          their place, a kept copy carries the stale line */}
      <StaleLine query={q} />
      {d === undefined && q.isError && (
        <FailedLine q={q} what="this month's plan" />)}
      {/* HERO: the plan as ONE flow line — the same sentence Today
          and the daily email speak, so the plan reads identically wherever it
          appears. It leads, and the planner FORM sits beneath it, because
          editing is the rare act and checking "am I on plan" is the daily
          one. */}
      {d && !oneMode && (
        <div className="card">
          <div style={{ display: "flex", gap: ".55rem", flexWrap: "wrap",
                        alignItems: "baseline" }}>
            {/* the plan's legs in the whole dollars every surface prints
                (budget.plan_legs): with an income they add up to the
                printed excess, as on Today; a plan with no income prints
                bills → to spend → saved, and no excess */}
            {d.plan_legs.income !== null && (<>
              <span><b style={{ fontSize: "1.25rem" }}>{money(d.plan_legs.income)}</b>
                <span className="sub"> in</span></span>
              <span className="mut" aria-hidden="true">→</span>
            </>)}
            <span><b style={{ fontSize: "1.25rem" }}>
              {money(d.plan_legs.bills)}</b>
              {/* "bills & envelopes" when the plan has a pool; an older
                  server sends no words (older-server path: "bills") */}
              <span className="sub"> {d.plan_bills_label ?? "bills"}</span></span>
            <span className="mut" aria-hidden="true">→</span>
            <span><b style={{ fontSize: "1.25rem" }}>{money(d.plan_legs.to_spend)}</b>
              <span className="sub"> to spend</span></span>
            {d.plan_legs.saved !== null && (<>
              <span className="mut" aria-hidden="true">→</span>
              <span><b style={{ fontSize: "1.25rem" }}>{money(d.plan_legs.saved)}</b>
                <span className="sub"> saved</span></span>
            </>)}
            {/* the excess's words and tone are the server's: a plan
                figure, and none of it this month once spending is past
                the month's budget (todayview.plan_excess_words) */}
            {d.plan_legs.excess !== null && d.plan_excess_words && (<>
              <span className="mut" aria-hidden="true">→</span>
              <span><b style={{ fontSize: "1.25rem" }}
                       className={d.plan_excess_words.tone}>
                {planSpare(d.plan_excess_words,
                           money(d.plan_legs.excess)).figure}</b>
                <span className="sub"> {planSpare(d.plan_excess_words,
                           money(d.plan_legs.excess)).text}</span></span>
            </>)}
          </div>
          {/* "variable spending $0 of $0" is arithmetic, not news, and it
              reads as progress against a plan nobody has made — the same
              sentence the Today hero stopped showing when budgets are
              unset. Undefined onboarding data (still loading) keeps the
              line, so it never flashes away. */}
          <div className="sub" style={{ marginTop: ".2rem", display: "flex",
                                        gap: ".9rem", flexWrap: "wrap" }}>
            {!(ob.data && !ob.data.budgets_set) && (
              <span>day {d.day_of_month} of {d.days_in_month} · everyday spending{" "}
                <b style={{ color: "var(--ink)" }}>{money(d.variable_actual)}</b>{" "}
                of {money(d.variable_budget_paced ?? d.variable_budget)}
                {/* the progress reads the month's spendable share; when
                    that is not the plan's figure the line says why */}
                {d.variable_scale
                  ? <> (scaled to {money(d.variable_budget_paced)} this month)</>
                  : d.paced_from
                    ? <> (paced from {mmdd(d.paced_from)})</> : null}</span>)}
            {/* this month's income is what landed plus what is still due,
                so a three-paycheck month and a changed check both show —
                the two halves say which is which */}
            {d.income_expected != null && (
              <span title="this month's income: deposits that landed, plus the paychecks still due before month end at their current amount">
                income <b style={{ color: "var(--ink)" }}>{money(d.income_received ?? 0)}</b> landed
                {d.income_expected > 0 && <> · <b style={{ color: "var(--ink)" }}>{money(d.income_expected)}</b> still due</>}
              </span>)}
            <Link to="/bills" style={{ marginLeft: "auto" }}>manage bills ›</Link>
          </div>
          {d.variable_scale && (
            <div className="sub" style={{ marginTop: ".4rem", color: "var(--amber)" }}>
              {tightMonthLine(d.variable_scale,
              `Variable budgets auto-scaled from ${money(d.variable_scale.static_total)} to fit this month's bills.`)}</div>
          )}
        </div>
      )}

      {/* THIS MONTH — the answer, before the editor. Rows are the plan's own
          categories, so tracking answers at the granularity the plan is
          written in rather than only the coarse variable/bills/savings trio. */}
      {d && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>This month
            <span className="sub" style={{ fontWeight: 400 }}>
              {" "}— {oneMode ? "everything that is not a bill or savings"
                              : "the plan below, tracked"}</span></h2>
          {/* the server's rows and the bar over them (each figure the
              sum of its rows), the same rows Today's map draws */}
          <PlanBars total={d.plan_total}
            rows={sentPlanRows(d.plan_rows ?? [])} />
          {/* the excess-cash caption that stood here is gone: the hero's
              last term already says it, once */}
        </div>
      )}

      {byPerson && d?.by_person && d.by_person.length > 0 && (
        <SpentByPerson d={d} parts={d.by_person} />)}

      {/* the category planner and its bucket rules have nothing to say
          in a one-number month: the category budgets are kept, unread,
          for the day the style is switched back */}
      {!oneMode && (
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Your plan</h2>
        {/* a viewer still READS the plan (the form carries the numbers)
            but can't submit it — disabled-in-place, like DemoLock */}
        <ViewerLock on={me.data && !mayEdit}>
          <BudgetPlanner key={plannerKey} standalone byPerson={byPerson}
            onDirtyChange={mark("planner")}
            onEditCounts={mayEdit ? (name) =>
              setOpenCounts((o) => ({ name, n: (o?.n ?? 0) + 1 }))
              : undefined}
            onSaved={async () => {
              toast("Plan saved.");
              await refresh();
              remount("tune", "goals");
            }} />
        </ViewerLock>
      </div>
      )}

      {/* how the household budgets: below the figures it changes, each
          choice with the line that says what it does */}
      {d && (
        <div className="card">
          <div style={{ display: "flex", gap: ".8rem", flexWrap: "wrap",
                        alignItems: "center" }}>
            <b id="budget-style-label">Budget style</b>
            <ViewerLock on={me.data && !mayEdit}>
              <SegmentedControl labelledBy="budget-style-label" size="sm"
                value={oneMode ? "one_number" : "categories"}
                onChange={(v) => void setStyle(v)}
                options={[{ value: "one_number", label: "One number" },
                          { value: "categories", label: "By category" }]} />
            </ViewerLock>
          </div>
          {/* what each choice does, one line each */}
          <div className="sub" style={{ marginTop: ".4rem" }}>
            <b>One number</b> — {BUDGET_STYLE_LINES.one_number}<br />
            <b>By category</b> — {BUDGET_STYLE_LINES.categories}</div>
          {styleErr && (
            <div className="neg" role="alert" style={{ marginTop: ".4rem" }}>
              {styleErr}{" "}
              <Link to="/bills">Bills &amp; Income ›</Link></div>)}
        </div>
      )}
      {/* the fine-tune, scenario, goals and bill cards edit settings: a
          failed read says so in their place */}
      {mayEdit && s.data === undefined && s.isError && (
        <FailedLine q={s} what="the budget settings" />)}
      {mayEdit && s.data && (
        <>
          {!oneMode && (
          <BudgetFineTune key={tuneKey} data={s.data} open={openCounts}
            onDirtyChange={mark("tune")}
            onSaved={async () => {
              toast("Budget rules saved.");
              await refresh();
              remount("planner", "goals");
            }} />)}
          {/* the plan's two levers, stacked and minimized below the
              bucket rules — a side-by-side grid puts two different-height
              cards next to each other and they never align. Collapsed
              hides, never unmounts, so an open draft survives a stray
              toggle. */}
          <Collapsible title="Income scenarios"
                       sub="take-home per paycheck; the active one drives the cash forecast">
            <IncomeScenarioCard data={s.data} onSaved={() => {
              toast("Income scenario saved.");
              void refresh(false);
            }} />
          </Collapsible>
          {/* goals live here rather than in Settings: the plan's money and
              the goals it funds belong on one page. The planner also writes
              savings_goals (its Savings row), so the cards remount each
              other after a landed save unless the target holds a draft. */}
          <Collapsible title="Savings goals"
                       sub="trip fund, emergency fund; progress comes from real transfers">
            <SavingsGoalsCard key={goalsKey} byPerson={byPerson}
              data={s.data}
              onDirtyChange={mark("goals")}
              onSaved={async () => {
                toast("Savings goals saved.");
                await refresh(false);
                remount("planner", "tune");
              }} />
          </Collapsible>
          {/* one line naming what the Bills page has adjusted */}
          <BillTweaksCard data={s.data} />
        </>
      )}
      {/* the frozen record the lenses judge closed months by — viewers
          read it too; only the backfill action is editor chrome */}
      <BudgetHistoryCard mayEdit={mayEdit} onToast={toast} />
    </>
  );
}

/** What the month spent, by person: everyone's part of the variable
 *  spending, or one person's part of each plan row. Spent figures only —
 *  the plans, caps and pools are the household's, printed beside as "of".
 *  Every part is the server's cut (they add up to each figure). */
function SpentByPerson({ d, parts }: { d: TodayFull; parts: BudgetPerson[] }) {
  const [pick, setPick] = useState("");
  const one = parts.find((p) => partKey(p) === pick);
  const rows = d.plan_rows ?? [];
  return (
    <div className="card">
      <div style={{ display: "flex", alignItems: "baseline", gap: ".8rem",
                    flexWrap: "wrap" }}>
        <h2 style={{ margin: 0 }}>Spent by person</h2>
        <PersonPicker parts={parts} value={one ? pick : ""} onChange={setPick} />
      </div>
      {!one ? (
        <table style={{ marginTop: ".4rem" }}>
          <tbody>
            {parts.map((p) => (
              <tr key={partKey(p)}>
                <td><PersonDot colour={p.colour} />{p.name}
                  {p.note && <span className="sub" style={{ fontSize: 11 }}>
                    {" "}— {p.note}</span>}</td>
                <td className="num">{money(p.total)}</td>
                <td className="num mut" style={{ fontSize: 12 }}>
                  of {money(d.variable_actual)} everyday spending</td>
              </tr>))}
          </tbody>
        </table>
      ) : (
        <>
          <p className="sub" style={{ margin: ".4rem 0" }}>
            {one.name}'s everyday spending <b style={{ color: "var(--ink)" }}>
              {money(one.total)}</b> of {money(d.variable_actual)}
            {one.note && <> — {one.note}</>}</p>
          <table>
            <tbody>
              {rows.map((r, i) => ({ r, mine: one.rows[i] }))
                .filter(({ mine }) => mine != null)
                .map(({ r, mine }) => (
                  <tr key={r.label}>
                    <td>{r.label}</td>
                    <td className="num">{money(mine ?? 0)}</td>
                    <td className="num mut" style={{ fontSize: 12 }}>
                      of {money(r.actual)} spent</td>
                  </tr>))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
