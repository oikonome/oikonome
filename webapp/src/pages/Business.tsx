import { type InfiniteData, useInfiniteQuery, useQuery, useQueryClient }
  from "@tanstack/react-query";
import { useEffect, useState } from "react";

// double-submit guard: wrap an async action, expose a pending flag to disable
// its trigger while in flight
function useBusy() {
  const [busy, setBusy] = useState(false);
  const run = (p: Promise<unknown>) => {
    setBusy(true);
    return Promise.resolve(p).finally(() => setBusy(false));
  };
  return [busy, run] as const;
}
import { Link, useSearchParams } from "react-router";
import BusinessWizard from "../components/BusinessWizard";
import { bizDefaultTaxYear, bizTaxYears,
  bizShownBucket, bizNeedsLine, bizUnchosen, changedText, memberPatch,
  numberFieldsPatch,
  numberDraft, percentDraft, bizMemberDoorMissing, bizPairingAnswers,
  bizPairingQuestion,
  bizQuestionsNote, bizLoanWords, bizPrincipalLines } from "../bizmath";
import { EMPTY_LINES, failLine, figureGreyed, householdDay, kindWords, knownOr,
         localYmd,
         UNKNOWN_FIGURE, bizViewWithout }
  from "../moneymath";
import { FailedLine } from "../components/Loaded";
import EmptyState from "../components/EmptyState";

// the household's day, not the browser's: near midnight across zones the
// browser would date a trip, a payment or a tax year on the wrong day
function useHouseholdDay(): Date {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  return householdDay(new Date(), me.data?.timezone);
}
import ReceiptPanel from "../components/ReceiptPanel";
import { NoteEditor } from "../components/TxnTable";
import { api, errText, kindIs, mmdd, money, toast, type Account, type BizData,
         type BizTxn, type BusinessSummary, type Entity, type EquityMovement,
         type EstimatedTax,
         type MileageTrip, type Obligation, type Vendor,
         catLabel, req } from "../api/client";
import { patchList, patchQueries, patchQuery, removeFromList }
  from "../api/cache";
import { byPersonChanged } from "../byPerson";
import { canEdit, isOwner, isViewer } from "../role";
import SegmentedControl from "../components/SegmentedControl";

// Assigning an account moves its money between the personal and business
// sides, so everything derived from that entity's ledger shifts with it.
// The keys are entity-scoped; the page only ever has one open.
const afterAccountsMoved = (qc: ReturnType<typeof useQueryClient>,
                            entityId: string) => {
  for (const k of ["pnl", "biz-txns", "balancesheet", "esttax",
                   "biz-suggestions", "vendors"])
    qc.invalidateQueries({ queryKey: [k, entityId] });
  qc.invalidateQueries({ queryKey: ["biz-summary"] });
  qc.invalidateQueries({ queryKey: ["today"] });
  // top holdings leaves a business account's positions out of the
  // personal view
  qc.invalidateQueries({ queryKey: ["holdings"] });
};

// Every figure a cost's bucket, line or interest part is in, beside the
// transactions list itself: the profit and loss, the review queue, the
// estimate, and the capital account with the two places that print it.
const costFiguresMoved = (qc: ReturnType<typeof useQueryClient>,
                          entityId: string) => {
  for (const k of ["pnl", "biz-suggestions", "esttax", "balancesheet",
                   "equity", "entity"])
    qc.invalidateQueries({ queryKey: [k, entityId] });
};

// business-entity management ----------------------------------------

const STRUCTURES: [string, string][] = [
  ["single_member_llc", "Single-member LLC"],
  ["multi_member_llc", "Multi-member LLC"],
  ["sole_prop", "Sole proprietorship"],
  ["s_corp", "S-corp"],
];
const structLabel = (s: string) =>
  STRUCTURES.find(([v]) => v === s)?.[1] || s;

// a refused write, said where the reader is — toast() owns the event
const toastErr = (e: unknown) => toast(errText(e));
// confirm before a destructive/irreversible action
const confirmThen = (msg: string, run: () => void) => {
  if (window.confirm(msg)) run();
};

// Business is its own section with its own sub-menu, a second row under
// the main nav. On one page everything is cluttered together and nothing
// is findable; the section COMPONENTS (EquitySection, BooksSection,
// TaxSection...) exist either way — what the sub-menu adds is a way to
// see one at a time.
export type BizTab = "overview" | "transactions" | "books" | "tax"
  | "log" | "settings";

const BIZ_TABS: { key: BizTab; label: string }[] = [
  { key: "overview", label: "Overview" },
  { key: "transactions", label: "Review" },
  { key: "books", label: "Books" },
  { key: "tax", label: "Tax" },
  { key: "log", label: "Receipts" },
];

// BIZ_TABS is the NAV list — "settings" is missing from it on purpose (it
// renders apart, pushed right). Validating the ?tab= param against that list
// would reject "settings" as unknown and bounce every click back to
// overview, leaving the tab unreachable. Validate against every real tab.
const BIZ_TAB_KEYS: readonly BizTab[] = [...BIZ_TABS.map((x) => x.key),
                                         "settings"];

function BizNav({ tab, onTab }: { tab: BizTab; onTab: (t: BizTab) => void }) {
  return (
    <div style={{ display: "flex", gap: ".5rem", alignItems: "center",
                  margin: ".2rem 0 1rem" }}>
      <SegmentedControl label="Business view"
        value={tab === "settings" ? null : tab} onChange={onTab}
        options={BIZ_TABS.map((x) => ({ value: x.key, label: x.label }))} />
      {/* Pushed right, apart from the working tabs, because setup is
          something you finish rather than a place you work — but still the
          same control, so it reads as a place to go and shows the same
          chosen state when you are there. */}
      <SegmentedControl label="Business setup" style={{ marginLeft: "auto",
                                                         flex: "none" }}
        value={tab === "settings" ? "settings" : null} onChange={onTab}
        options={[{ value: "settings" as BizTab, label: "Settings" }]} />
    </div>
  );
}

