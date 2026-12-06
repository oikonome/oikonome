// savings goals — ledger-verified progress toward named funds;
// the monthly plan reduces plan surplus + rides the forecast (never the
// daily verdict). Progress reads the same payload Today renders.
// lives on the Budget page (owner-gated) — the plan's money and
// the goals it funds belong on one page, not in Settings.
import { Link } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, errText, mmdd, money, type SavingsGoal,
         type Settings as SettingsData } from "../api/client";
import { saveSettings, SETTINGS_SAVES } from "../api/cache";
import { isPlanOnlySavingsGoal, savedAmount, savedMergeBase } from "../moneymath";
import { FailedLine } from "./Loaded";
import Note from "./Note";
import { liveDayKey } from "../byPerson";

export default function SavingsGoalsCard({ data, onSaved, onDirtyChange,
                                          byPerson = false }: {
  data: SettingsData; onSaved: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  // the host page reads the live day with by=person (Budget)
  byPerson?: boolean;
}) {
  interface Row { name: string; target: string; target_date: string;
                  monthly_plan: string; account_id: string; tokens: string;
                  start_balance: string; mode: string; touched?: boolean }
  const qc = useQueryClient();
  const accts = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  // the Budget page's own read of the live day when it is the host
  // (byPerson), so the page asks once (byPerson.ts)
  const today = useQuery({ queryKey: liveDayKey(byPerson),
                           queryFn: () => api.todayFull(undefined, byPerson) });
  const goalRow = (g: SavingsGoal): Row => ({
    name: g.name, target: String(g.target),
    target_date: g.target_date ?? "",
    monthly_plan: String(g.monthly_plan || ""),
    account_id: g.account_id ?? "",
    tokens: (g.tokens ?? []).join(", "),
    start_balance: g.start_balance ? String(g.start_balance) : "",
    mode: g.mode === "sweep" ? "sweep" : "monthly" });
  const [rows, setRows] = useState<Row[]>(
    () => (data.savings_goals ?? []).map(goalRow));
  const [err, setErr] = useState<string | null>(null);
  // the rows on screen now, for a save that lands after more typing
  const rowsNow = useRef(rows);
  rowsNow.current = rows;
  // mount-time server copy (save-time merge base) + the dirty signal
  // the Budget page's remount guard reads
  const baseline = useRef<string[]>(
    (data.savings_goals ?? []).map((g) => g.name));
  const touch = () => onDirtyChange?.(true);
  // blank is 0; text that is not an amount stops the save (savedAmount)
  const num = savedAmount;
  // Match words with no account can never be measured: they match both
  // legs of a transfer and nothing says which side is the fund, so the
  // server refuses the shape. Mobile shares this predicate
  // (goalNeedsAccount in mobile/src/lib/pure.ts).
  const hasWords = (r: Row) =>
    r.tokens.split(",").some((t) => t.trim() !== "");
  const needsAccount = (r: Row) => r.account_id === "" && hasWords(r);
  const save = useMutation({
    // every Budget-page list save reads the server fresh, merges and
    // writes the whole list back: one shared queue, so no two of them
    // interleave and erase each other's rows
    scope: SETTINGS_SAVES,
    // the rows being saved ride along as the variables, so success can
    // tell whether the person kept typing while the save was in flight
    mutationFn: async (sent: Row[]) => {
      // the goals list is replaced wholesale, but these rows were
      // seeded at mount — the planner writes the "Savings" goal and
      // may have saved since. Merge against the server's CURRENT list:
      // rows the user touched here win, untouched rows follow the live
      // copy, goals added elsewhere since mount are carried through.
      const cur = await api.settings();
      const curG = cur.savings_goals ?? [];
      const baseNames = new Set(baseline.current);
      const curByName = new Map(curG.map((g) => [g.name, g]));
      const out: SavingsGoal[] = [];
      for (const r of sent) {
        const name = r.name.trim();
        if (!name) continue;
        if (!r.touched) {
          const live = curByName.get(name);
          if (live) { out.push(live); continue; }
          if (baseNames.has(name)) continue;   // deleted elsewhere
        }
        out.push({ name, target: num(r.target, `${name} target`),
                   target_date: r.target_date || null,
                   monthly_plan: num(r.monthly_plan, `${name} plan`),
                   account_id: r.account_id || null,
                   tokens: r.tokens.split(",").map((t) => t.trim())
                     .filter(Boolean),
                   start_balance: num(r.start_balance,
                                      `${name} starting balance`),
                   mode: r.mode === "sweep" ? "sweep" : "monthly" });
      }
      for (const g of curG)
        if (!baseNames.has(g.name) && !out.some((o) => o.name === g.name))
          out.push(g);                          // added elsewhere since mount
      // seeds ["settings"] with the returned view — the planner's Savings
      // row reads the same list
      return saveSettings(qc, { savings_goals: out }, cur);
    },
    onSuccess: (v, sent) => {
      // the saved view is the new merge base: a goal added here and saved
      // is no longer "added elsewhere", so removing or renaming it in a
      // later save must not carry it back through
      const goals = v.savings_goals ?? [];
      // every edit makes a new rows array: the same array means nothing
      // was typed since the save began, and only then does the saved view
      // replace the rows — edits typed in flight stay, still unsaved
      const edited = rowsNow.current !== sent;
      // mid-edit, only the names the sent rows held (see savedMergeBase)
      baseline.current = savedMergeBase(goals.map((g) => g.name),
        edited ? sent : undefined, baseline.current);
      if (!edited) setRows(goals.map(goalRow));
      setErr(null); if (!edited) onDirtyChange?.(false); onSaved();
    },
    onError: (e) => setErr(errText(e)),
  });
  const upd = (i: number, patch: Partial<Row>) => {
    touch();
    setRows(rows.map(
      (r, j) => (j === i ? { ...r, ...patch, touched: true } : r)));
  };
  const prog = new Map(
    (today.data?.savings_goals ?? []).map((p) => [p.name, p]));
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Savings goals{" "}
        <span className="mut" style={{ fontSize: 13, fontWeight: 400 }}>
          — trip fund, emergency fund; progress comes from real transfers</span></h2>
      <p className="mut">A goal tracks transfers into its account; its
        monthly plan comes out of excess cash.{" "}
        <Link to="/help?topic=budget">How this works</Link></p>
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
      {rows.map((r, i) => {
        const p = prog.get(r.name);
        // the budget plan's own Savings line, with no account to measure
        // it yet: its amount is set on the planner, and the one thing to
        // choose here is the account it lands in — once chosen it is a
        // goal like any other (unbound, it rides along untouched on a save)
        if (isPlanOnlySavingsGoal(r) && !r.touched)
          return (
            <div key={i} className="mut" style={{ fontSize: 13,
                  margin: ".5rem 0" }}>
              <b style={{ color: "var(--ink)" }}>Savings</b> — the plan&apos;s
              savings line{Number(r.monthly_plan) > 0
                ? ` (${money(Number(r.monthly_plan))}/month)` : ""}, set on
              the planner above. Pick the account it lands in to measure it.
              {accts.data === undefined && accts.isError ? (
                <FailedLine q={accts} what="the accounts" />
              ) : (
              <label style={{ display: "block", marginTop: ".3rem" }}>Account{" "}
                <select value=""
                        onChange={(e) => upd(i, { account_id: e.target.value })}>
                  <option value="">no account (plan only)</option>
                  {(accts.data?.accounts ?? [])
                    .filter((a) => a.goal_destination)
                    .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}{a.mask ? ` ···${a.mask}` : ""}</option>
                  ))}
                </select></label>)}</div>);
        return (
          <div key={i} className="card" style={{ margin: ".5rem 0",
                padding: "12px 14px" }}>
            <div className="field-grid">
              <label>Name
                <input value={r.name} placeholder="Trip fund" maxLength={60}
                       onChange={(e) => upd(i, { name: e.target.value })} /></label>
              <label>Target $
                <input inputMode="decimal" value={r.target}
                       onChange={(e) => upd(i, { target: e.target.value })} /></label>
              <label>Target date <span className="mut">(optional)</span>
                <input type="date" value={r.target_date}
                       onChange={(e) => upd(i, { target_date: e.target.value })} /></label>
              <label>Plan $/month
                <input inputMode="decimal" value={r.monthly_plan}
                       onChange={(e) => upd(i, { monthly_plan: e.target.value })} /></label>
              <label>Contribute
                <select value={r.mode}
                        onChange={(e) => upd(i, { mode: e.target.value })}>
                  <option value="monthly">every month (fixed plan)</option>
                  <option value="sweep">only when the month worked out (sweep)</option>
                </select></label>
              {/* an unread account list is not "no account": the failed
                  line in the picker's place */}
              {accts.data === undefined && accts.isError ? (
                <label>Account
                  <FailedLine q={accts} what="the accounts" /></label>
              ) : (
              <label>Account
                <select value={r.account_id}
                        onChange={(e) => upd(i, { account_id: e.target.value })}>
                  <option value="">no account (plan only)</option>
                  {/* open cash and investment accounts a transfer can
                      reach (the server's goal_destination), with their
                      last four; the one already chosen stays listed */}
                  {(accts.data?.accounts ?? [])
                    .filter((a) => a.goal_destination || a.id === r.account_id)
                    .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}{a.mask ? ` ···${a.mask}` : ""}</option>
                  ))}
                </select></label>)}
              <label>Match words <span className="mut">(optional, comma-sep)</span>
                {/* words only carve a goal out of an account; with no
                    account they stay editable only so existing ones can
                    be cleared */}
                <input value={r.tokens} placeholder="trip"
                       disabled={r.account_id === "" && !hasWords(r)}
                       onChange={(e) => upd(i, { tokens: e.target.value })} /></label>
              <label>Starting balance $ <span className="mut">(before tracking)</span>
                <input inputMode="decimal" value={r.start_balance}
                       onChange={(e) => upd(i, { start_balance: e.target.value })} /></label>
            </div>
            {needsAccount(r) && (
              <Note tone="bad" style={{ marginTop: ".4rem" }}>
                Match words need an account — pick the account the money
                lands in.</Note>
            )}
            {p && p.pct != null && (
              <div className="mut" style={{ fontSize: 13, marginTop: ".4rem" }}>
                {money(p.saved)} of {money(p.target)} ({p.pct}%)
                {/* A sweep goal contributes in one lump at month end, so
                    the last-3-months pace text reads "off pace" all
                    month on a goal that is fine. Say what this goal's
                    month actually did instead — the Today line's wording,
                    per goal, since the pooled sentence there cannot tell
                    two sweep goals apart. */}
                {p.mode === "sweep" && p.swept_this_month != null
                  ? (p.sweep_satisfied
                      ? ` — swept ${money(p.swept_this_month)} this month`
                      : ` — swept ${money(p.swept_this_month)} of `
                        + `${money(p.monthly_plan)} this month`)
                  : p.on_pace === false ? " — off pace" :
                 p.on_pace ? " — on pace" :
                 p.eta && p.pct < 100 ? ` — ~${mmdd(p.eta)}` : ""}
              </div>
            )}
            <button type="button" style={{ marginTop: ".4rem" }}
                    onClick={() => { touch();
                                     setRows(rows.filter((_, j) => j !== i)); }}>
              Remove goal</button>
          </div>
        );
      })}
      <div style={{ display: "flex", gap: ".5rem", marginTop: ".5rem" }}>
        <button type="button" onClick={() => { touch(); setRows([...rows,
          { name: "", target: "", target_date: "", monthly_plan: "",
            account_id: "", tokens: "", start_balance: "", mode: "monthly",
            touched: true }]); }}>
          Add goal</button>
        <button className="pri" disabled={save.isPending}
                onClick={() => save.mutate(rows)}>
          {save.isPending ? "saving…" : "Save savings goals"}</button>
      </div>
    </div>
  );
}