function AddEntity({ onDone, onCancel }:
  { onDone: (id?: string) => void; onCancel: () => void }) {
  const [f, setF] = useState({ name: "", structure: "single_member_llc",
    state: "", ein: "", formation_date: "", business_start_date: "" });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const set = (k: string) => (e: { target: { value: string } }) =>
    setF({ ...f, [k]: e.target.value });
  const submit = async () => {
    setBusy(true); setErr("");
    try {
      const created = await api.entityCreate({
        name: f.name.trim(), structure: f.structure,
        state: f.state || undefined, ein: f.ein || undefined,
        formation_date: f.formation_date || undefined,
        business_start_date: f.business_start_date || undefined });
      onDone(created.id);
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <div className="card" style={{ marginTop: ".8rem" }}>
      <h3 style={{ marginTop: 0 }}>Add a business</h3>
      <div style={{ display: "grid", gap: ".6rem",
        gridTemplateColumns: "repeat(auto-fit,minmax(12rem,1fr))" }}>
        <label>Name<input value={f.name} onChange={set("name")}
          placeholder="Acme LLC" /></label>
        <label>Structure<select value={f.structure} onChange={set("structure")}>
          {STRUCTURES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select></label>
        <label>State<input value={f.state} onChange={set("state")}
          placeholder="CA" maxLength={2} /></label>
        <label>EIN<input value={f.ein} onChange={set("ein")}
          placeholder="XX-XXXXXXX" /></label>
        <label>Formation date<input type="date" value={f.formation_date}
          onChange={set("formation_date")} /></label>
        <label>Business start<input type="date" value={f.business_start_date}
          onChange={set("business_start_date")} /></label>
      </div>
      <div style={{ marginTop: ".8rem", display: "flex", gap: ".5rem" }}>
        <button className="pri" disabled={busy || !f.name.trim()}
          onClick={submit}>Create</button>
        <button onClick={onCancel}>Cancel</button>
      </div>
      {err && <p className="bad" style={{ marginBottom: 0 }}>{err}</p>}
      <p className="mut" style={{ marginBottom: 0, fontSize: ".85rem" }}>
        The EIN is encrypted at rest — only its last 4 digits are shown back.</p>
    </div>
  );
}

function EditEntityForm({ entity, onDone, onCancel }:
  { entity: Entity; onDone: () => void; onCancel: () => void }) {
  // what the fields held when the form opened: only one changed since is
  // sent, so a save never undoes a change made elsewhere meanwhile
  const [loaded] = useState({
    name: entity.name, structure: entity.structure, state: entity.state || "",
    formation_date: entity.formation_date || "",
    business_start_date: entity.business_start_date || "",
    owner: entity.owner ?? "unknown" });
  const [f, setF] = useState({ ...loaded, ein: "" });
  // whose business it is, with the server's labels; an older server sends
  // no choices, and then nothing is drawn or sent
  const owners = entity.owner_options ?? [];
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const set = (k: string) => (e: { target: { value: string } }) =>
    setF({ ...f, [k]: e.target.value });
  const save = async () => {
    setBusy(true); setErr("");
    try {
      // the EIN is write-only and opens blank, so it goes out only when typed
      const { ein, ...draft } = f;
      const body = changedText(draft, loaded);
      if (ein.trim()) body.ein = ein.trim();
      if (Object.keys(body).length) await api.entityUpdate(entity.id, body);
      onDone();
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  };
  return (
    <div className="card" style={{ marginTop: ".6rem" }}>
      <h4 style={{ marginTop: 0 }}>Edit details</h4>
      <div style={{ display: "grid", gap: ".6rem",
        gridTemplateColumns: "repeat(auto-fit,minmax(12rem,1fr))" }}>
        <label>Name<input value={f.name} onChange={set("name")} /></label>
        <label>Structure<select value={f.structure} onChange={set("structure")}>
          {STRUCTURES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select></label>
        <label>State<input value={f.state} onChange={set("state")}
          maxLength={2} /></label>
        <label>EIN<input value={f.ein} onChange={set("ein")}
          placeholder={entity.ein_last4 ? `•••••${entity.ein_last4} (unchanged)` : "XX-XXXXXXX"} /></label>
        <label>Formation date<input type="date" value={f.formation_date}
          onChange={set("formation_date")} /></label>
        <label>Business start<input type="date" value={f.business_start_date}
          onChange={set("business_start_date")} /></label>
        {owners.length > 0 && (
          <label>Whose business<select value={f.owner}
            onChange={set("owner")}>
            {owners.map(o => <option key={o.value} value={o.value}>
              {o.label}</option>)}
          </select></label>)}
      </div>
      {owners.length > 0 && (
        <p className="mut" style={{ marginBottom: 0, fontSize: ".85rem" }}>
          Whose W-2 wages the self-employment tax counts against the Social
          Security wage base.</p>)}
      <div style={{ marginTop: ".8rem", display: "flex", gap: ".5rem" }}>
        <button className="pri" disabled={busy || !f.name.trim()}
          onClick={save}>Save</button>
        <button onClick={onCancel}>Cancel</button>
      </div>
      {err && <p className="bad" style={{ marginBottom: 0 }}>{err}</p>}
    </div>
  );
}

/** Tax set-aside: what you owe versus what is actually sitting in the
 *  business — put aside a share of profit, and keep a running balance of
 *  owed versus saved.
 *
 *  The RATE is not a flat 25% — estimated tax already computes the real
 *  figure from profit, SE tax and deductions, so a hardcoded percentage
 *  would be less accurate than what the app already knows. The effective
 *  percentage is shown instead, which answers the same question honestly.
 *
 *  "Saved" is the NOMINATED tax-reserve account when the entity has one —
 *  the ring-fenced answer. Until then it falls back to all business cash,
 *  which answers the weaker question "is the money there at all", and the
 *  card says which of the two it is showing rather than letting the number
 *  imply the stronger one.
 */
/** What would make a figure covering every member the household's share:
 *  the server's own rule, so the screen never asks for a mark that changes
 *  nothing (an S-corp is never split; a marked member needs every share
 *  given, together 100%). Older servers send no reason; they get the
 *  plain request to mark a member. */
function bizHouseholdHint(why: EstimatedTax["household_unavailable"]): string {
  if (why === "s_corp") return "";
  if (why === "shares_incomplete")
    return " — your member is marked \"this is us\", but every member needs an ownership share and together they must make 100% before yours can be split out";
  return " — mark your member as \"this is us\" under Settings (with every member's share given, together 100%) to see yours";
}

function TaxSetAside({ entity }: { entity: Entity }) {
  const year = useHouseholdDay().getFullYear();
  const tax = useQuery({ queryKey: ["esttax", entity.id, year],
    queryFn: () => api.estTax(entity.id, year) });

  // a failed estimate keeps the card's place; it is not "no tax to set aside"
  if (!tax.data)
    return tax.isError ? (
      <div className="card">
        <h4 style={{ marginTop: 0 }}>Set aside for tax</h4>
        <FailedLine q={tax} what="the tax set-aside" />
      </div>
    ) : null;
  const owed = tax.data.total_estimated;
  // Every figure on the card is the server's (selfemploy.tax_set_aside),
  // on the estimate's footing: when it is the household member's share,
  // so are the profit it is a rate of, the payments made toward it and
  // the cash held for it. "Covered by" is the printed cash less the
  // printed still to pay, so the card adds up as shown.
  const sa = tax.data.set_aside;
  const share = tax.data.covers === "household" && tax.data.household
    ? tax.data.household.ownership_pct : null;
  const paid = sa.paid;
  const due = sa.still_due;
  const reserve = sa.account;
  const ringFenced = !!reserve;
  const cash = sa.held;
  const stale = sa.stale;
  const gap = sa.covered;
  const pct = sa.rate_of_profit;

  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>Set aside for tax</h4>
      <div className="grid cols3" style={{ gap: ".6rem" }}>
        <div>
          <div className="sub">Estimated for {year}</div>
          <div className="kpi sm">{money(owed)}</div>
          {pct !== null && <div className="sub">{pct}% of{" "}
            {share != null ? "your share of " : ""}profit</div>}
          {paid > 0 && <div className="sub">{money(paid)} paid,{" "}
            {money(due)} still to pay (a prior-year balance paid in April
            counts as paid here)</div>}
        </div>
        <div>
          <div className="sub">{share != null ? `Your ${share}% of ` : ""}
            {ringFenced ? (share != null ? "the tax account"
                                         : "In the tax account")
                        : (share != null ? "business cash" : "Business cash")}
          </div>
          <div className="kpi sm">{money(cash)}</div>
          {reserve && <div className="sub">{reserve.name}
            {reserve.mask ? ` ····${reserve.mask}` : ""}</div>}
        </div>
        {/* a $0 estimate: the cash is not "covering" anything, so it is
            said as what it is, in the neutral colour; the claim that no tax
            is due is the server's alone (older-server path: stands in for
            nothing_owed — no claim either way) */}
        {owed === 0 ? (
          <div style={{ alignSelf: "center" }}>
            {money(gap)} set aside
            {sa.nothing_owed ? ` — ${sa.nothing_owed}` : ""}</div>
        ) : (
        <div>
          <div className="sub">{gap >= 0 ? "Covered by" : "Short by"}</div>
          <div className="kpi sm" style={{ color: gap >= 0
            ? "var(--green, #4a4)" : "var(--amber, #e6b159)" }}>
            {money(Math.abs(gap))}</div>
        </div>
        )}
      </div>
      {/* the estimate counts loan payments whole: the server's sentence */}
      {tax.data.principal_note && (
        <p className="sub" style={{ marginBottom: 0 }}>
          {tax.data.principal_note}</p>)}
      {stale && (
        <div className="note" style={{ marginTop: ".5rem" }}>
          The account nominated as this business's tax reserve is no longer
          assigned to it, so this is showing all business cash instead. Pick
          one again under Settings → Tax reserve.
        </div>
      )}
      <p className="sub" style={{ marginBottom: 0 }}>
        {ringFenced
          ? <>“Saved” is the balance of the account you nominated as this
              business's tax reserve, so this answers “is it ring-fenced”.</>
          : <>“Saved” here is all business cash, so this answers “is the money
              there”, not “is it ring-fenced”. Nominate a tax account under
              Settings to make it the stronger question.</>}
        {/* the percentage is spoken of only where one is printed */}
        {pct !== null && <>{" "}The percentage is computed from your actual
          profit and SE tax, not a flat rule of thumb.</>}{" "}Not tax advice.
      </p>
    </div>
  );
}

/** Which account holds this entity's tax money.
 *
 *  Measured against ALL business cash, "Set aside for tax" answers "is the
 *  money there", not "is it ring-fenced". Setting estimated tax aside in a
 *  separate account is ordinary practice for a self-employed filer, and the
 *  app already computes the figure — so the entity records where that money
 *  lives.
 *
 *  Only accounts already ASSIGNED to this business are offered — the server
 *  refuses anything else, because nominating a personal account (or another
 *  entity's) would misreport the set-aside for both.
 */
function TaxReservePicker({ entity, accounts, ro }: {
  entity: Entity;
  accounts: { id: string; name: string; mask: string | null; kind: string;
              balance_current: number | null }[];
  ro: boolean;
}) {
  const qc = useQueryClient();
  const [busy, run] = useBusy();
  const eligible = accounts.filter(a => kindIs(a, "depository"));
  const current = entity.tax_reserve_account_id || "";
  // nominated, but that account is no longer one of this entity's
  const dangling = !!current && !eligible.some(a => a.id === current);
  // The select is bound to the entity in the cached summary, so write the
  // nomination there as the response lands, or it snaps back to the old
  // value until the summary refetches. A nomination moves no money:
  // only the summary and the entity itself change.
  const save = (id: string) => run(
    api.entityUpdate(entity.id, { tax_reserve_account_id: id })
      .then((e) => {
        patchList<BusinessSummary, Entity>(qc, ["biz-summary"], "entities",
          (x) => x.id === entity.id,
          { tax_reserve_account_id: e.tax_reserve_account_id ?? (id || null) });
        qc.setQueryData<Entity>(["entity", entity.id], (old) =>
          old && { ...old, ...e });
        qc.invalidateQueries({ queryKey: ["biz-summary"] });
        qc.invalidateQueries({ queryKey: ["entity", entity.id] });
        // the set-aside card's held figure is the estimate reply's
        qc.invalidateQueries({ queryKey: ["esttax", entity.id] });
      })
      .catch(toastErr));

  if (!eligible.length)
    return (
      <p className="mut" style={{ marginTop: 0, fontSize: ".85rem" }}>
        Assign a bank account to this business first — then you can nominate
        one of them as the account its tax money sits in.
      </p>
    );
  return (
    <>
      <p className="mut" style={{ marginTop: 0, fontSize: ".85rem" }}>
        Nominate the account you keep this business's tax money in. The
        set-aside card then measures THAT balance against what you owe,
        instead of all business cash — the difference between "is it
        ring-fenced" and "is the money there somewhere".
      </p>
      {/* A nomination whose account has since been unassigned reads as
          "none nominated" here, while the set-aside card correctly says a
          nominated account is missing. Two surfaces disagreeing about the
          same fact is worse than either message alone — say it here too,
          and keep the value so a re-assign restores it rather than
          silently resetting to none. */}
      {dangling && (
        <div className="note" style={{ marginTop: 0 }}>
          The account nominated as this business's tax reserve is no longer
          assigned to it, so the set-aside card is measuring all business
          cash. Re-assign that account, or pick another below.
        </div>
      )}
      <select value={dangling ? "" : current} disabled={ro || busy}
              aria-label="Tax reserve account"
              onChange={(e) => save(e.target.value)}>
        <option value="">{dangling
          ? "— the nominated account is missing — pick another —"
          : "— none nominated (measure all business cash) —"}</option>
        {eligible.map(a => (
          <option key={a.id} value={a.id}>
            {a.name}{a.mask ? ` ····${a.mask}` : ""}
            {a.balance_current != null ? ` — ${money(a.balance_current)}` : ""}
          </option>
        ))}
      </select>
    </>
  );
}

/** Schedule C review queue: uncategorized only, accept or override, until
 *  empty — a dedicated review queue, not a filter over the ledger.
 *
 *  Suggest-and-confirm, NOT auto-apply. The personal side auto-applies a
 *  learned merchant category because a wrong one is cosmetic; a wrong
 *  Schedule C line is a wrong number on a filed return. So every row is
 *  committed by a human, and the queue says WHERE each suggestion came
 *  from — "merchant" is your own prior decision for that vendor, a kind
 *  badge names the vendor's business kind (never the bank's category), and
 *  no badge means it had no basis and declined to guess rather than
 *  inventing one.
 */
function ReviewQueue({ entity, ro }: { entity: Entity; ro?: boolean }) {
  const qc = useQueryClient();
  // pending per ROW — one shared flag would grey every Accept in the queue
  // while a single decision is in flight
  const [pending, setPending] = useState<string | null>(null);
  const [override, setOverride] = useState<Record<string, string>>({});
  const q = useQuery({ queryKey: ["biz-suggestions", entity.id],
    queryFn: () => api.bizSuggestions(entity.id) });
  type Sugg = NonNullable<typeof q.data>;

  const rows = q.data?.suggestions || [];
  const lines = q.data?.lines || [];
  const commit = (txnId: string, line: string) => {
    setPending(txnId);
    // The bucket sent with the line is the queue's date-derived default,
    // and the save replaces whatever bucket the row has. Read the queue
    // fresh first: a row given a bucket since (on the Books tab, or on
    // another device) has left it, and saving the cached default would
    // undo that choice.
    api.bizSuggestions(entity.id)
      .then((fresh) => {
        const row = fresh.suggestions.find((x) => x.txn_id === txnId);
        if (!row) {
          qc.setQueryData(["biz-suggestions", entity.id], fresh);
          toast("Already classified elsewhere — the list is up to date.");
          return;
        }
        return api.bizClassify(entity.id, txnId,
          { bucket: row.suggested_bucket, sched_c_line: line })
          .then(() => afterCommit(txnId));
      })
      .catch(toastErr)
      .finally(() => setPending((p) => (p === txnId ? null : p)));
  };
  const afterCommit = (txnId: string) => {
    // the decided row leaves the queue now — the server has committed
    // it, and waiting for the refetch to prove that left it sitting
    // there; the count on the Overview tile follows the same payload
    qc.setQueryData<Sugg>(["biz-suggestions", entity.id], (old) =>
      old && { ...old,
               suggestions: old.suggestions.filter((x) => x.txn_id !== txnId),
               unclassified: Math.max(0, old.unclassified - 1) });
    costFiguresMoved(qc, entity.id);
    qc.invalidateQueries({ queryKey: ["biz-txns", entity.id] });
  };

  if (q.isPending) return <p className="mut">loading…</p>;
  // a failed queue is not an empty one
  if (q.data === undefined)
    return (
      <div className="card">
        <h4 style={{ marginTop: 0 }}>Schedule C review</h4>
        <FailedLine q={q} what="the review queue" />
      </div>
    );
  if (!rows.length)
    return (
      <div className="card">
        <h4 style={{ marginTop: 0 }}>Schedule C review</h4>
        <p className="mut" style={{ marginBottom: 0 }}>
          Nothing to review — every business transaction has a line.</p>
      </div>
    );

  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>Schedule C review
        <span className="mut" style={{ fontWeight: 400 }}> — {q.data?.unclassified ?? rows.length} to go</span>
      </h4>
      <p className="sub" style={{ marginTop: 0 }}>
        Nothing is filed automatically. Accept a suggestion or pick a
        different line; a wrong line is a wrong number on your return.
      </p>
      <table className="txn-table"><tbody>
        {rows.slice(0, 25).map((s) => {
          const chosen = override[s.txn_id] ?? s.suggested_line ?? "";
          return (
            <tr key={s.txn_id}>
              <td style={{ whiteSpace: "nowrap" }} className="mut">
                {s.date ? mmdd(s.date) : ""}</td>
              {/* the space keeps the payee and its badge two words to a
                  screen reader */}
              <td>{s.payee}{" "}
                {s.source === "merchant" && (
                  <span className="pill g" style={{ marginLeft: 6 }}
                        title="you classified this merchant before">learned</span>)}
                {s.source === "kind" && (
                  <span className="pill m" style={{ marginLeft: 6 }}
                        title="suggested from what this vendor is — check it">
                    {s.kind_label ?? "suggested"}</span>)}
              </td>
              <td className="num">{money(s.amount)}</td>
              <td>
                {/* viewer-gated like every other Business write — these
                    controls 403 server-side, so they must not render
                    enabled */}
                <select aria-label={`Schedule C line for ${s.payee}`} value={chosen} disabled={ro}
                        onChange={(e) => setOverride(
                          { ...override, [s.txn_id]: e.target.value })}>
                  <option value="">choose a line…</option>
                  {lines.map((l) => <option key={l} value={l}>{l}</option>)}
                </select>
              </td>
              <td style={{ width: "1%" }}>
                <button className="pri"
                        disabled={pending === s.txn_id || !chosen || ro}
                        onClick={() => commit(s.txn_id, chosen)}>
                  {s.suggested_line && chosen === s.suggested_line
                    ? "Accept" : "Save"}</button>
              </td>
            </tr>
          );
        })}
      </tbody></table>
      {rows.length > 25 && (
        // the reply's list is capped; `unclassified` is the true backlog
        <p className="sub">Showing 25 of {q.data?.unclassified ?? rows.length}
          {" "}— the list refills as you go.</p>
      )}
    </div>
  );
}

/** Overview: the four numbers an owner actually looks at. Not a redirect
 *  and not an empty-when-clean inbox — a real dashboard, because "how is
 *  the business doing" is one of the four jobs people come here for.
 *
 *  Every figure is the server's; nothing is summed or recomputed here.
 */
function OverviewSection({ entity }: { entity: Entity }) {
  const year = useHouseholdDay().getFullYear();
  const pnl = useQuery({ queryKey: ["pnl", entity.id, year],
    queryFn: () => api.entityPnl(entity.id, year) });
  const comp = useQuery({ queryKey: ["compliance", entity.id],
    queryFn: () => api.entityCompliance(entity.id) });
  const tax = useQuery({ queryKey: ["esttax", entity.id, year],
    queryFn: () => api.estTax(entity.id, year) });
  const sugg = useQuery({ queryKey: ["biz-suggestions", entity.id],
    queryFn: () => api.bizSuggestions(entity.id) });

  // LOCAL date, not toISOString() — that is UTC, so west of Greenwich it
  // reports the next day/month for most of the evening
  const ymd = localYmd;
  // This month's profit and the cash in the business are the P&L reply's
  // (books.period_profit by the year's own rules, books.entity_cash with
  // linked backups and hidden accounts out)
  const monthProfit = pnl.data?.this_month.net_operating;
  const cash = pnl.data?.cash;

  const today = ymd(useHouseholdDay());        // local, per ymd() above
  // "none" only from a calendar that answered: unread, it is unknown
  const deadlines = knownOr(comp, (d) => d.obligations || []);
  const next = (deadlines ?? [])
    .filter(o => (o.due || "") >= today)
    .sort((a, b) => (a.due || "").localeCompare(b.due || ""))[0];

  // the endpoint's real COUNT, not the length of the capped page it
  // returned — that would stick the tile at the page size. Unread, it is
  // unknown: never "0 — nothing outstanding".
  const attention = knownOr(sugg, (d) => d.unclassified);

  const Tile = ({ label, value, sub, greyed }: {
    label: string; value: string; sub?: string; greyed?: boolean }) => (
    <div className="tile" style={greyed ? { opacity: 0.55 } : undefined}>
      <div className="sub">{label}</div>
      <div className="kpi sm">{value}</div>
      {sub && <div className="sub">{sub}</div>}
    </div>
  );

  return (
    <>
    <div className="grid cols4" style={{ gap: ".6rem", marginTop: ".7rem" }}>
      <Tile label="Profit this year" greyed={figureGreyed(pnl)}
            value={pnl.data ? money(pnl.data.net_operating) : UNKNOWN_FIGURE}
            sub={pnl.data ? `${money(monthProfit)} this month` : undefined} />
      <Tile label="Cash in the business" greyed={figureGreyed(pnl)}
            value={cash ? money(cash.total) : UNKNOWN_FIGURE}
            sub={cash ? `${cash.accounts} account${cash.accounts === 1 ? "" : "s"}`
                      : undefined} />
      <Tile label="Next deadline" greyed={figureGreyed(comp)}
            value={deadlines === null ? UNKNOWN_FIGURE
                   : next ? mmdd(next.due) : "none"}
            sub={tax.data ? `${money(tax.data.next_payment
                                     ?? tax.data.quarterly)} est. quarterly`
                          : undefined} />
      <Tile label="Needs attention" greyed={figureGreyed(sugg)}
            value={attention === null ? UNKNOWN_FIGURE : String(attention)}
            sub={attention === null ? undefined
                 : attention ? "unclassified transactions"
                 : "nothing outstanding"} />
    </div>
    {/* a tile that counts loan payments whole, principal included, says
        so: the server's sentence for each figure */}
    {bizPrincipalLines(pnl.data, tax.data).map((line) => (
      <p key={line} className="sub" style={{ margin: ".4rem 0 0" }}>
        {line}</p>))}
    {/* each read the tiles come from says so in place when it failed */}
    {pnl.data === undefined && pnl.isError && (
      <FailedLine q={pnl} what="this year's profit and cash" />)}
    {comp.data === undefined && comp.isError && (
      <FailedLine q={comp} what="the filing deadlines" />)}
    {tax.data === undefined && tax.isError && (
      <FailedLine q={tax} what="the tax estimate" />)}
    {sugg.data === undefined && sugg.isError && (
      <FailedLine q={sugg} what="the review queue" />)}
    </>
  );
}

function EntityDetail({ entity, flaggedUnassigned, onChange, tab,
                        combined, combining, onCombine, onAdd }:
  { entity: Entity; flaggedUnassigned: number; onChange: () => void;
    tab: BizTab; combined?: boolean; combining?: boolean;
    onCombine?: (v: boolean) => void;
    onAdd?: () => void }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  // the Tax tab's filing year: the package and the 1099 list read the
  // same one, so last year's return can be put together in March
  const hd = useHouseholdDay();
  const taxYears = bizTaxYears(hd, entity.formation_date,
                               entity.business_start_date);
  const [taxYear, setTaxYear] = useState(
    () => bizDefaultTaxYear(hd, taxYears));
  // delete-forever confirm open (typed-name gate lives in the card)
  const [nuke, setNuke] = useState(false);
  const accts = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  const full = useQuery({ queryKey: ["entity", entity.id],
    queryFn: () => api.entityGet(entity.id) });
  const [busy, run] = useBusy();
  // same reason as the wizard: on a ledger with dozens of accounts an
  // unfiltered list is useless for picking the two this business owns
  const [acctQ, setAcctQ] = useState("");
  // the assignment picker is an ACTION, not the default view
  const [picking, setPicking] = useState(false);
  const [showAllAccts, setShowAllAccts] = useState(false);
  const act = (p: Promise<unknown>) => run(p.then(onChange).catch(toastErr));
  // The assigned list and the picker both read entity_id off the cached
  // accounts, so write it there as the response lands — the row moves
  // between "assigned" and the picker at once. Then refetch what an
  // account changing sides really moves (accounts, the entity's books,
  // the verdict) — not the flagged worksheet, which this never touches.
  const assign = (accountId: string, to: string | null) => run(
    api.accountAssignEntity(accountId, to).then(() => {
      patchList<{ accounts: Account[] }, Account>(qc, ["accounts"], "accounts",
        (a) => a.id === accountId, { entity_id: to });
      qc.invalidateQueries({ queryKey: ["accounts"] });
      afterAccountsMoved(qc, entity.id);
    }).catch(toastErr));
  const assigned = (accts.data?.accounts || []).filter(a => a.entity_id === entity.id);
  // Read-only when the entity is archived OR the person is a viewer.
  // Checking only the entity would show an invited household member every
  // control on this page fully enabled — rename, edit, archive, assign
  // accounts, add members — each of which 403s server-side, making the whole
  // page an invitation to a wall. Every other page makes the same check
  // (canEdit).
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  const ro = entity.status !== "active" || isViewer(meQ);
  return (
    <div className="card" style={{ marginTop: 0 }}>
      <div style={{ display: "flex", alignItems: "baseline", gap: ".6rem",
        flexWrap: "wrap" }}>
        <b style={{ fontSize: "1.05rem" }}>{entity.name}</b>
        <span className="sub">{structLabel(entity.structure)}
          {entity.state ? ` · ${entity.state}` : ""}
          {entity.ein_last4 ? ` · EIN •••••${entity.ein_last4}` : ""}
          {entity.business_start_date
            ? ` · operating since ${mmdd(entity.business_start_date)}` : ""}</span>
        {entity.status !== "active" &&
          <span className="pill m">archived · read-only</span>}
        <label className="sub" style={{ marginLeft: "auto", display: "flex",
              gap: ".35rem", alignItems: "center" }}
              title="show business + personal together in every view">
          <input type="checkbox" checked={!!combined} disabled={!!combining}
                 onChange={(e) => onCombine?.(e.target.checked)} />
          combined view</label>
      </div>
      {/* the four tiles are the page's headline, not something below the
          management furniture */}
      {tab === "overview" && <OverviewSection entity={entity} />}
      {/* settings owns the lifecycle: edit, archive/restore, delete
          forever, add another */}
      {tab === "settings" && (
        <>
        <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap",
                      marginTop: ".7rem" }}>
          {!ro && <button onClick={() => setEditing(v => !v)}>
            {editing ? "Close" : "Edit details"}</button>}
          {/* the lifecycle is a write too — viewer-gated like Edit right
              above it (ro also covers archived, where Restore must
              stay reachable for owners: gate on ROLE, not ro) */}
          {canEdit(meQ) && (
            entity.status === "active" ? (
              /* reversible, but say what it means before it happens —
                 the point is that nothing is lost. Mobile asks the same
                 question in its own confirm. */
              <button disabled={busy}
                title="hides the business; every record is kept"
                onClick={() => confirmThen(
                  `Archive ${entity.name}? Every record is kept — books, `
                  + "equity, mileage, compliance stay readable, and you can "
                  + "restore any time.",
                  () => act(api.entityArchive(entity.id)))}>
                Archive</button>
            ) : (
              <button disabled={busy}
                onClick={() => act(api.entityRestore(entity.id))}>
                Restore</button>
            )
          )}
          {isOwner(meQ) && (
            <button disabled={busy} style={{ color: "var(--red)" }}
              onClick={() => setNuke(v => !v)}>Delete forever…</button>
          )}
          {onAdd && <button onClick={onAdd}>+ Add business</button>}
        </div>
        {canEdit(meQ) && entity.status === "active" && (
          <p className="mut" style={{ margin: ".25rem 0 0",
                                      fontSize: ".8rem" }}>
            Archive keeps every record — books, equity, mileage, compliance
            stay readable, and you can restore any time. Delete forever is
            only for a business created by mistake.</p>
        )}
        {nuke && isOwner(meQ) && (
          <DeleteForeverCard entity={entity}
            onDone={() => { setNuke(false); onChange(); }}
            onCancel={() => setNuke(false)} />
        )}
        </>
      )}
      {tab === "settings" && editing && !ro && <EditEntityForm entity={entity}
        onDone={() => { setEditing(false); onChange();
          qc.invalidateQueries({ queryKey: ["entity", entity.id] });
          // whose business it is moves the estimate
          qc.invalidateQueries({ queryKey: ["esttax", entity.id] }); }}
        onCancel={() => setEditing(false)} />}

      {flaggedUnassigned > 0 && !ro && (
        <div className="note" style={{ marginTop: ".4rem" }}>
          <span style={{ flex: 1 }}>{flaggedUnassigned === 1
            ? "1 transaction carries the old business flag. Import it into this entity?"
            : `${flaggedUnassigned} transactions carry the old business flag. Import them into this entity?`}</span>
          <button disabled={busy}
            onClick={() => act(api.entityImportFlags(entity.id).then((r) => {
              // the flagged rows are now this entity's books — and gone
              // from the personal verdict, ledger, reports and lenses
              for (const k of ["pnl", "biz-txns", "biz-suggestions"])
                qc.invalidateQueries({ queryKey: [k, entity.id] });
              for (const k of ["today", "txns", "report", "lens-month",
                               "lens-year"])
                qc.invalidateQueries({ queryKey: [k] });
              return r;
            }))}>
            Import {flaggedUnassigned}</button>
        </div>
      )}


      {/* Setup, not workspace. Entity details, account assignment and
          members on the main page leave it looking half-configured long
          after setup is done, so they live behind a de-emphasized Settings
          tab — reachable, not occupying the surface you work on every
          day. */}
      {tab === "settings" && <>
      <h4 style={{ marginBottom: ".3rem" }}>Accounts</h4>
      {/* Listing EVERY account in the tenant here makes an assignment
          PICKER do duty as a status DISPLAY, so a page about one business
          shows dozens of unrelated, non-business accounts. Default to this
          entity's own accounts; the picker is a deliberate action behind a
          button. */}
      {/* unread accounts are not "No accounts yet" */}
      {accts.data === undefined && accts.isError && (
        <FailedLine q={accts} what="the accounts" />)}
      {!picking ? (
        <>
          {accts.data !== undefined && (
          <p className="mut" style={{ marginTop: 0, fontSize: ".85rem" }}>
            {assigned.length
              ? "Everything in these accounts is this business's money — out of your personal budget."
              : "No accounts yet. Assign one and all its transactions become this business's money."}
          </p>)}
          <table><tbody>
            {assigned.map(a => (
              <tr key={a.id}>
                <td>{a.name} <span className="mut">{kindWords(a.kind)}</span></td>
                <td className="num mut">{a.balance_current != null
                  ? money(a.balance_current) : ""}</td>
                <td style={{ width: "1%", whiteSpace: "nowrap" }}>
                  {ro ? "assigned" : (
                    <button disabled={busy}
                      onClick={() => confirmThen(
                        `Unassign ${a.name}? Its transactions return to personal.`,
                        () => assign(a.id, null))}>
                      unassign</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody></table>
          {!ro && (
            <button style={{ marginTop: ".5rem" }}
                    onClick={() => setPicking(true)}>
              Assign an account…</button>
          )}
        </>
      ) : (
      <>
      <p className="mut" style={{ marginTop: 0, fontSize: ".85rem" }}>
        Pick an account the business owns. All of its transactions — past and
        future — become business money and leave your personal budget.</p>
      <div style={{ display: "flex", gap: ".5rem", alignItems: "center",
                    flexWrap: "wrap", margin: ".3rem 0 .5rem" }}>
        <input aria-label="Search accounts" value={acctQ} placeholder="search accounts"
               onChange={(e) => setAcctQ(e.target.value)}
               style={{ flex: "1 1 12rem" }} />
        <button className="linklike mut"
                style={{ background: "none", border: "none", cursor: "pointer",
                         color: "var(--blue)", textDecoration: "underline" }}
                onClick={() => setShowAllAccts(!showAllAccts)}>
          {showAllAccts ? "hide closed/archived" : "show closed/archived"}
        </button>
      </div>
      {accts.data === undefined ? null
        : accts.data.accounts.length === 0
        ? <p className="mut">No accounts yet.</p>
        : (
        <table><tbody>
          {(accts.data?.accounts || [])
            .filter(a => showAllAccts
              || (a.status !== "archived" && a.balance_current != null))
            .filter(a => { const q = acctQ.trim().toLowerCase();
              return !q || `${a.name} ${a.institution_name || ""}`
                .toLowerCase().includes(q); })
            .sort((x, y) => `${x.institution_name || ""}${x.name}`
              .localeCompare(`${y.institution_name || ""}${y.name}`))
            .map(a => {
            const mine = a.entity_id === entity.id;
            const other = a.entity_id && a.entity_id !== entity.id;
            return (
              <tr key={a.id}>
                <td>{a.name} <span className="mut">{kindWords(a.kind)}</span></td>
                <td className="num mut">{a.balance_current != null
                  ? money(a.balance_current) : ""}</td>
                <td style={{ width: "1%", whiteSpace: "nowrap" }}>
                  {other ? <span className="mut">other business</span>
                    : ro ? (mine ? "assigned" : "")
                    : (
                    <button className={mine ? "pri" : ""} disabled={busy}
                      onClick={() => confirmThen(mine
                        ? `Unassign ${a.name}? Its transactions return to personal.`
                        : `Assign ${a.name} to ${entity.name}? All its transactions become business money and leave your personal budget.`,
                        () => assign(a.id, mine ? null : entity.id))}>
                      {mine ? "✓ assigned" : "assign"}</button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody></table>
      )}
      <button style={{ marginTop: ".5rem" }} onClick={() => setPicking(false)}>
        Done</button>
      </>
      )}
      <p className="mut" style={{ fontSize: ".85rem" }}>
        {assigned.length} account{assigned.length === 1 ? "" : "s"} assigned.
        For a one-off business cost on a personal card, use the
        <b> business</b> button on the Transactions page.</p>

      <h4 style={{ marginBottom: ".3rem" }}>Tax reserve</h4>
      <TaxReservePicker entity={entity} accounts={assigned} ro={ro} />

      <h4 style={{ marginBottom: ".3rem" }}>Members</h4>
      {/* unread members are not "none" */}
      {full.data === undefined && full.isError && (
        <FailedLine q={full} what="the members" />)}
      <MemberList entityId={entity.id} members={full.data?.members || []}
                  editable={!ro && isOwner(meQ)} />
      {/* ownership shares split the tax estimate, so adding a member is
          the owner's call, like editing or removing one */}
      {!ro && isOwner(meQ) && <AddMember entityId={entity.id} onDone={() =>
        bizMembersChanged(qc, entity.id)} />}
      </>}

      {/* one task per tab. Books is the money picture, Tax is what the
          government wants, Log is capture. Grouping follows the job being
          done, not the order these components happened to be written
          in. */}
      {tab === "books" && <>
        <BooksSection entityId={entity.id} readOnly={ro} />
        <BalanceSheetSection entityId={entity.id} />
        <EquitySection entityId={entity.id} readOnly={ro} />
      </>}
      {tab === "tax" && <>
        <TaxSetAside entity={entity} />
        {/* the whole point is ONE action — the failure mode is exporting
            four reports in March and forgetting the fifth */}
        <div className="card">
          <div style={{ display: "flex", alignItems: "center", gap: ".5rem",
            flexWrap: "wrap" }}>
            <h4 style={{ margin: 0 }}>Year-end package</h4>
            <select value={taxYear} aria-label="tax year"
              onChange={(e) => setTaxYear(Number(e.target.value))}>
              {taxYears.map(y => <option key={y} value={y}>{y}</option>)}
            </select>
          </div>
          <p className="sub">
            P&amp;L, ledger with Schedule C lines, balance sheet, 1099 vendor
            totals and the mileage log — one zip for your accountant
            {isOwner(meQ) ? "." : ", downloaded by the owner."}
          </p>
          {/* the whole books as a file are the owner's to take: the door
              refuses a member or a viewer, so the link is not drawn for
              them. The year picker stays — it also drives the 1099 list */}
          {isOwner(meQ) && (() => {
            const pkg = `/api/business/entities/${entity.id}/package.zip` +
                        `?year=${taxYear}`;
            return (
              <a className="btn pri" href={pkg}
                 onClick={(e) => { e.preventDefault();
                   api.saveFile(pkg, `year-end-${taxYear}.zip`)
                     .catch((err) => toast(`Download failed: ${errText(err)}`)); }}>
                Download {taxYear} package</a>
            );
          })()}
        </div>
        <TaxSection entity={entity} readOnly={ro} />
        <VendorSection entityId={entity.id} year={taxYear} readOnly={ro} />
        <ComplianceSection entityId={entity.id} readOnly={ro} />
      </>}
      {tab === "transactions" && <ReviewQueue entity={entity} ro={ro} />}
      {tab === "log" && <MileageSection entityId={entity.id} readOnly={ro} />}
    </div>
  );
}

type PairingAsk = {
  movementId: string; txnId: string; state: "covers" | "repeats";
  text: string;
  /** the transfer's record is an earlier answer: "same" removes this row */
  keepsRecord?: boolean;
  /** repeats: the transfer's record the question names; another one there
   *  now refuses the answer */
  recordedId?: string | null };

/** One question about a movement recorded by hand and an owner transfer
 *  of the same amount: its words, and (for someone who may edit) the two
 *  answers. A pair that changed since the page loaded comes back 409 and
 *  the page reloads to show what it is now. */
function PairingQuestion({ entityId, ask, readOnly, onDone }:
  { entityId: string; ask: PairingAsk; readOnly: boolean;
    onDone: () => void }) {
  const [busy, run] = useBusy();
  const [yes, no] = bizPairingAnswers(ask.state, ask.keepsRecord);
  const answer = (a: "same" | "separate") => run(api.equityPairingAnswer(
    entityId, ask.movementId, { txn_id: ask.txnId, expect: ask.state,
                                answer: a,
                                recorded_id: ask.recordedId ?? null })
    .catch(toastErr).finally(onDone));
  return (
    <span style={{ display: "block", whiteSpace: "normal",
                   fontSize: ".85rem" }}>
      {ask.text}
      {!readOnly && <>{" "}
        <button disabled={busy} onClick={() => answer("same")}>{yes}</button>
        {" "}
        <button disabled={busy} onClick={() => answer("separate")}>{no}</button>
      </>}
    </span>
  );
}

const EQUITY_KINDS: [string, string][] = [
  ["contribution", "Capital contribution"],
  ["draw", "Owner's draw"],
  ["distribution", "Distribution"],
  ["reimbursement", "Reimbursement"],
];

function EquitySection({ entityId, readOnly }:
  { entityId: string; readOnly: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["equity", entityId],
    queryFn: () => api.entityEquity(entityId) });
  const [f, setF] = useState({ kind: "contribution", amount: "",
    date: localYmd(useHouseholdDay()), form: "", note: "" });
  // a movement changes the capital account, which the balance sheet
  // beside this section also carries
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["equity", entityId] });
    qc.invalidateQueries({ queryKey: ["entity", entityId] });
    qc.invalidateQueries({ queryKey: ["balancesheet", entityId] });
  };
  const [busy, run] = useBusy();
  // a saved movement that a nearby transfer of the same amount may be is
  // asked about at once, under the form
  const [justSaved, setJustSaved] = useState<PairingAsk | null>(null);
  const add = () => run(api.equityRecord(entityId, { kind: f.kind,
    amount: Number(f.amount), date: f.date, form: f.form || undefined,
    note: f.note || undefined }).then((m) => {
      setF({ ...f, amount: "", form: "", note: "" }); refresh();
      const p = m.pairing;
      setJustSaved(p && m.date ? { movementId: m.id, txnId: p.txn_id,
        state: p.state, text: bizPairingQuestion({ state: p.state,
          kind: m.kind, amount: m.amount, handDate: m.date,
          bankDate: p.date, recordedKind: p.recorded_kind }),
        keepsRecord: !!p.recorded_confirmed,
        recordedId: p.recorded_id ?? null } : null);
    }).catch(toastErr));
  const answered = () => {
    setJustSaved(null); refresh();
    qc.invalidateQueries({ queryKey: ["biz-txns", entityId] });
  };
  // one DELETE per click, and the row leaves the table as the server
  // agrees; a second click while the first is in flight would delete twice
  const [deleting, setDeleting] = useState<string | null>(null);
  const del = (id: string) => {
    setDeleting(id);
    api.equityDelete(entityId, id).then(() => {
      removeFromList<{ movements: EquityMovement[] }, EquityMovement>(
        qc, ["equity", entityId], "movements", (m) => m.id === id);
      refresh();
    }).catch(toastErr).finally(() => setDeleting(null));
  };
  const cap = q.data?.capital;
  // an owner transfer recorded as a contribution or a draw: one tap, the
  // server takes the row's own amount and date
  const [recording, setRecording] = useState<string | null>(null);
  const recordTransfer = (txnId: string) => {
    setRecording(txnId);
    api.bizOwnerTransfer(entityId, txnId).then(() => {
      refresh();
      qc.invalidateQueries({ queryKey: ["biz-txns", entityId] });
    }).catch((e) => { toastErr(e); refresh(); })
      .finally(() => setRecording(null));
  };
  const transfers = q.data?.owner_transfers ?? [];
  return (
    <>
      <h4 id="owner-equity" style={{ marginBottom: ".3rem" }}>Owner equity</h4>
      {q.data === undefined && q.isError && (
        <FailedLine q={q} what="the owner equity" />)}
      {cap && (
        <p className="mut" style={{ marginTop: 0, fontSize: ".9rem" }}>
          Capital account:{" "}
          <b className={cap.capital_balance < 0 ? "neg" : "pos"}>
            {money(cap.capital_balance)}</b>
          {" "}(contributions {money(cap.contributions)}
          {(cap.paid_personally ?? 0) > 0 &&
            <>, {money(cap.paid_personally ?? 0)} of it costs paid personally</>}
          {" "}+ retained earnings {money(cap.net_income)} − draws{" "}
          {money(cap.draws + cap.distributions)})
          {cap.reimbursements > 0 &&
            <> · reimbursements {money(cap.reimbursements)}</>}
          {cap.household_capital != null && cap.household_share_pct != null &&
            <> · your capital account ({cap.household_share_pct}% owner):{" "}
              <b className={cap.household_capital < 0 ? "neg" : "pos"}>
                {money(cap.household_capital)}</b></>}
          {bizQuestionsNote(cap.questions) &&
            <>{" "}<a href="#owner-questions">
              {bizQuestionsNote(cap.questions)}</a></>}
          {/* records the bank's withdrawal left out, which no question
              asks about: the server's sentence (none from an older one) */}
          {cap.withdrawn_note && <>{" · "}{cap.withdrawn_note}</>}
          {/* its retained earnings count loan payments whole */}
          {cap.principal_note && (
            <span style={{ display: "block", fontSize: ".82rem" }}>
              {cap.principal_note}</span>)}
        </p>
      )}
      {(q.data?.movements || []).length > 0 && (
        <table style={{ marginBottom: ".5rem" }}><tbody>
          {(q.data?.movements || []).map(m => (
            <tr key={m.id}>
              {/* a movement the capital figures leave out is greyed and
                  says why, in the server's words; its delete stays lit */}
              <td className="mut" style={{ whiteSpace: "nowrap",
                opacity: m.not_counted ? 0.55 : undefined }}>
                {m.date ? mmdd(m.date) : ""}</td>
              <td><span style={m.not_counted ? { opacity: 0.55 } : undefined}>
                {EQUITY_KINDS.find(([v]) => v === m.kind)?.[1] || m.kind}
                {m.form ? <span className="mut"> · {m.form}</span> : ""}</span>
                {m.not_counted &&
                  <div className="mut">{m.not_counted}</div>}
                {/* a transfer already recorded that this one repeats:
                    counted once, asked here */}
                {m.pairing?.state === "repeats" && m.date &&
                  <PairingQuestion entityId={entityId} readOnly={readOnly}
                    onDone={answered} ask={{ movementId: m.id,
                      txnId: m.pairing.txn_id, state: "repeats",
                    keepsRecord: !!m.pairing.recorded_confirmed,
                    recordedId: m.pairing.recorded_id ?? null,
                      text: bizPairingQuestion({ state: "repeats",
                        kind: m.kind, amount: m.amount, handDate: m.date,
                        bankDate: m.pairing.date,
                        recordedKind: m.pairing.recorded_kind }) }} />}</td>
              <td className="num"
                style={m.not_counted ? { opacity: 0.55 } : undefined}>
                {money(m.amount)}</td>
              <td style={{ width: "1%" }}>{!readOnly &&
                <button title="delete" aria-label="Delete this movement" disabled={deleting === m.id}
                  onClick={() => confirmThen(
                  "Delete this equity movement? It changes the capital-account balance.",
                  () => del(m.id))}>
                  ✕</button>}</td>
            </tr>
          ))}
        </tbody></table>
      )}
      {transfers.length > 0 && (
        <>
          <div id="owner-questions" className="sub"
               style={{ margin: ".3rem 0 .2rem" }}>
            Money you moved in or out — not business income or expenses</div>
          <table style={{ marginBottom: ".5rem" }}><tbody>
            {transfers.map((t) => (
              <tr key={t.txn_id}>
                <td className="mut" style={{ whiteSpace: "nowrap" }}>
                  {t.date ? mmdd(t.date) : ""}</td>
                <td>{t.payee}</td>
                <td className="num">{money(Math.abs(t.amount))}
                  <span className="mut"> {t.role === "owner_in" ? "in" : "out"}</span></td>
                <td style={{ whiteSpace: "nowrap" }}>
                  {/* a movement recorded by hand may be this transfer's
                      record (the server decides): never offered twice,
                      asked instead; an older server names no movement */}
                  {t.owner_recorded
                    ? <span className="mut">recorded as a {t.owner_recorded}</span>
                    : t.owner_covered?.movement_id
                    ? <PairingQuestion entityId={entityId} readOnly={readOnly}
                        onDone={answered} ask={{
                          movementId: t.owner_covered.movement_id,
                          txnId: t.txn_id, state: "covers",
                          text: bizPairingQuestion({ state: "covers",
                            kind: t.owner_covered.kind,
                            amount: t.owner_covered.amount ?? Math.abs(t.amount),
                            handDate: t.owner_covered.date,
                            bankDate: t.date }) }} />
                    : t.owner_covered
                    ? <span className="mut">
                        recorded as the {t.owner_covered.kind} of{" "}
                        {mmdd(t.owner_covered.date)}</span>
                    : !readOnly && (
                      <button disabled={recording === t.txn_id}
                              onClick={() => recordTransfer(t.txn_id)}>
                        Record as a {t.offer}</button>)}
                </td>
              </tr>
            ))}
          </tbody></table>
        </>
      )}
      {!readOnly && (
        <div style={{ display: "flex", gap: ".4rem", flexWrap: "wrap",
          alignItems: "center" }}>
          <select aria-label="Equity movement kind" value={f.kind}
            onChange={(e) => setF({ ...f, kind: e.target.value })}>
            {EQUITY_KINDS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
          <input aria-label="Amount" type="number" value={f.amount} placeholder="amount"
            style={{ maxWidth: "7rem" }}
            onChange={(e) => setF({ ...f, amount: e.target.value })} />
          <input aria-label="Date" type="date" value={f.date}
            onChange={(e) => setF({ ...f, date: e.target.value })} />
          <input aria-label="Form (Cash, ACH…)" value={f.form} placeholder="form (Cash, ACH…)"
            style={{ maxWidth: "9rem" }}
            onChange={(e) => setF({ ...f, form: e.target.value })} />
          <button disabled={busy || !f.amount} onClick={add}>record</button>
          {justSaved &&
            <PairingQuestion entityId={entityId} readOnly={readOnly}
              ask={justSaved} onDone={answered} />}
        </div>
      )}
    </>
  );
}

const BUCKETS: [string, string][] = [
  ["operating", "Operating"],
  ["organizational", "Organizational (§248)"],
  ["startup_195", "Start-up (§195)"],
];

// the line picker's "clear line" choice: no real Schedule C line has
// this value, so it cannot collide with one
const CLEAR_LINE = "__clear__";
const BOOKS_PAGE = 100;

/** The interest part of one loan payment, read off the lender's statement:
 *  only that much of the payment is a cost. Blank forgets it. The text
 *  goes to the server as typed, which reads and judges it. */
function InterestBox({ entityId, txn, onSaved }:
  { entityId: string; txn: BizTxn; onSaved: () => void }) {
  const stored = txn.interest_amount != null
    ? txn.interest_amount.toFixed(2) : "";
  const [v, setV] = useState(stored);
  const [busy, run] = useBusy();
  const changed = v.trim() !== stored;
  return (
    <form style={{ display: "flex", gap: ".3rem", alignItems: "center",
                   marginTop: 2, fontSize: ".82rem" }}
          onSubmit={(e) => {
            e.preventDefault();
            if (changed && !busy)
              run(api.bizClassify(entityId, txn.id,
                { bucket: txn.bucket ?? bizShownBucket(txn),
                  interest_amount: v.trim() })
                .then(onSaved).catch(toastErr));
          }}>
      <label className="mut">Interest{" "}
        <input inputMode="decimal" value={v} style={{ width: "5.5rem" }}
               aria-label={`Interest part of the payment to ${txn.payee}`}
               onChange={(e) => setV(e.target.value)} /></label>
      {changed && <button disabled={busy}>save</button>}
    </form>
  );
}

function BooksSection({ entityId, readOnly }:
  { entityId: string; readOnly: boolean }) {
  const qc = useQueryClient();
  const now = useHouseholdDay();
  const [year, setYear] = useState<number | undefined>(now.getFullYear());
  // 'all years' can be a whole account history: a dropdown per row for
  // every one of them would freeze the tab, so the list renders a page at
  // a time and the CSV carries the rest
  const [shown, setShown] = useState(BOOKS_PAGE);
  const pnl = useQuery({ queryKey: ["pnl", entityId, year ?? "all"],
    queryFn: () => api.entityPnl(entityId, year) });
  // the books as a file are the owner's to take: the door refuses a
  // member or a viewer, so the link is not drawn for them
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  // the same key the Overview and the review queue use, so a decision made
  // on either tab refreshes this list too — spelled differently it never
  // would
  const txns = useQuery({ queryKey: ["biz-txns", entityId, year ?? "all"],
    queryFn: () => api.bizTxns(entityId, year), enabled: year !== undefined });
  // 'all years' is fetched a page at a time: the whole history in one reply
  // is the slow part, not just rendering it. Still under the "biz-txns"
  // prefix so every invalidation above reaches it.
  const allTxns = useInfiniteQuery({
    queryKey: ["biz-txns", entityId, "all", "pages"],
    queryFn: ({ pageParam }) =>
      api.bizTxnsPage(entityId, pageParam, BOOKS_PAGE),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const got = pages.reduce((n, pg) => n + pg.transactions.length, 0);
      return typeof last.total === "number" && last.transactions.length > 0
        && got < last.total ? got : undefined;
    },
    enabled: year === undefined,
  });
  type BizPage = { transactions: BizTxn[]; total?: number };
  // offset paging over a list that changed between pages can skip a row;
  // a page whose total disagrees with the first page's says it did, so the
  // list starts over from the first page
  const pageTotals = (allTxns.data?.pages ?? []).map((pg) => pg.total);
  useEffect(() => {
    if (pageTotals.some((t) => t !== pageTotals[0]))
      qc.resetQueries({ queryKey: ["biz-txns", entityId, "all", "pages"] });
  }, [pageTotals.join(","), entityId, qc]);
  // rows that arrive while paging can shift a later page by one; a row is
  // listed once
  const loaded: BizTxn[] = year !== undefined
    ? (txns.data?.transactions || [])
    : (() => {
        const seen = new Set<string>();
        return (allTxns.data?.pages ?? []).flatMap((pg) => pg.transactions)
          .filter((t) => !seen.has(t.id) && !!seen.add(t.id));
      })();
  const total = year === undefined
    ? allTxns.data?.pages[0]?.total : undefined;
  const serverPaged = typeof total === "number";
  // a bucket set here takes the row out of the Schedule C review queue.
  // The row is already patched: refetching every loaded page of the 'all
  // years' list would cost a full-history read per page, so that list is
  // left as patched and only what derives from the bucket refreshes.
  const refresh = () => {
    costFiguresMoved(qc, entityId);
    qc.invalidateQueries({ queryKey: ["biz-txns", entityId],
      predicate: (q) => q.queryKey[3] !== "pages" });
  };
  // the select is bound to the cached row, so it snaps back to the old
  // bucket until the list refetches — write the choice into the row first;
  // a failure refetches the truth back
  const setBucket = (txnId: string, bucket: string) => {
    if (year === undefined)
      patchQueries<InfiniteData<BizPage>>(
        qc, ["biz-txns", entityId, "all", "pages"], (old) => ({
          ...old, pages: old.pages.map((pg) => ({
            ...pg, transactions: pg.transactions.map((t) => t.id === txnId
              ? { ...t, bucket, effective_bucket: bucket } : t) })) }));
    else
      patchList<{ transactions: BizTxn[] }, BizTxn>(
        qc, ["biz-txns", entityId, year], "transactions",
        (t) => t.id === txnId, { bucket, effective_bucket: bucket });
    api.bizClassify(entityId, txnId, { bucket }).then(refresh).catch((e) => {
      qc.invalidateQueries({ queryKey: ["biz-txns", entityId] });
      toastErr(e);
    });
  };
  // A loan payment's interest moves every figure its cost is in, and the
  // server words the row, so nothing is patched here: all of them are read
  // again, the paged list too.
  const interestSaved = () => {
    costFiguresMoved(qc, entityId);
    qc.invalidateQueries({ queryKey: ["biz-txns", entityId] });
  };
  // a row bucketed here with no line stays in Schedule C review; the
  // line is offered on the row too, from the same closed list (and the
  // same cache entry) the review queue reads. A row that has a line keeps
  // the picker, so a line saved by mistake can be changed or cleared.
  const lineEditable = (t: BizTxn) =>
    bizNeedsLine(t) || (t.amount > 0 && !!t.sched_c_line);
  const wantsLine = !readOnly && loaded.some(lineEditable);
  const lineList = useQuery({ queryKey: ["biz-suggestions", entityId],
    queryFn: () => api.bizSuggestions(entityId), enabled: wantsLine });
  // `line` null clears it: the body names the key, which the server reads
  // as "set this line", where leaving the key out keeps the stored one
  const setLine = (t: BizTxn, line: string | null) => {
    if (line === "" || !t.bucket || line === t.sched_c_line) return;
    const bucket = t.bucket;
    if (year === undefined)
      patchQueries<InfiniteData<BizPage>>(
        qc, ["biz-txns", entityId, "all", "pages"], (old) => ({
          ...old, pages: old.pages.map((pg) => ({
            ...pg, transactions: pg.transactions.map((x) => x.id === t.id
              ? { ...x, sched_c_line: line } : x) })) }));
    else
      patchList<{ transactions: BizTxn[] }, BizTxn>(
        qc, ["biz-txns", entityId, year], "transactions",
        (x) => x.id === t.id, { sched_c_line: line });
    // on a loan payment the line decides whether it is said to include
    // principal (a lease does not), which the other figures repeat
    api.bizClassify(entityId, t.id, { bucket, sched_c_line: line })
      .then(t.loan_payment ? interestSaved : refresh).catch((e) => {
        qc.invalidateQueries({ queryKey: ["biz-txns", entityId] });
        toastErr(e);
      });
  };
  const p = pnl.data;
  const listQ = year !== undefined ? txns : allTxns;
  // the costs only (books.row_roles): money the owner moved is listed
  // under Owner equity, and a card payment or a transfer between the
  // business's own accounts is no expense at all
  const expenses = loaded.filter(t => t.role === "cost" && t.amount > 0);
  // a server-paged list shows every expense it has loaded; otherwise (one
  // year, or a server that sent everything) the render is capped instead
  const visible = serverPaged ? expenses : expenses.slice(0, shown);
  const years = [now.getFullYear(), now.getFullYear() - 1,
                 now.getFullYear() - 2];
  const csv = `/api/business/entities/${entityId}/pnl.csv` +
    (year ? `?year=${year}` : "");
  return (
    <>
      <div style={{ display: "flex", alignItems: "center", gap: ".5rem",
        marginTop: ".6rem", flexWrap: "wrap" }}>
        <h4 style={{ margin: 0 }}>Books &amp; P&amp;L</h4>
        <select aria-label="Books year" value={year ?? ""} onChange={(e) => {
          setYear(e.target.value ? Number(e.target.value) : undefined);
          setShown(BOOKS_PAGE); }}>
          <option value="">all years</option>
          {years.map(y => <option key={y} value={y}>{y}</option>)}
        </select>
        {isOwner(meQ) && (
          <a className="btn" href={csv} style={{ marginLeft: "auto" }}
             onClick={(e) => { e.preventDefault();
               api.saveFile(csv, "pnl.csv")
                 .catch((err) => toast(`Download failed: ${errText(err)}`)); }}>
            download CSV</a>
        )}
      </div>
      {p && (
        <div className="mut" style={{ fontSize: ".9rem", margin: ".3rem 0" }}>
          <span>Revenue <b className="pos">{money(p.revenue)}</b></span>
          {"  −  "}
          <span>Operating <b>{money(p.operating_expenses)}</b></span>
          {"  =  "}
          <span>Net <b className={p.net_operating >= 0 ? "pos" : "bad"}>
            {money(p.net_operating)}</b></span>
          {(p.organizational > 0 || p.startup_195 > 0) && (
            <div style={{ marginTop: ".25rem" }}>
              {p.organizational > 0 && <>Organizational (§248){" "}
                {money(p.organizational)} · {money(
                  p.organizational_deduction.immediate)} deductible now. </>}
              {p.startup_195 > 0 && <>Start-up (§195) {money(p.startup_195)} ·{" "}
                {money(p.startup_deduction.immediate)} now,{" "}
                {money(p.startup_deduction.amortizable)} over 180 mo.</>}
              <div style={{ fontSize: ".82rem" }}>
                Estimates — confirm the tax treatment with your CPA.</div>
            </div>
          )}
          {/* loan payments counted whole, in the server's sentence */}
          {p.principal_note && (
            <div style={{ marginTop: ".25rem", fontSize: ".82rem" }}>
              {p.principal_note}</div>)}
        </div>
      )}
      {/* a failed P&L or list is said in place, never just left out */}
      {p === undefined && pnl.isError && (
        <FailedLine q={pnl} what="the profit and loss" />)}
      {listQ.data === undefined && listQ.isError && (
        <FailedLine q={listQ} what="the business transactions" />)}
      {/* a new business: one line rather than a header over nothing */}
      {listQ.isSuccess && loaded.length === 0 && (
        <EmptyState title={EMPTY_LINES.businessBooks} />)}
      {expenses.length > 0 && (
        <>
        <p className="mut" style={{ fontSize: ".82rem", margin: ".2rem 0" }}>
          Expenses only — classify each into a bucket. Revenue is summed into
          the figure above.</p>
        <table style={{ fontSize: ".9rem" }}><thead>
          <tr><th style={{ width: "1%" }}>Date</th><th>Payee</th>
            <th className="num" style={{ width: "1%" }}>Amount</th>
            <th style={{ width: "1%" }}>Bucket</th></tr>
        </thead><tbody>
          {visible.map(t => (
            <tr key={t.id}>
              <td className="mut" style={{ whiteSpace: "nowrap" }}>
                {t.date ? mmdd(t.date) : ""}</td>
              <td>{t.payee}{t.note && <div className="mut" style={{ fontSize: 11,
                fontStyle: "italic" }}>📝 {t.note}</div>}
                {bizLoanWords(t, (v) => money(v, true)) &&
                  <div className="mut" style={{ fontSize: ".82rem" }}>
                    {bizLoanWords(t, (v) => money(v, true))}</div>}
                {!readOnly && t.loan_payment &&
                  <InterestBox key={t.interest_amount ?? ""}
                    entityId={entityId} txn={t} onSaved={interestSaved} />}
              </td>
              <td className="num">{money(t.amount)}</td>
              <td>{readOnly ? bizShownBucket(t)
                  + (bizUnchosen(t) ? " (not chosen)" : "") : (
                <select aria-label={`Bucket for ${t.payee}`}
                  // a row nobody classified counts in its default bucket,
                  // which it names as not chosen: picking any bucket,
                  // the default too, classifies it
                  value={bizUnchosen(t) ? "" : bizShownBucket(t)}
                  onChange={(e) => setBucket(t.id, e.target.value)}>
                  {bizUnchosen(t) && <option value="" disabled>
                    {(BUCKETS.find(([v]) => v === bizShownBucket(t))?.[1]
                      ?? bizShownBucket(t))} (not chosen)</option>}
                  {BUCKETS.map(([v, l]) =>
                    <option key={v} value={v}>{l}</option>)}
                </select>)}
                {!readOnly && lineEditable(t) && (
                  <select aria-label={`Schedule C line for ${t.payee}`} value={t.sched_c_line ?? ""}
                          style={{ display: "block", marginTop: 2 }}
                          onChange={(e) => setLine(t,
                            e.target.value === CLEAR_LINE
                              ? null : e.target.value)}>
                    {!t.sched_c_line &&
                      <option value="">choose a line…</option>}
                    {(lineList.data?.lines || []).map((l) =>
                      <option key={l} value={l}>{l}</option>)}
                    {/* a stored line the list has not loaded yet still
                        shows as the selection */}
                    {t.sched_c_line && !(lineList.data?.lines || [])
                      .includes(t.sched_c_line) &&
                      <option value={t.sched_c_line}>{t.sched_c_line}</option>}
                    {t.sched_c_line &&
                      <option value={CLEAR_LINE}>clear line</option>}
                  </select>)}</td>
            </tr>
          ))}
        </tbody></table>
        {!serverPaged && expenses.length > shown && (
          <p className="sub">Showing {shown} of {expenses.length}{" "}
            <button className="btn" onClick={() => setShown(shown + BOOKS_PAGE)}>
              show more</button></p>
        )}
        </>
      )}
      {/* outside the table: a page of revenue alone lists no expense, and
          the next page must still be reachable. The count is transactions,
          revenue included — the table lists the expenses among them. */}
      {serverPaged && allTxns.hasNextPage && (
        <p className="sub">Showing the newest {loaded.length} of {total}{" "}
          transactions{" "}
          <button className="btn" disabled={allTxns.isFetchingNextPage}
                  onClick={() => allTxns.fetchNextPage()}>
            show more</button></p>
      )}
    </>
  );
}

// This year's paycheck series and the household's answer on each: the
// estimate counts a person's pay received so far only from a series said
// to be their job pay with Social Security withheld
// (specs/business-books.md, "This year's pay with Social Security
// withheld"). A series the bank tags as a pension, benefits or a refund
// shows "No" until answered otherwise. The question and its answers are
// the server's words. Phone twin: WithheldPay in
// mobile/src/app/business.tsx.
//
// The Income page's by-person view lists a chosen year's series through
// the same component: `year` rides the answer and `holders` prints who
// each role's answer means. That view is read again by the by-person
// refresh every answer ends with, so it asks for no refetch of its own.
type Series = NonNullable<EstimatedTax["paycheck_series"]>[number];
type SeriesAnswer = "primary" | "spouse" | "no" | "joint";
export function WithheldPay({ series, year, holders }: {
  series: Series[]; year?: number; holders?: boolean;
}) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  // grouped rows the person asked to see in full
  const [all, setAll] = useState<Record<string, boolean>>({});
  // what a grouped row's answer covers is exactly what it lists now
  const shownMembers = (p: Series) =>
    (p.descriptions ?? []).length === 0 ? undefined
      : all[p.key] ? p.members_all : p.members;
  // rows whose waiting checks are listed under the note: "Count them
  // too" shows them first, and only a press with them on screen covers
  // them
  const [waiting, setWaiting] = useState<Record<string, boolean>>({});
  const save = (p: Series, answer: SeriesAnswer,
                members = shownMembers(p)) => {
    setBusy(true);
    // refetched on a refusal too: a row whose pay folded into another
    // series since this tab loaded is gone from the list. A grouped row
    // names the members it lists: a check under a line not shown, or
    // that joined since, waits
    api.paycheckSeriesAnswer(p.key, answer, members, year).catch(toastErr)
      .finally(() => {
        qc.invalidateQueries({ queryKey: ["esttax"] });
        // whose pay a series is moves every by-person figure
        byPersonChanged(qc);
        setBusy(false);
      });
  };
  return (
    <>
      {series.map((p) => (
        <span key={p.key} style={{ display: "block", fontSize: ".82rem",
                                   marginTop: ".3rem" }}>
          {/* the server's question and answers, as sent: a series paid
              every week is asked whether ALL of it is one person's */}
          {p.question}
          <span style={{ display: "block" }}>
            <b>{p.name || "A payer"}</b>
            {/* the server's words for which employer a processor's
                series pays for, so two employers' rows tell apart */}
            {p.employer ? <> for {p.employer}</> : null}
            {p.account ? <> into {p.account}</> : null}
            {p.cadence ? <>, {p.cadence}</> : null}
            {p.typical != null ? <>, about {money(p.typical)}</> : null}
          </span>
          {/* a grouped row lists every description it holds, so the
              answer is for checks the person can see */}
          {(p.descriptions ?? []).length > 0
            ? <>
                {[...(p.descriptions ?? []),
                  ...(all[p.key] ? p.descriptions_rest ?? [] : [])
                ].map((d, i) => (
                  <span key={i} className="sub"
                        style={{ display: "block" }}>
                    {d.text} ({d.count === 1 ? "1 check"
                                             : `${d.count} checks`})</span>))}
                {all[p.key]
                  ? p.descriptions_hidden && (
                    <span className="sub" style={{ display: "block" }}>
                      {p.descriptions_hidden}</span>)
                  : p.descriptions_more && (
                    <span className="sub" style={{ display: "block" }}>
                      {p.descriptions_more}{" "}
                      {(p.descriptions_rest ?? []).length > 0 && (
                        <button className="btn" disabled={busy}
                                onClick={() => setAll(
                                  { ...all, [p.key]: true })}>
                          show all</button>)}</span>)}
              </>
            : p.description && (
              <span className="sub" style={{ display: "block" }}>
                {p.description}</span>)}
          <select aria-label={p.question || `Answer for ${p.name ?? "this pay"}`}
                  // the covered checks still count, so their answer shows
                  // and what waits is said beside it; a server without
                  // those words gets the picker as not answered, so
                  // choosing the answer again posts it and covers them
                  value={p.uncovered_note ? p.answer ?? ""
                         : p.uncovered ? "" : p.answer ?? p.suggested ?? ""}
                  disabled={busy}
                  onChange={(e) => save(p,
                    e.target.value as SeriesAnswer)}
                  style={{ fontSize: 12 }}>
            <option value="" disabled>Not answered</option>
            {(p.answers ?? []).map((a) =>
              <option key={a.value} value={a.value}>{a.label}</option>)}
          </select>
          {/* who a role's answer means today, in the server's words */}
          {holders && p.holders && p.answer === "primary" && (
            <span className="sub" style={{ display: "block" }}>
              Primary earner: {p.holders.primary}</span>)}
          {holders && p.holders && p.answer === "spouse" && (
            <span className="sub" style={{ display: "block" }}>
              Spouse: {p.holders.spouse}</span>)}
          {holders && p.problem === "two_people" && (
            <span className="sub" style={{ display: "block" }}>
              This looks like two people's pay — if it is, answer “two
              people's pay”.</span>)}
          {p.uncovered_note && p.answer && (
            <span style={{ display: "block" }}>
              {p.uncovered_note}{" "}
              {/* a server that names the waiting lines: the first press
                  lists them, the next covers them with what the row
                  shows (the same answer only adds); one that does not
                  gets the row's view posted again */}
              {(p.uncovered_members === undefined
                || p.uncovered_members.length > 0) && (
                <button className="btn" disabled={busy}
                        onClick={() => {
                          const extra = p.uncovered_members;
                          if (extra === undefined) save(p, p.answer!);
                          else if (!waiting[p.key])
                            setWaiting({ ...waiting, [p.key]: true });
                          else save(p, p.answer!, [...new Set(
                            [...(shownMembers(p) ?? []), ...extra])]);
                        }}>
                  {p.uncovered_action}</button>)}
              {waiting[p.key] && (p.uncovered_descriptions ?? []).map(
                (d, i) => (
                  <span key={i} className="sub"
                        style={{ display: "block" }}>
                    {d.text} ({d.count === 1 ? "1 check"
                                             : `${d.count} checks`})</span>))}
            </span>)}
        </span>
      ))}
    </>
  );
}

function TaxSection({ entity, readOnly }:
  { entity: Entity; readOnly: boolean }) {
  const qc = useQueryClient();
  const est = useQuery({ queryKey: ["esttax", entity.id],
    queryFn: () => api.estTax(entity.id) });
  const [rate, setRate] = useState(
    entity.income_tax_rate != null ? String(entity.income_tax_rate) : "");
  const [sqft, setSqft] = useState(
    entity.home_office_sqft != null ? String(entity.home_office_sqft) : "");
  // what the fields held when loaded: only a field typed into since is
  // sent, so saving the rate never puts back a size changed elsewhere
  const [loaded, setLoaded] = useState({ rate, sqft });
  const [busy, run] = useBusy();
  // the rate lives on the entity, which the summary serves — write the
  // saved entity into both caches so nothing reads the old rate back
  const save = () => {
    let patch: Record<string, number | null>;
    try {
      patch = numberFieldsPatch({
        income_tax_rate: { draft: rate, loaded: loaded.rate,
                           label: "tax rate", percent: true },
        home_office_sqft: { draft: sqft, loaded: loaded.sqft,
                            label: "home office size" } });
    } catch (e) { toastErr(e); return; }
    if (!Object.keys(patch).length) return;
    run(api.entityUpdate(entity.id, patch).then((saved) => {
      setLoaded({ rate, sqft });
      patchList<BusinessSummary, Entity>(qc, ["biz-summary"], "entities",
        (x) => x.id === entity.id,
        { income_tax_rate: saved.income_tax_rate,
          home_office_sqft: saved.home_office_sqft });
      qc.setQueryData<Entity>(["entity", entity.id], (old) =>
        old && { ...old, ...saved });
      qc.invalidateQueries({ queryKey: ["esttax", entity.id] });
      qc.invalidateQueries({ queryKey: ["biz-summary"] });
    }).catch(toastErr));
  };
  const e = est.data;
  // every tax of the line is $0 so far: said as "no tax", not "$0 → $0"
  const noTax = !!e && e.se_tax === 0 && !e.income_tax
    && e.total_estimated === 0;
  return (
    <>
      <h4 style={{ marginBottom: ".3rem" }}>Estimated taxes</h4>
      {e === undefined && est.isError && (
        <FailedLine q={est} what="the tax estimate" />)}
      {e && (
        <p className="mut" style={{ marginTop: 0, fontSize: ".9rem" }}>
          On {money(e.net_profit)} net
          {/* the standard mileage rate replaces the actual car costs the
              books already deducted, so those come back in first */}
          {(e.vehicle_expenses_added_back ?? 0) > 0 &&
            <> + {money(e.vehicle_expenses_added_back)} car costs</>}
          {e.mileage_deduction > 0 &&
            <> − {money(e.mileage_deduction)} mileage</>}
          {e.home_office_deduction > 0 &&
            <> − {money(e.home_office_deduction)} home office</>}
          {/* the server names what the deduction is: the §248
              organizational costs, the §195 start-up costs, or both */}
          {e.startup_deduction > 0 &&
            <> − {money(e.startup_deduction)} {e.startup_label}</>}
          {/* a loss is said as one: the sum is not "$0" */}
          {(e.profit_before_floor ?? 0) < 0 && e.taxable_profit === 0
            ? <>{" = "}a loss of {money(-(e.profit_before_floor ?? 0))}, so
                {" "}{money(0)} taxable ·{" "}</>
            : <>{" = "}{money(e.taxable_profit)} taxable ·{" "}</>}
          {/* an S-corp owes no SE tax: a bare $0 line would read as a bug,
              and so would "SE tax $0 → $0" */}
          {e.se_tax_applies === false
            ? <>no self-employment tax</>
            : noTax ? <>no tax</>
            : <>SE tax <b>{money(e.se_tax)}</b></>}
          {!noTax && e.income_tax != null &&
            <> + income tax <b>{money(e.income_tax)}</b></>}
          {/* the year in progress: the total is on profit so far, and the
              quarterly figure is a quarter of the projected year, so each
              is labelled for what it is or the sentence will not add up */}
          {e.annualized && e.annualized_total != null
            ? <>{noTax ? " " : <>{" → "}<b className="pos">
                  {money(e.total_estimated)}</b> </>}so far
                this year; {e.basis === "prior_year"
                  ? <>on last year's tax of </> : <>projected </>}
                <b>{money(e.annualized_total)}</b>{e.basis === "prior_year"
                  ? "" : " for the year"}, <b>{money(e.quarterly)}</b> per
                quarter.</>
            : noTax ? <> for the year.</>
            : <>{" → "}<b className="pos">{money(e.total_estimated)}</b>/yr,{" "}
                <b>{money(e.quarterly)}</b> per quarter.</>}
          {/* a loss is not "$0 taxable" with nothing said: whose return
              it lands on, in the server's words */}
          {e.loss_note && (
            <span style={{ display: "block", fontSize: ".82rem" }}>
              {e.loss_note}</span>)}
          {/* loan payments counted whole, in the server's sentence */}
          {e.principal_note && (
            <span style={{ display: "block", fontSize: ".82rem" }}>
              {e.principal_note}</span>)}
          {/* which W-2 wages the SE tax's Social Security part starts
              after, and whose business that assumes, in the server's
              words (an older server sends none) */}
          {e.ss_wages_note && (
            <span style={{ display: "block", fontSize: ".82rem" }}>
              {e.ss_wages_note}</span>)}
          {/* the year's wages cut by person, as the server words it */}
          {e.wages_by_person && (
            <span className="sub" style={{ display: "block" }}>
              Wages by person: {e.wages_by_person.text}</span>)}
          {/* this year's paycheck series and whether each is job pay
              with Social Security withheld (an older server sends none) */}
          {!readOnly && (e.paycheck_series ?? []).length > 0 &&
            <WithheldPay series={e.paycheck_series ?? []} />}
          <span style={{ display: "block", fontSize: ".82rem" }}>
            Estimate — set aside quarterly; confirm with your CPA.
            {/* the two car methods exclude each other; naming the one
                taken explains why the other figure is missing */}
            {e.vehicle_method === "standard_mileage" &&
              " Car costs: standard mileage."}
            {e.vehicle_method === "actual" &&
              ((e.mileage_logged ?? 0) > 0
                ? ` Car costs: actual costs, larger than ${money(e.mileage_logged ?? 0)} of logged mileage.`
                : " Car costs: actual costs.")}
            {e.se_tax_applies === false &&
              " An S-corp's Social Security and Medicare go through payroll."}
            {e.covers === "all_members" &&
              ` Covers every member of the business, not one member's share${
                bizHouseholdHint(e.household_unavailable)}.`}
            {e.covers === "household" && e.household &&
              ` Your ${e.household.ownership_pct}% share as ${e.household.member_name}; the business as a whole owes ${money(e.business_total ?? 0)}.`}
            {e.income_tax == null && " Set an income-tax rate below to include income tax."}
          </span>
        </p>
      )}
      {!readOnly && (
        <div style={{ display: "flex", gap: ".4rem", flexWrap: "wrap",
          alignItems: "center", fontSize: ".9rem" }}>
          <label className="mut">income-tax rate %
            <input inputMode="decimal" value={rate} style={{ width: "5rem" }}
              onChange={(ev) => setRate(ev.target.value)} /></label>
          <label className="mut">home-office sq ft
            <input inputMode="decimal" value={sqft} style={{ width: "5rem" }}
              onChange={(ev) => setSqft(ev.target.value)} /></label>
          <button onClick={save} disabled={busy}>save</button>
        </div>
      )}
    </>
  );
}


// IRS mileage rates are quoted in cents (72.5¢), and a year can carry two of
// them (2026 changed on Jul 1), so the summary names each rate that applied
// rather than a rounded blend that matches no trip.
const cents = (r: number) =>
  `${(r * 100).toFixed(1).replace(/\.0$/, "")}¢`;
function mileageRateLabel(s: { rate: number;
                               rates?: { rate: number; miles: number }[] }) {
  const rs = s.rates ?? [];
  if (rs.length > 1)
    return `(${rs.map((x) => `${x.miles} mi at ${cents(x.rate)}`).join(", ")})`;
  return `× ${cents(s.rate)}/mi`;
}

function MileageSection({ entityId, readOnly }:
  { entityId: string; readOnly: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["mileage", entityId],
    queryFn: () => api.mileageList(entityId) });
  const [f, setF] = useState({ date: localYmd(useHouseholdDay()),
    miles: "", purpose: "" });
  // the estimate deducts the miles, so it moves with every trip
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["mileage", entityId] });
    qc.invalidateQueries({ queryKey: ["esttax", entityId] });
  };
  const [busy, run] = useBusy();
  const add = () => {
    const miles = numberDraft(f.miles);
    if (miles == null) { toast("The miles are not a number"); return; }
    run(api.mileageAdd(entityId, { date: f.date, miles,
      purpose: f.purpose || undefined }).then(() => {
        setF({ ...f, miles: "", purpose: "" }); refresh();
      }).catch(toastErr));
  };
  // one DELETE per click; the trip leaves the list as the server agrees
  const [deleting, setDeleting] = useState<string | null>(null);
  const del = (id: string) => {
    setDeleting(id);
    api.mileageDelete(entityId, id).then(() => {
      removeFromList<{ trips: MileageTrip[] }, MileageTrip>(
        qc, ["mileage", entityId], "trips", (t) => t.id === id);
      refresh();
    }).catch(toastErr).finally(() => setDeleting(null));
  };
  const s = q.data?.summary;
  // every trip carries a delete, so every trip must be reachable: the
  // newest few by default, the whole log one tap away
  const [showAll, setShowAll] = useState(false);
  const allTrips = q.data?.trips || [];
  const trips = showAll ? allTrips : allTrips.slice(0, 6);
  return (
    <>
      <h4 style={{ marginBottom: ".3rem" }}>Mileage</h4>
      {q.data === undefined && q.isError && (
        <FailedLine q={q} what="the mileage log" />)}
      {s && <p className="mut" style={{ marginTop: 0, fontSize: ".9rem" }}>
        {s.miles} mi {mileageRateLabel(s)} ={" "}
        <b className="pos">{money(s.deduction)}</b> deduction
        {s.year ? ` (${s.year})` : ""}.</p>}
      {trips.map(t => (
        <div key={t.id} className="mut" style={{ fontSize: ".85rem",
          display: "flex", gap: ".5rem" }}>
          <span>{t.date ? mmdd(t.date) : ""}</span>
          <span>{t.miles} mi</span>
          <span style={{ flex: 1 }}>{t.purpose || ""}</span>
          {!readOnly && <button title="delete" aria-label="Delete this trip" disabled={deleting === t.id}
            onClick={() => confirmThen(
            "Delete this mileage trip?", () => del(t.id))}>✕
          </button>}
        </div>
      ))}
      {allTrips.length > 6 && (
        <div className="mut" style={{ fontSize: ".8rem" }}>
          {showAll ? `all ${allTrips.length} trips`
            : `the 6 most recent of ${allTrips.length} trips`}{" "}
          (the deduction total covers all of this year's).{" "}
          <button className="ghost" onClick={() => setShowAll(!showAll)}>
            {showAll ? "Show fewer" : `Show all (${allTrips.length})`}
          </button></div>
      )}
      {!readOnly && (
        <div style={{ display: "flex", gap: ".4rem", flexWrap: "wrap",
          marginTop: ".3rem" }}>
          <input aria-label="Trip date" type="date" value={f.date}
            onChange={(e) => setF({ ...f, date: e.target.value })} />
          <input aria-label="Miles" inputMode="decimal" value={f.miles} placeholder="miles"
            style={{ maxWidth: "6rem" }}
            onChange={(e) => setF({ ...f, miles: e.target.value })} />
          <input aria-label="Purpose" value={f.purpose} placeholder="purpose"
            style={{ maxWidth: "10rem" }}
            onChange={(e) => setF({ ...f, purpose: e.target.value })} />
          <button disabled={busy || !f.miles} onClick={add}>log trip</button>
        </div>
      )}
    </>
  );
}

function BalanceSheetSection({ entityId }: { entityId: string }) {
  const q = useQuery({ queryKey: ["balancesheet", entityId],
    queryFn: () => api.balanceSheet(entityId) });
  const b = q.data;
  if (!b)
    return !q.isError ? null : (
      <>
        <h4 style={{ marginBottom: ".3rem" }}>Balance sheet</h4>
        <FailedLine q={q} what="the balance sheet" />
      </>
    );
  const empty = b.assets.length === 0 && b.liabilities.length === 0;
  return (
    <>
      <h4 style={{ marginBottom: ".3rem" }}>Balance sheet</h4>
      {empty ? (
        <p className="mut" style={{ marginTop: 0, fontSize: ".9rem" }}>
          Assign a business bank or credit account above and its balances show
          up here as assets and liabilities.</p>
      ) : (
      <p className="mut" style={{ marginTop: 0, fontSize: ".9rem" }}>
        Assets <b>{money(b.total_assets)}</b> − Liabilities{" "}
        <b>{money(b.total_liabilities)}</b> = Net{" "}
        <b className={b.net >= 0 ? "pos" : "bad"}>{money(b.net)}</b>
        {"  ·  "}Capital account {money(b.capital_account)}
        {bizQuestionsNote(b.questions) &&
          <>{" "}<a href="#owner-equity">{bizQuestionsNote(b.questions)}</a></>}
        {b.household_capital != null && b.household_share_pct != null &&
          <>{"  ·  "}your capital account ({b.household_share_pct}% owner){" "}
            {money(b.household_capital)}</>}
        {/* the capital account's retained earnings count loan payments
            whole */}
        {b.principal_note && (
          <span style={{ display: "block", fontSize: ".82rem" }}>
            {b.principal_note}</span>)}
        {/* why capital and net differ, in the server's sentences */}
        {(b.reconcile ?? []).map((line) => (
          <span key={line} style={{ display: "block", fontSize: ".82rem" }}>
            {line}</span>))}
        <span style={{ display: "block", fontSize: ".82rem" }}>
          Snapshot from business account balances — not double-entry books.</span>
      </p>
      )}
    </>
  );
}

function VendorSection({ entityId, year, readOnly }:
  { entityId: string; year: number; readOnly: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["vendors", entityId, year],
    queryFn: () => api.vendorList(entityId, year) });
  // the checkbox is bound to the cached row, so it snaps back until the
  // list refetches — flip it first; the refetch settles needs_1099, and a
  // failure refetches the truth back
  // a toggle leaves the TIN out (the door keeps the one on file, read
  // under its own lock); only the TIN field sends one, "" clearing it
  // and the TIN field leaves the mark out the same way
  const mark = (v: Vendor, reportable: boolean | undefined,
                tin_last4?: string | null) => {
    const merchant = v.merchant;
    setTouched((t) => t.includes(merchant) ? t : [...t, merchant]);
    const body = { ...(reportable === undefined ? {} : { reportable }),
                   ...(tin_last4 === undefined ? {} : { tin_last4 }) };
    patchList<{ vendors: Vendor[] }, Vendor>(qc, ["vendors", entityId, year],
      "vendors", (x) => x.merchant === merchant, body);
    api.vendorMark(entityId, { merchant, ...body }).then(() =>
      qc.invalidateQueries({ queryKey: ["vendors", entityId] })).catch((e) => {
      qc.invalidateQueries({ queryKey: ["vendors", entityId] });
      toastErr(e);
    });
  };
  const [showAll, setShowAll] = useState(false);
  // a row changed this visit stays on screen, so unmarking a payee under
  // the line does not make it vanish under the pointer
  const [touched, setTouched] = useState<string[]>([]);
  const [tinDraft, setTinDraft] = useState<Record<string, string>>({});
  const all = q.data?.vendors || [];
  const line = q.data?.threshold;
  // every payee carries the contractor control, so every payee must be
  // reachable: by default each one paid at or over the 1099 line, plus any
  // already marked; the rest are one tap away
  const vendors = showAll || line == null ? all
    : all.filter((v) => v.paid >= line || v.reportable
                        || touched.includes(v.merchant));
  const hidden = all.length - vendors.length;
  const saveTin = (v: Vendor) => {
    const draft = tinDraft[v.merchant];
    if (draft == null || draft === (v.tin_last4 ?? "")) return;
    mark(v, undefined, draft || null);
  };
  return (
    <>
      <h4 style={{ marginBottom: ".3rem" }}>1099 contractors · {year}</h4>
      <p className="mut" style={{ marginTop: 0, fontSize: ".85rem" }}>
        Mark who's a contractor — those paid{" "}
        {q.data?.threshold != null ? `${money(q.data.threshold)}+` : "over the threshold"}{" "}
        in {year} need a 1099-NEC.
        {q.data !== undefined && all.length === 0
          && " No business payees yet — assign an account or "
          + "transactions to this entity first."}</p>
      {q.data === undefined && q.isError && (
        <FailedLine q={q} what="the 1099 payees" />)}
      <table style={{ fontSize: ".9rem" }}><tbody>
        {vendors.map(v => (
          <tr key={v.merchant}>
            <td>{v.merchant}</td>
            <td className="num">{money(v.paid)}
              {v.paid_by_card > 0 && (
                // card payments are reported by the processor on a 1099-K,
                // so they sit outside the 1099-NEC figure but are still money paid
                <span className="mut" style={{ fontSize: ".8rem" }}>
                  {" "}+{money(v.paid_by_card)} by card</span>)}</td>
            <td style={{ width: "1%", whiteSpace: "nowrap" }}>
              {v.needs_1099 && <span className="pill b">1099</span>}</td>
            <td style={{ width: "1%" }}>
              <label className="mut" style={{ fontSize: ".82rem" }}>
                <input type="checkbox" checked={v.reportable} disabled={readOnly}
                  onChange={(e) => mark(v, e.target.checked)} />{" "}
                contractor</label></td>
            <td style={{ width: "1%" }}>
              {v.reportable && (
                <input aria-label={`TIN last 4 for ${v.merchant}`}
                  placeholder="TIN last 4" inputMode="numeric"
                  style={{ width: "6.5rem" }} disabled={readOnly}
                  value={tinDraft[v.merchant] ?? v.tin_last4 ?? ""}
                  onChange={(e) => setTinDraft({ ...tinDraft,
                    // a pasted full TIN keeps its LAST four digits
                    [v.merchant]: e.target.value.replace(/\D/g, "").slice(-4) })}
                  onBlur={() => saveTin(v)}
                  onKeyDown={(e) => { if (e.key === "Enter") saveTin(v); }} />
              )}</td>
          </tr>
        ))}
      </tbody></table>
      {all.length > 0 && vendors.length === 0 && (
        <div className="mut" style={{ fontSize: ".85rem" }}>
          No payee is at the 1099 line yet.</div>
      )}
      {(hidden > 0 || (showAll && line != null)) && (
        <div className="mut" style={{ fontSize: ".8rem" }}>
          {hidden > 0 ? `${hidden} more paid under ${money(line!)} — `
            : `all ${all.length} payees — `}
          <button className="ghost" onClick={() => setShowAll(!showAll)}>
            {showAll ? "Show fewer" : `Show all (${all.length})`}</button>
        </div>
      )}
    </>
  );
}

function ComplianceSection({ entityId, readOnly }:
  { entityId: string; readOnly: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["compliance", entityId],
    queryFn: () => api.entityCompliance(entityId) });
  const [f, setF] = useState({ title: "", due_date: "", recurrence: "yearly" });
  const refresh = () =>
    qc.invalidateQueries({ queryKey: ["compliance", entityId] });
  const [busy, run] = useBusy();
  const add = () => run(api.complianceAdd(entityId, { title: f.title.trim(),
    due_date: f.due_date, recurrence: f.recurrence }).then(() => {
      setF({ title: "", due_date: "", recurrence: f.recurrence }); refresh();
    }).catch(toastErr));
  // one DELETE per click; the row leaves the calendar as the server agrees
  const [deleting, setDeleting] = useState<string | null>(null);
  const del = (id: string) => {
    setDeleting(id);
    api.complianceDelete(entityId, id).then(() => {
      removeFromList<{ obligations: Obligation[] }, Obligation>(
        qc, ["compliance", entityId], "obligations", (o) => o.id === id);
      refresh();
    }).catch(toastErr).finally(() => setDeleting(null));
  };
  const obls = q.data?.obligations || [];
  return (
    <>
      <div style={{ display: "flex", alignItems: "center", gap: ".5rem",
        marginTop: ".6rem" }}>
        <h4 style={{ margin: 0 }}>Compliance calendar</h4>
        {obls.length > 0 && <a className="btn"
          href={`/api/business/entities/${entityId}/compliance.ics`}
          style={{ marginLeft: "auto" }}>add to calendar (.ics)</a>}
      </div>
      {q.data === undefined
        ? (q.isError ? <FailedLine q={q} what="the filing deadlines" />
           : <p className="mut" style={{ marginTop: ".2rem" }}>Loading…</p>)
        : obls.length === 0
        ? <p className="mut" style={{ marginTop: ".2rem" }}>No obligations
          tracked{" "}— add a filing deadline below.</p>
        : (
        <table style={{ fontSize: ".9rem" }}><tbody>
          {obls.map((o, i) => (
            <tr key={o.id || i}>
              <td className="mut" style={{ whiteSpace: "nowrap" }}>
                {mmdd(o.due)}</td>
              {/* the server refuses anything but http/https on write; this
                  is the second half of the same guard, for rows written
                  before it existed */}
              <td>{/^https?:\/\//i.test(o.url ?? "")
                ? <a href={o.url!} target="_blank"
                rel="noopener noreferrer">{o.title}</a> : o.title}
                {o.fee === 0 ? <span className="mut"> · free</span>
                  : o.fee ? <span className="mut"> · {money(o.fee)}</span> : ""}
              </td>
              <td style={{ width: "1%" }}>{!readOnly && o.id &&
                <button title="remove" aria-label="Remove this deadline" disabled={deleting === o.id}
                  onClick={() => confirmThen(
                  `Remove "${o.title}" from the compliance calendar?`,
                  () => del(o.id!))}>✕</button>}</td>
            </tr>
          ))}
        </tbody></table>
      )}
      {!readOnly && (
        <div style={{ display: "flex", gap: ".4rem", flexWrap: "wrap",
          marginTop: ".3rem" }}>
          <input aria-label="Obligation (e.g. franchise tax)"
                 value={f.title} placeholder="obligation (e.g. franchise tax)"
            style={{ maxWidth: "16rem" }}
            onChange={(e) => setF({ ...f, title: e.target.value })} />
          <input aria-label="Due date" type="date" value={f.due_date}
            onChange={(e) => setF({ ...f, due_date: e.target.value })} />
          <select aria-label="Repeats" value={f.recurrence}
            onChange={(e) => setF({ ...f, recurrence: e.target.value })}>
            <option value="yearly">every year</option>
            <option value="once">one-time</option>
          </select>
          <button disabled={busy || !f.title.trim() || !f.due_date}
            onClick={add}>add</button>
        </div>
      )}
    </>
  );
}

/** A member's share or household mark moves the estimate and the
 *  household's share of the capital account, which the equity section and
 *  the balance sheet both show. */
function bizMembersChanged(qc: ReturnType<typeof useQueryClient>,
                           entityId: string) {
  for (const k of ["entity", "esttax", "equity", "balancesheet"])
    qc.invalidateQueries({ queryKey: [k, entityId] });
}

function AddMember({ entityId, onDone }:
  { entityId: string; onDone: () => void }) {
  const [name, setName] = useState("");
  const [pct, setPct] = useState("");
  const [manager, setManager] = useState(false);
  const [household, setHousehold] = useState(false);
  const [busy, run] = useBusy();
  const add = () => {
    // a share that is not a number would go out as no share at all
    const share = percentDraft(pct);
    if (share === undefined) { toast("The ownership share is not a number");
                               return; }
    run(api.entityAddMember(entityId, { member_name: name.trim(),
      ownership_pct: share ?? undefined, is_manager: manager,
      is_household: household }).then(() => {
        setName(""); setPct(""); setManager(false); setHousehold(false);
        onDone();
      }).catch(toastErr));
  };
  return (
    <div style={{ display: "flex", gap: ".4rem", marginTop: ".4rem",
      flexWrap: "wrap", alignItems: "center" }}>
      <input aria-label="Member name" value={name} onChange={(e) => setName(e.target.value)}
        placeholder="member name" style={{ maxWidth: "12rem" }} />
      <input aria-label="Ownership share %" value={pct} onChange={(e) => setPct(e.target.value)}
        placeholder="%" inputMode="decimal" style={{ maxWidth: "5rem" }} />
      <label className="mut" style={{ fontSize: ".9rem" }}>
        <input type="checkbox" checked={manager}
          onChange={(e) => setManager(e.target.checked)} /> manager</label>
      <label className="mut" title="the member this household is">
        <input type="checkbox" checked={household}
          onChange={(e) => setHousehold(e.target.checked)} /> this is us</label>
      <button disabled={busy || !name.trim()} onClick={add}>add member</button>
    </div>
  );
}

type Member = NonNullable<Entity["members"]>[number];

// the status a refused request carried ("404: {…}")
const errStatus = (e: unknown) => {
  const m = /^(\d{3}):/.exec(e instanceof Error ? e.message : "");
  return m ? Number(m[1]) : undefined;
};

// The ownership shares drive the multi-member estimate, so a typo or a
// partner who left has to be correctable without deleting the business.
// An older server has no edit or remove door; the first refusal that says
// so hides the controls instead of failing every click.
function MemberList({ entityId, members, editable }:
  { entityId: string; members: Member[]; editable: boolean }) {
  const qc = useQueryClient();
  const [missing, setMissing] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [f, setF] = useState({ name: "", pct: "", manager: false,
                               household: false });
  // what the fields held when the edit opened: only one changed is sent
  const [opened, setOpened] = useState(f);
  const [busy, run] = useBusy();
  const key = ["entity", entityId];
  const refused = (e: unknown) => {
    if (bizMemberDoorMissing(errStatus(e), errText(e))) {
      setMissing(true); setEditing(null);
      toast("This server can't edit members yet.");
      return;
    }
    // already gone elsewhere: the list catches up
    if (errStatus(e) === 404) qc.invalidateQueries({ queryKey: key });
    toastErr(e);
  };
  const start = (m: Member) => {
    setEditing(m.id);
    const now = { name: m.member_name,
                  pct: m.ownership_pct != null ? String(m.ownership_pct) : "",
                  manager: !!m.is_manager, household: !!m.is_household };
    setF(now); setOpened(now);
  };
  const save = (m: Member) => {
    let patch: ReturnType<typeof memberPatch>;
    try { patch = memberPatch(f, opened); }
    catch (e) { toastErr(e); return; }
    if (!Object.keys(patch).length) { setEditing(null); return; }
    run(api.entityUpdateMember(entityId, m.id, patch).then((saved) => {
        qc.setQueryData<Entity>(key, (old) => old && { ...old,
          members: (old.members ?? []).map((x) =>
            x.id === m.id ? { ...x, ...saved } : x) });
        setEditing(null);
        bizMembersChanged(qc, entityId);
      }).catch(refused));
  };
  const remove = (m: Member) => confirmThen(
    `Remove ${m.member_name} from this business? Their ownership share `
    + "comes out of the tax estimate.",
    () => run(api.entityRemoveMember(entityId, m.id).then(() => {
      qc.setQueryData<Entity>(key, (old) => old && { ...old,
        members: (old.members ?? []).filter((x) => x.id !== m.id) });
      bizMembersChanged(qc, entityId);
    }).catch(refused)));
  const controls = editable && !missing;
  return (
    <>
      {members.map((m) => editing === m.id ? (
        <div key={m.id} style={{ display: "flex", gap: ".4rem",
          flexWrap: "wrap", alignItems: "center", fontSize: ".9rem" }}>
          <input aria-label="Member name" value={f.name} onChange={(e) => setF({ ...f,
            name: e.target.value })} style={{ maxWidth: "12rem" }} />
          <input aria-label="Ownership share %" value={f.pct} onChange={(e) => setF({ ...f,
            pct: e.target.value })} placeholder="%" inputMode="decimal"
            style={{ maxWidth: "5rem" }} />
          <label className="mut">
            <input type="checkbox" checked={f.manager}
              onChange={(e) => setF({ ...f, manager: e.target.checked })} />{" "}
            manager</label>
          <label className="mut" title="the member this household is — the estimate and the capital account then also show this member's share">
            <input type="checkbox" checked={f.household}
              onChange={(e) => setF({ ...f, household: e.target.checked })} />{" "}
            this is us</label>
          <button disabled={busy} onClick={() => save(m)}>save</button>
          <button className="btn" disabled={busy}
            onClick={() => setEditing(null)}>cancel</button>
        </div>
      ) : (
        <div key={m.id} className="mut" style={{ fontSize: ".9rem" }}>
          {m.member_name}{m.ownership_pct != null
            ? ` — ${m.ownership_pct}%` : ""}{m.is_manager ? " · manager" : ""}
          {m.is_household ? " · us" : ""}
          {controls && <>{" "}
            <button className="btn" disabled={busy}
              onClick={() => start(m)}>edit</button>{" "}
            <button className="btn" disabled={busy}
              onClick={() => remove(m)}>remove</button></>}
        </div>
      ))}
    </>
  );
}

// Permanent destruction — the made-this-by-mistake case only; archiving is
// the normal way to remove a business. The typed exact name mirrors the
// account-erasure confirm, and the server enforces the same match, so this
// gate can't be skipped by a hand-rolled request. The copy states exactly
// what dies (per-table counts from the server) and what merely detaches.
function DeleteForeverCard({ entity, onDone, onCancel }:
  { entity: Entity; onDone: () => void; onCancel: () => void }) {
  const [name, setName] = useState("");
  const [busy, run] = useBusy();
  const impact = useQuery({ queryKey: ["entity-impact", entity.id],
    queryFn: () => api.entityDeleteImpact(entity.id) });
  const d = impact.data;
  const n = (x: number, w: string) => `${x} ${w}${x === 1 ? "" : "s"}`;
  const destroyed = d ? [
    n(d.destroyed.equity_movements, "equity movement"),
    n(d.destroyed.mileage_trips, "mileage trip"),
    n(d.destroyed.compliance_obligations, "compliance obligation"),
    n(d.destroyed.vendors_1099, "1099 vendor"),
    n(d.destroyed.members, "member"),
  ].join(", ") : "…";
  // Nobody deletes irreversibly on a placeholder. The whole feature is
  // "see what this destroys BEFORE you type the name", so a counts request
  // that is still in flight — or that failed — blocks the button instead
  // of quietly leaving a "…" in the sentence.
  const ready = impact.isSuccess;
  return (
    <div className="card" style={{ borderColor: "rgba(224,105,93,.45)" }}>
      <h4 style={{ color: "var(--red)", marginTop: 0 }}>
        Delete {entity.name} forever</h4>
      <p className="mut" style={{ marginTop: 0 }}>
        This permanently destroys the entity and its records — {destroyed}.
        {d ? ` ${n(d.detached.accounts, "account")} and
          ${n(d.detached.transactions, "transaction")} return to personal —
          no transaction is deleted.` : ""} There is no undo. If you might
        ever need these books again, archive instead: archiving keeps
        everything.</p>
      {impact.isError && (
        <p className="bad" style={{ marginTop: 0 }}>
          {failLine(impact.error, "what this would destroy", "web").text}{" "}
          Deleting is blocked until it loads.{" "}
          <button onClick={() => impact.refetch()}>try again</button></p>
      )}
      <label className="mut" style={{ display: "block",
                                      maxWidth: "22rem" }}>
        Type <b>{entity.name}</b> to confirm
        <input value={name} placeholder={entity.name}
               style={{ display: "block", width: "100%",
                        marginTop: ".2rem" }}
               onChange={(e) => setName(e.target.value)} /></label>
      <div style={{ display: "flex", gap: ".5rem", marginTop: ".7rem" }}>
        <button className="pri" style={{ background: "var(--danger)" }}
                disabled={busy || !ready || name !== entity.name}
                title={ready ? "" : "waiting for what this would destroy"}
                onClick={() => run(api.entityDeleteForever(entity.id, name)
                  .then(onDone).catch(toastErr))}>
          {busy ? "deleting…" : "Delete forever"}</button>
        <button onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function EntitiesSection({ tab }: { tab: BizTab }) {
  const qc = useQueryClient();
  const [sel, setSel] = useState<string | null>(null);
  // which entity has the delete-forever confirm open (archived list)
  const [nuking, setNuking] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  // a combined-view write in flight: two absolute writes racing (check,
  // then uncheck before the first returns) can land out of order, so the
  // checkbox waits for the one it sent
  const [combining, setCombining] = useState(false);
  // guided setup — what the empty state opens, instead of the flat
  // six-field form (which stays for adding a SECOND entity)
  const [wiz, setWiz] = useState(
    new URLSearchParams(window.location.search).get("wizard") === "1");
  // needed to tell whether guided setup is FINISHED (an entity with at
  // least one assigned account), or the prompt shows forever
  const acctsQ = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  const sum = useQuery({ queryKey: ["biz-summary"],
    queryFn: api.businessSummary });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["biz-summary"] });
    qc.invalidateQueries({ queryKey: ["accounts"] });
    qc.invalidateQueries({ queryKey: ["biz"] });
  };
  if (sum.isPending) return null;
  if (sum.isLoadingError)
    return <div className="card"><FailedLine q={sum} what="your businesses" /></div>;
  const s = sum.data;
  // an archived business is out of active use but never out of reach: it
  // keeps its books readable and restorable, so it lives in a collapsed
  // Archived list (the Bills pattern), not in the working switcher
  const actives = s.entities.filter(e => e.status === "active");
  const archived = s.entities.filter(e => e.status !== "active");
  const entity = s.entities.find(e => e.id === sel)
    || (actives.length === 1 ? actives[0] : null)
    || (s.entities.length === 1 ? s.entities[0] : null);

  return (
    <>
      {/* for the single-entity household — the overwhelming default
          — the hero IS the business: who it is, then its numbers, then the
          tabs. The management chrome (heading, add button, a permanent
          explainer paragraph, setup links) lives in Settings rather than
          above every tab, because setup is something you finish, not a place
          you work. That is this page's own doctrine, applied to its own
          furniture. */}
      {actives.length > 1 && (
        <SegmentedControl label="Business" style={{ marginBottom: ".5rem" }}
          value={entity?.id ?? null} onChange={setSel}
          options={actives.map(e => ({ value: e.id, label: e.name }))} />
      )}

      {adding && <AddEntity
        onDone={(id) => { setAdding(false); if (id) setSel(id); refresh(); }}
        onCancel={() => setAdding(false)} />}

      {s.entities.length === 0 && !adding && !wiz && (
        <div className="card" style={{ marginTop: 0 }}>
          <p className="sub" style={{ marginTop: 0 }}>No businesses yet — set
            one up and its money stays out of your personal budget, cash flow
            and net worth.</p>
          {/* creating an entity is an editor's act — mobile gates this the
              same way; a viewer got a wizard whose first write 403s */}
          {canEdit(meQ) && (
            <Link to="/business/setup"><button className="pri">
              Set up a business</button></Link>
          )}
        </div>
      )}
      {wiz && (
        /* keyed by the business picked, not by the one in hand: a run that
           creates its business must not restart when the list learns of it */
        <BusinessWizard key={sel ?? "first"}
          resume={entity ? { id: entity.id, name: entity.name,
                             business_start_date: entity.business_start_date }
                         : undefined}
          onDone={(id: string) => { setWiz(false); setSel(id); refresh(); }}
          onCancel={() => setWiz(false)} />
      )}

      {entity && !wiz && !(acctsQ.data?.accounts || [])
        .some((a) => a.entity_id === entity.id) && (
        <p className="sub" style={{ marginTop: ".6rem" }}>
          <Link to={`/business/setup?entity=${encodeURIComponent(entity.id)}`}>
            Continue guided setup</Link>{" "}
          — assign accounts and review start-up costs.
        </p>
      )}

      {/* keyed by the business: everything the page holds for one (an open
          form, a typed name, a draft) ends with the switch to another, and
          a save already sent finishes on the business it was made for */}
      {entity && <EntityDetail key={entity.id} entity={entity} tab={tab}
        combined={s.combined} combining={combining} onCombine={(v) => {
          if (combining) return;
          setCombining(true);
          // the checkbox is bound to the cached summary — flip it first
          // (a failure refetches the truth back). Combined view changes
          // what every money page shows, so those refetch too; the
          // summary and the worksheet merely confirm.
          patchQuery<BusinessSummary>(qc, ["biz-summary"], { combined: v });
          api.businessCombine(v).then(() => {
            refresh();
            // top holdings counts business accounts only in combined
            // view (refresh() above already covers the accounts)
            for (const k of ["today", "txns", "report", "lens-month",
                             "lens-year", "holdings"])
              qc.invalidateQueries({ queryKey: [k] });
          }).catch((e) => {
            qc.invalidateQueries({ queryKey: ["biz-summary"] });
            toastErr(e);
          }).finally(() => setCombining(false));
        }}
        onAdd={() => setAdding(true)}
        flaggedUnassigned={s.flagged_unassigned} onChange={refresh} />}

      {archived.length > 0 && (
        <details className="card disclosure" style={{ marginTop: "1rem" }}>
          <summary className="mut">
            Archived — {archived.length} business
            {archived.length > 1 ? "es" : ""} (records kept)
          </summary>
          <table style={{ marginTop: ".5rem" }}><tbody>
            {archived.map(e => (
              <tr key={e.id}>
                <td>{e.name} <span className="mut">
                  {structLabel(e.structure)}
                  {e.archived_at
                    ? ` · archived ${mmdd(e.archived_at)}` : ""}</span></td>
                <td style={{ width: "1%", whiteSpace: "nowrap" }}>
                  <button onClick={() => setSel(e.id)}>view</button>{" "}
                  {canEdit(meQ) && (
                    <button onClick={() => api.entityRestore(e.id)
                      .then(() => { setSel(e.id); refresh(); })
                      .catch(toastErr)}>restore</button>
                  )}{" "}
                  {/* delete forever is owner-only — it irreversibly
                      destroys the entity's tax records; the server gates it
                      with _owner_only, so a member never sees the control */}
                  {isOwner(meQ) && (
                    <button title="permanent — asks for the exact name"
                      onClick={() => setNuking(
                        nuking === e.id ? null : e.id)}>
                      delete forever…</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody></table>
          {nuking && isOwner(meQ) && archived.some(e => e.id === nuking) && (
            <DeleteForeverCard key={nuking}
              entity={archived.find(e => e.id === nuking)!}
              onDone={() => {
                // only its own card and view: another may be open by now
                setNuking((n) => n === nuking ? null : n);
                setSel((x) => x === nuking ? null : x); refresh();
                // its accounts return to personal, and top holdings with them
                qc.invalidateQueries({ queryKey: ["holdings"] }); }}
              onCancel={() => setNuking(null)} />
          )}
        </details>
      )}
    </>
  );
}


// tagged receipt line items → the itemized expense report
function ExpenseReportCard() {
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  const now = useHouseholdDay();
  const [tag, setTag] = useState("business");
  const [y, setY] = useState(now.getFullYear());
  const [m, setM] = useState(now.getMonth() + 1);
  const q = useQuery({
    queryKey: ["receipt-report", tag, y, m],
    queryFn: () => api.receiptReport(tag, y, m),
  });
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Itemized expenses (receipt line items)</h2>
      <p className="mut">Line items tagged on receipts (🧾 on any
        transaction). Tag lines “business” and this becomes the itemized
        Schedule-C companion to the transaction-level list above.</p>
      <div style={{ display: "flex", gap: ".5rem", alignItems: "center",
                    flexWrap: "wrap" }}>
        <input aria-label="Tag" value={tag} onChange={(e) => setTag(e.target.value)}
          style={{ width: "9rem" }} placeholder="tag" />
        <input aria-label="Year" type="number" value={y} style={{ width: "6rem" }}
          onChange={(e) => setY(Number(e.target.value))} />
        <select aria-label="Month" value={m} onChange={(e) => setM(Number(e.target.value))}>
          {Array.from({ length: 12 }, (_, i) => (
            <option key={i + 1} value={i + 1}>{i + 1}</option>))}
        </select>
        {/* the expense file is a download of the books: the door refuses a
            member or a viewer, so neither gets the button */}
        {isOwner(meQ) && (
        <a className="btn"
           href={`/api/receipts/report?tag=${encodeURIComponent(tag)}&y=${y}&m=${m}&format=csv`}>
          download CSV</a>
        )}
      </div>
      {q.data && (
        q.data.count === 0
          ? <p className="mut" style={{ marginBottom: 0 }}>No “{tag}” line
              items in {m}/{y}.</p>
          : <>
              <table style={{ fontSize: 13, marginTop: ".6rem" }}>
                <thead><tr><th>Date</th><th>Payee</th><th>Item</th>
                  <th className="num">Amount</th>
                    <th><span className="sr-only">Actions</span></th></tr></thead>
                <tbody>
                  {q.data.rows.map((r, i) => (
                    <tr key={i}>
                      <td>{mmdd(r.date)}</td><td>{r.payee}</td>
                      <td>{r.description}
                        {/* the server's words when the line may be
                            counted twice (specs/receipts.md) */}
                        {r.note && (
                          <span className="mut" style={{ fontSize: 12 }}>
                            {" "}· {r.note}</span>)}</td>
                      <td className="num">${r.amount.toFixed(2)}</td>
                      <td><a href={`/api/receipts/${r.receipt_id}/image`}
                             target="_blank" rel="noreferrer">receipt</a></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p style={{ marginBottom: 0 }}><b>Total:
                ${q.data.total.toFixed(2)}</b> across {q.data.count} items</p>
              {q.data.note && (
                <p className="mut" style={{ fontSize: 12, marginBottom: 0 }}>
                  {q.data.note}</p>)}
            </>
      )}
    </div>
  );
}

// The owner's one line pointing at Doctor's Unlinked capital list: the
// list is the household's own records, so it is reachable on hosted too,
// where the rest of Doctor is not. Same query key as the list, so a Remove
// there brings the count down here.
function UnlinkedCapitalNotice({ owner }: { owner: boolean }) {
  const q = useQuery({ queryKey: ["doctor-unlinked"],
    queryFn: () => req<{ movements: { id: string }[] }>(
      "/api/doctor/unlinked-movements"),
    enabled: owner });
  const n = q.data?.movements.length ?? 0;
  if (!owner || !n) return null;
  return (
    <p className="sub" style={{ margin: "0 0 .6rem" }}>
      {n === 1
        ? "1 capital contribution or reimbursement lost the charge it was recorded for and still counts"
        : `${n} capital contributions or reimbursements lost the charges they were recorded for and still count`}
      {" — "}<Link to="/doctor">review unlinked capital</Link>
    </p>
  );
}

export default function Business() {
  const qc = useQueryClient();
  const [receiptFor, setReceiptFor] = useState<string | null>(null);
  const [noteFor, setNoteFor] = useState<string | null>(null);
  const [year, setYear] = useState<number | undefined>(undefined);
  // the server caps /api/business at 500 rows by default (1000 max) while
  // `count` spans the whole scope — the worksheet must say so and offer
  // the rest rather than silently dropping the oldest rows
  const [limit, setLimit] = useState(500);
  // in the URL so a tab is linkable and survives a reload
  const [sp, setSp] = useSearchParams();
  const tab = (BIZ_TAB_KEYS.includes(sp.get("tab") as BizTab)
               ? sp.get("tab") : "overview") as BizTab;
  const setTab = (v: BizTab) => {
    if (v === "overview") sp.delete("tab"); else sp.set("tab", v);
    setSp(sp, { replace: true });
  };
  const q = useQuery({
    queryKey: ["biz", year ?? "all", limit],
    queryFn: () => api.bizList(year, limit),
  });
  // Unflagging is an editing write — viewers keep the worksheet view
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const mayEdit = canEdit(me);
  // one request per click, and the row leaves the worksheet as the server
  // agrees — the list is up to a thousand rows, and waiting for it to
  // refetch leaves the unflagged row sitting there with a live button
  // every row an unflag is in flight for, not only the last one clicked:
  // a row whose request is out stays disabled, so it cannot be sent twice
  const [unflagging, setUnflagging] = useState<ReadonlySet<string>>(
    () => new Set());
  const markUnflagging = (id: string, on: boolean) =>
    setUnflagging((s) => {
      const next = new Set(s);
      if (on) next.add(id); else next.delete(id);
      return next;
    });
  const unflag = (id: string) => {
    markUnflagging(id, true);
    api.bizFlag(id, false).then(() => {
      qc.setQueryData<BizData>(["biz", year ?? "all", limit], (old) => {
        const gone = old?.rows.find((r) => r.id === id);
        return old && gone ? bizViewWithout(old, year ?? "all", gone) : old;
      });
      qc.invalidateQueries({ queryKey: ["biz"] });
      qc.invalidateQueries({ queryKey: ["txns"] });
      // the flag keeps the row out of personal spend, so the verdict moves
      qc.invalidateQueries({ queryKey: ["today"] });
    }).catch((e) => toast(`Unflag failed: ${errText(e)}`))
      .finally(() => markUnflagging(id, false));
  };

  // No entitlement check here: the page's own "No businesses yet" empty
  // state below is what a tenant without one sees, and it points at the
  // wizard.

  if (q.isPending)
    return <div className="centered"><span className="mut">loading…</span></div>;
  if (q.isLoadingError)
    return <div className="card">
      <FailedLine q={q} what="the business transactions" /></div>;

  const d = q.data;
  const exportHref = "/api/business/export.csv" + (year ? `?year=${year}` : "");

  return (
    <>
      <h1>Business</h1>
      <UnlinkedCapitalNotice owner={isOwner(me)} />
      <BizNav tab={tab} onTab={setTab} />
      <EntitiesSection tab={tab} />
      {tab === "transactions" && <div className="card" style={{ marginTop: "1rem" }}>
        <div style={{ display: "flex", gap: ".8rem", alignItems: "baseline", flexWrap: "wrap" }}>
          <h2 style={{ margin: 0 }}>Flagged on personal cards</h2>
          <span className="sub">the biz tag from Transactions — separate from
            the entity's own books; import them to merge</span>
          <select aria-label="Year"
                  style={{ marginLeft: "auto" }} value={year ?? ""} onChange={(e) =>
            setYear(e.target.value ? Number(e.target.value) : undefined)}>
            <option value="">all years</option>
            {d.years.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
          {/* owner-only door: a member or a viewer is not shown it */}
          {isOwner(me) && (
            <a className="btn" href={exportHref}
               onClick={(e) => { e.preventDefault();
                 api.saveFile(exportHref, "business.csv")
                   .catch((err) => toast(`Download failed: ${errText(err)}`)); }}>
              download CSV</a>
          )}
          <Link className="btn" to="/transactions">‹ transactions</Link>
        </div>
        <div style={{ marginTop: ".6rem", fontSize: "1.15rem" }}>
          <b>{money(d.total)}</b>
          <span className="mut"> across {d.count} transaction{d.count === 1 ? "" : "s"}
            {year ? ` in ${year}` : ""}</span>
        </div>
        {d.rows.length === 0 && (
          <p className="sub" style={{ marginBottom: 0 }}>Nothing flagged
            {year ? ` in ${year}` : ""} — hit the <b>biz</b> button on any row
            of the Transactions page.</p>
        )}
        {d.rows.length > 0 && (
          // txn-table + per-td c-* classes let index.css restack
          // each row into a two-line card grid at <=620px, matching the main
          // Transactions ledger — desktop rendering unchanged
          <table className="txn-table" style={{ marginTop: ".5rem" }}>
            <thead>
              <tr><th style={{ width: "1%", whiteSpace: "nowrap" }}>Date</th>
                  <th className="num" style={{ width: "1%" }}>Amount</th>
                  <th>Merchant</th><th>Category</th>
                  <th className="hide-m">Account</th>
                  <th style={{ width: "1%" }}><span className="sr-only">Actions</span></th></tr>
            </thead>
            <tbody>
              {d.rows.flatMap((r) => {
                const row = (
                <tr key={r.id}>
                  <td className="mut c-date" style={{ whiteSpace: "nowrap" }}>{mmdd(r.date)}</td>
                  {/* Schedule C worksheet framing: expenses positive, refunds
                      negative (net against the total) — same sign as the CSV */}
                  <td className={`num c-amt ${r.amount < 0 ? "pos" : ""}`}
                      style={{ whiteSpace: "nowrap" }}>{money(r.amount)}</td>
                  <td className="c-merch">{r.payee}
                    {r.pending ? <span className="pill m" style={{ marginLeft: 6 }}>pend</span> : null}
                    {r.note && noteFor !== r.id ? <div className="mut" style={{ fontSize: 11,
                      fontStyle: "italic", whiteSpace: "normal" }}>📝 {r.note}</div> : null}</td>
                  <td className="mut c-cat" style={{ whiteSpace: "nowrap" }}>
                    {catLabel(r.category || "")}</td>
                  <td className="mut hide-m c-acct" style={{ whiteSpace: "nowrap", maxWidth: "15rem",
                      overflow: "hidden", textOverflow: "ellipsis" }}>{r.account ?? ""}</td>
                  <td className="c-clip" style={{ whiteSpace: "nowrap" }}>
                    {/* free-text note — owners edit, filled 📝 = a note exists */}
                    {mayEdit && (
                    <button className="clip-btn" aria-label="add or edit a note"
                            title={r.note ? `note: ${r.note}` : "add a note"}
                            style={{ opacity: r.note ? 1 : 0.3,
                                     color: r.note ? "var(--blue)" : undefined }}
                            onClick={() => setNoteFor(
                              noteFor === r.id ? null : r.id)}>
                      📝</button>
                    )}{" "}
                    <button className="clip-btn" title="receipts — attach or view"
                            aria-label="Receipts"
                            style={receiptFor === r.id
                              ? {} : { opacity: 0.6 }}
                            onClick={() => setReceiptFor(
                              receiptFor === r.id ? null : r.id)}>
                      📎</button>{" "}
                    {mayEdit && (
                    <button title="remove the business flag"
                            disabled={unflagging.has(r.id)}
                            onClick={() => unflag(r.id)}>
                      unflag</button>
                    )}
                  </td>
                </tr>
                );
                const extras = [];
                // tr-expand: opts the row OUT of the mobile card grid so the
                // editor / receipt panel spans full width on phones
                if (mayEdit && noteFor === r.id)
                  extras.push(
                    <tr className="tr-expand" key={r.id + "-note"}>
                      <td className="c-expand" colSpan={6}>
                        <NoteEditor txnId={r.id} initial={r.note || ""}
                          onDone={(note) => { setNoteFor(null);
                            // a note moves no money: the saved text goes
                            // onto the cached row instead of refetching
                            // the whole worksheet (cancel hands back no
                            // note and patches nothing); the ledger's
                            // copy of the row is only marked stale
                            if (note !== undefined)
                              qc.setQueryData<BizData>(
                                ["biz", year ?? "all", limit], (old) =>
                                  old && { ...old, rows: old.rows.map((x) =>
                                    x.id === r.id ? { ...x, note } : x) });
                            qc.invalidateQueries({ queryKey: ["txns"] }); }} />
                      </td></tr>);
                if (receiptFor === r.id)
                  extras.push(
                    <tr className="tr-expand" key={r.id + "-rcpt"}>
                      <td className="c-expand" colSpan={6}>
                        <ReceiptPanel txnId={r.id} /></td></tr>);
                return [row, ...extras];
              })}
            </tbody>
          </table>
        )}
        {d.count > d.rows.length && (
          limit < 1000
            ? <button className="btn" style={{ marginTop: ".5rem" }}
                onClick={() => setLimit(1000)}>
                show more ({d.rows.length} of {d.count})
              </button>
            : <p className="sub" style={{ marginTop: ".5rem", marginBottom: 0 }}>
                Showing the newest {d.rows.length} of {d.count}
                {isOwner(me) ? " — the CSV download lists the whole worksheet." : "."}
              </p>
        )}
      </div>}
      {tab === "log" && <ExpenseReportCard />}
    </>
  );
}
