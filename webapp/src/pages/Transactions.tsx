// Transactions: month browse, universal
// search with account/category/date-range filters, result summary line,
// pagination (100/page), merchant → recurring-history links, inline
// recategorize + biz toggle.
import { useQuery } from "@tanstack/react-query";
import { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import TxnTable from "../components/TxnTable";
import { api, mmdd, money as money$, catLabel, errText, toast } from "../api/client";
import { RANGES, RANGE_LABEL } from "../components/RangePicker";
import { SnapReceiptButton, WaitingBadge } from "../components/WaitingReceipts";
import { canEdit, isOwner } from "../role";
import { EMPTY_LINES, accountLabel, figureGreyed, householdDay, knownOr,
         listedSpendWord, UNKNOWN_FIGURE } from "../moneymath";
import { FailedLine, NoAccountsLine, StaleLine, useNoAccounts }
  from "../components/Loaded";
import EmptyState from "../components/EmptyState";
import SegmentedControl from "../components/SegmentedControl";
const money = (v: number | null | undefined) => money$(v, true);  // cents on transaction/recurring surfaces


const PER_PAGE = 100;

// A link can carry any y/m at all; a month the server would refuse opens on
// the current one instead (the mobile twin is routeInt in mobile/src/lib/pure.ts).
function linkInt(v: string | null, lo: number, hi: number, dflt: number) {
  if (v === null || !/^\s*-?\d+\s*$/.test(v)) return dflt;
  const n = Number(v);
  return n >= lo && n <= hi ? n : dflt;
}


export default function Transactions() {
  // "this month" is the household's (/api/me timezone), the month the
  // server's ledger and verdicts count in — not the device's
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const now = householdDay(new Date(), me.data?.timezone);
  const [sp] = useSearchParams();         // /transactions?… deep links
  // honor the full query the /transactions→/app redirect forwards
  // (q, cat, y, m, date range) — not just acct
  const [y, setY] = useState(
    linkInt(sp.get("y"), 1900, 2100, now.getFullYear()));
  const [m, setM] = useState(linkInt(sp.get("m"), 1, 12, now.getMonth() + 1));
  const [q, setQ] = useState(sp.get("q") ?? "");     // text box
  const [live, setLive] = useState(sp.get("q") ?? "");  // submitted search
  const [acct, setAcct] = useState(sp.get("acct") ?? "");
  const [cat, setCat] = useState(sp.get("cat") ?? "");
  // A verdict BUCKET — Food, Everything else, a custom bucket — is a
  // grouping of the month the ledger stores on no transaction (Food counts
  // food-override rows of merchants filed elsewhere; a custom bucket is a
  // plan label), so the server lists it by name instead of by category.
  // It only ever arrives as a deep link from a plan label.
  const [bucket, setBucket] = useState(sp.get("bucket") ?? "");
  // the day a past Today page was read on: its bucket's rows stop there
  const [asOf, setAsOf] = useState(sp.get("as_of") ?? "");
  // a lens category label's link: the rows that label summed (personal
  // spend, reimbursements netted), not every row filed under the category
  const [counted, setCounted] = useState(sp.get("counted") === "1");
  // a Spending figure's link: the rows that figure summed over one range
  // (`spend`), for a category (`cat`), a merchant, or the whole window,
  // on its current or previous side — the server's own row set
  const [spend, setSpend] = useState(sp.get("spend") ?? "");
  const [merchant, setMerchant] = useState(sp.get("merchant") ?? "");
  const [side, setSide] = useState(sp.get("side") ?? "");
  // whether the view is one MONTH's slice. A bucket always is; a category
  // deep-linked with y&m is that month's category. A category picked in
  // the toolbar is not — it searches all history, as it always has — so
  // this can't be derived from `cat` alone.
  const [monthScope, setMonthScope] = useState(
    !!((sp.get("bucket") && sp.get("m"))
       || (sp.get("cat") && sp.get("y") && sp.get("m"))));
  // a YEAR's bucket — the year lens's money map label: `y` with no `m`,
  // the bucket over the year's budgeted months as one listing
  const [yearScope, setYearScope] = useState(
    !!(sp.get("bucket") && sp.get("y") && !sp.get("m")));
  const [df, setDf] = useState(sp.get("date_from") ?? "");
  const [dt_, setDt] = useState(sp.get("date_to") ?? "");
  // reimbursement quick filter: linked pairs + awaiting
  // flags only — works in both the month view and searches
  const [reimbF, setReimbF] = useState(sp.get("reimb") === "1");
  const [ownerF, setOwnerF] = useState(sp.get("owner") ?? "");
  // whose the charge is: a person's id or "shared" (month view, like the
  // owner lens it replaces once the household lists its people)
  const [personF, setPersonF] = useState(sp.get("person") ?? "");
  // whose money the list shows: household + business (default — business
  // rows carry a named pill), household only, or business only. Business
  // rows never count toward the figures either way; this only decides
  // whether they are LISTED.
  const [scopeF, setScopeF] = useState(sp.get("scope") ?? "");
  // how it was paid (Plaid's payment channel) and checks only — both are
  // searches server-side, like a category or an account
  const [channelF, setChannelF] = useState(sp.get("channel") ?? "");
  const [checksF, setChecksF] = useState(sp.get("checks") === "1");
  const [page, setPage] = useState(1);
  // The three controls people touch constantly stay in the toolbar row;
  // date range, owner and the reimbursement
  // lens live behind "more", which opens automatically when a deep link
  // arrives with one of them already set — otherwise the page would hide the
  // filter that is shaping what you are looking at.
  const [more, setMore] = useState(
    !!(sp.get("date_from") || sp.get("date_to") || sp.get("owner")
       || sp.get("person") || sp.get("scope") || sp.get("channel") || sp.get("checks")
       || sp.get("reimb") === "1"));
  // month view renders a slice until asked for the rest: a few hundred
  // rows mounted in one pass is this page's own main-thread stall, and the
  // layout simply stops inviting it.
  const MONTH_CHUNK = 60;
  const [shown, setShown] = useState(MONTH_CHUNK);
  // "show all" on a big month mounts a few thousand table cells; grown a
  // chunk at a time — each next chunk waiting for the previous one's rows
  // to actually reach the table — every commit stays near the frame budget
  // instead of landing as one long blocking task
  const [shownTarget, setShownTarget] = useState<number | null>(null);

  // The toolbar's own filters search ALL history. Reaching for one
  // therefore leaves a bucket or a month's category behind rather than
  // silently narrowing the new filter to the month that was on screen —
  // and a bucket listing ignores the toolbar entirely, so a search typed
  // inside one would otherwise look broken.
  const leaveScope = () => {
    setBucket(""); setAsOf(""); setCounted(false); setMonthScope(false);
    setYearScope(false); setSpend(""); setMerchant(""); setSide("");
  };

  // A deep link arriving while this page is already open RETARGETS it:
  // every filter a link can carry is read from the URL and the ones it
  // omits are cleared. Without this the state initialisers above only run
  // on mount, so a second tap — another category label, another month's
  // bucket — would inherit the filter the first one left behind and list
  // the wrong rows under the right heading.
  const spKey = sp.toString();
  useEffect(() => {
    const n = householdDay(new Date(), me.data?.timezone);
    setY(linkInt(sp.get("y"), 1900, 2100, n.getFullYear()));
    setM(linkInt(sp.get("m"), 1, 12, n.getMonth() + 1));
    setQ(sp.get("q") ?? ""); setLive(sp.get("q") ?? "");
    setAcct(sp.get("acct") ?? ""); setCat(sp.get("cat") ?? "");
    setBucket(sp.get("bucket") ?? ""); setAsOf(sp.get("as_of") ?? "");
    setCounted(sp.get("counted") === "1");
    setSpend(sp.get("spend") ?? ""); setMerchant(sp.get("merchant") ?? "");
    setSide(sp.get("side") ?? "");
    setMonthScope(!!((sp.get("bucket") && sp.get("m"))
                     || (sp.get("cat") && sp.get("y") && sp.get("m"))));
    setYearScope(!!(sp.get("bucket") && sp.get("y") && !sp.get("m")));
    setDf(sp.get("date_from") ?? ""); setDt(sp.get("date_to") ?? "");
    setChannelF(sp.get("channel") ?? "");
    setChecksF(sp.get("checks") === "1");
    setReimbF(sp.get("reimb") === "1");
    setOwnerF(sp.get("owner") ?? ""); setScopeF(sp.get("scope") ?? "");
    setPersonF(sp.get("person") ?? "");
    // same rule as the mount state: a collapsed "more" panel must never
    // silently shape the results, so a link carrying one of its filters
    // opens it
    setMore(!!(sp.get("date_from") || sp.get("date_to") || sp.get("owner")
               || sp.get("person") || sp.get("scope") || sp.get("channel") || sp.get("checks")
               || sp.get("reimb") === "1"));
    setPage(1); setShown(MONTH_CHUNK);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spKey]);

  // as-you-type: the typed text becomes the live search a beat after the
  // last keystroke (Enter still fires at once). Two characters minimum for
  // the automatic path — one letter matches most of the ledger and the
  // result is noise; placeholderData keeps the previous rows on screen while
  // the next page loads, so the table filters instead of flashing.
  useEffect(() => {
    const want = q.trim();
    if (want === live) return;
    if (want.length > 0 && want.length < 2) return;
    const t = setTimeout(() => {
      setLive(want); setPage(1);
      // typing is an all-history search — leave every scope leaveScope
      // leaves, the counted flag included: a counted category is the
      // engine's own row set, which the server answers without the query,
      // so a search left inside one is silently ignored (setters inline
      // rather than the helper: a stable effect body)
      if (want) {
        setBucket(""); setAsOf(""); setCounted(false); setMonthScope(false);
        setYearScope(false); setSpend(""); setMerchant(""); setSide("");
      }
    }, 250);
    return () => clearTimeout(t);
  }, [q, live]);

  // a bucket listing is a search-mode result like any other filter: a
  // paged, totalled list rather than the month browse
  const searching = !!(live || acct || cat || bucket || spend || df || dt_
                       || channelF || checksF);
  // the household's people: once it lists any, the person filter takes
  // the old owner lens's place
  const peopleQ = useQuery({ queryKey: ["people"], queryFn: api.people });
  // a person filter rides along only while by person is shown (or not yet
  // known): the server refuses one otherwise, and a stale ?person= — a
  // bookmark, a link, a person archived in another tab — would leave the
  // whole ledger in error with its control hidden
  const personOn = !!personF && (peopleQ.data
    ? peopleQ.data.shown === true : !peopleQ.isError);
  // once the server says by person is off, the filter is dropped, so it
  // cannot come back on its own later (mobile same)
  const peopleOff = !!peopleQ.data && peopleQ.data.shown !== true;
  useEffect(() => { if (peopleOff && personF) setPersonF(""); },
            [peopleOff, personF]);
  // the mirror: an owner label filter set before a second person was
  // added has no control once people are shown, so it is dropped
  const peopleShown = peopleQ.data?.shown === true;
  const ownerOn = !!ownerF && !peopleShown;
  useEffect(() => { if (peopleShown && ownerF) setOwnerF(""); },
            [peopleShown, ownerF]);
  const params: Record<string, string> = {
    ...(spend
      // a Spending figure IS the query: the server names its rows, and
      // no toolbar filter rides along
      ? { spend, page: String(page), ...(cat ? { cat } : {}),
          ...(merchant ? { merchant } : {}), ...(side ? { side } : {}) }
      : bucket
      // the bucket IS the query — it already names its month, and mixing
      // it with the toolbar's filters would list something the verdict
      // never counted
      ? { bucket, y: String(y), page: String(page),
          ...(yearScope ? {} : { m: String(m) }),
          ...(asOf ? { as_of: asOf } : {}) }
      : searching
      ? { q: live, acct, cat, date_from: df, date_to: dt_, page: String(page),
          // a month's category: no date range, so the server reads y&m and
          // scopes to that month — which is what a link from a month's
          // lens means, and what the month arrows then re-query
          ...(monthScope ? { y: String(y), m: String(m) } : {}),
          ...(counted && cat ? { counted: "1" } : {}),
          ...(channelF ? { channel: channelF } : {}),
          ...(checksF ? { checks: "1" } : {}) }
      : { y: String(y), m: String(m) }),
    // a bucket or a counted category is the engine's own row set — the
    // lenses below would only empty it under a non-zero chip, so none
    // rides along
    ...(bucket || spend || (counted && cat) ? {} : {
      ...(reimbF ? { reimb: "1" } : {}),
      // owner filter is a month-view lens (search path is owner-agnostic)
      ...(ownerOn && !searching ? { owner: ownerF } : {}),
      ...(personOn && !searching ? { person: personF } : {}),
      ...(scopeF ? { scope: scopeF } : {}),
    }),
  };
  // the download door takes the page's filters without its page number
  const exportQs = new URLSearchParams(
    Object.entries(params).filter(([k]) => k !== "page")).toString();
  // A large ledger takes a few seconds before the file starts, and a
  // plain link gives no sign anything is happening, so a second click
  // (or CSV then XLSX) would start a second export beside the first.
  // The download runs through fetch instead, with both links standing
  // down until it lands; the server also answers a second one with 429.
  const [exporting, setExporting] = useState<"csv" | "xlsx" | null>(null);
  const startExport = (format: "csv" | "xlsx") => async (e: React.MouseEvent) => {
    e.preventDefault();
    if (exporting) return;
    setExporting(format);
    try {
      const r = await fetch(`/api/transactions/export?${exportQs}&format=${format}`,
                            { credentials: "same-origin" });
      if (!r.ok) throw new Error(`${r.status}: ${await r.text()}`);
      const name = /filename="?([^";]+)/.exec(
        r.headers.get("content-disposition") ?? "")?.[1] ?? `transactions.${format}`;
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      toast(`Download failed: ${errText(err)}`);
    } finally {
      setExporting(null);
    }
  };
  const query = useQuery({
    queryKey: ["txns", params],
    queryFn: () => api.transactions(params),
    // keep the last page on screen while the next loads — but never
    // across the month ⇄ search shape switch: a browse answer has no
    // total and a search answer no month sums, so a stale one renders
    // "0 results" over a full table. Only the search path is paged, so
    // that is the honest mode marker (mobile reads the same way).
    placeholderData: (prev, prevQuery) => {
      const prevParams = prevQuery?.queryKey[1] as Record<string, string> | undefined;
      if (!prevParams) return undefined;
      return ("page" in prevParams) === ("page" in params) ? prev : undefined;
    },
  });
  // One key for /api/categories app-wide: Budget, Bills and Rules read the
  // same list, so a second key fetched it again on every page change and a
  // rule edit (which invalidates this key) left the other copy stale.
  const cats = useQuery({ queryKey: ["categories"], queryFn: api.categories });
  const accts = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  const noAccounts = useNoAccounts();
  const owners = useQuery({ queryKey: ["owners"], queryFn: api.owners });
  const livePeople = (peopleQ.data?.people ?? []).filter((p) => !p.archived);
  // by person is shown only when the server says so (two or more active
  // people); a reply without `shown` is an older server: not shown
  const byPerson = peopleQ.data?.shown === true;
  // count pill on the awaiting-reimbursement door. The business count that
  // sat beside it is gone: the Business tab is where that number lives,
  // and here it read as a claim about the month on screen.
  const reimb = useQuery({ queryKey: ["reimb"], queryFn: api.reimbPending });
  // The business link follows the Business TAB: hidden until a business
  // exists (has_business on /api/me), so a household that never runs one
  // is not pointed at a feature built for someone else.
  const bizGated = !me.data?.has_business;
  const awaitingN = reimb.data?.pending.length ?? 0;

  // the arrows move the month a bucket or a month's category is scoped to,
  // not just the browse — so page 1 of the new month, every time
  // (a past day's as-of belongs to its own month, so it does not travel)
  const prev = () => { setPage(1); setAsOf("");
    if (m === 1) { setY(y - 1); setM(12); } else setM(m - 1); };
  const next = () => { setPage(1); setAsOf("");
    if (m === 12) { setY(y + 1); setM(1); } else setM(m + 1); };
  const label = new Date(y, m - 1, 1).toLocaleString("en", { month: "long", year: "numeric" });
  const monthShort = new Date(y, m - 1, 1)
    .toLocaleString("en", { month: "short", year: "numeric" });
  const isCurrent = y === now.getFullYear() && m === now.getMonth() + 1;

  const total = query.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PER_PAGE));
  // the figures the hero prints: only from an answer on screen, greyed
  // while it is a kept or a previous filter's answer — never 0 results,
  // $0.00 or 0 transactions for a read that has not answered
  const shownTotal = knownOr(query, (d) => d.total);
  const shownSum = knownOr(query, (d) => d.amount_sum);
  // a plain search's headline: money out / in / net over every matched
  // row, by Cash Flow's rules — the server's figures (TxnPage.flow), null
  // for a bucket's or a counted category's rows and the business scope
  const flow = query.data?.flow ?? null;
  // what each range button sets the dates to (TxnPage.ranges): the last
  // page that answered, so a read that failed — a too-wide query — still
  // leaves the buttons that narrow it
  const lastRanges = useRef(query.data?.ranges);
  if (query.data?.ranges) lastRanges.current = query.data.ranges;
  const ranges = query.data?.ranges ?? lastRanges.current;
  const shownCount = knownOr(query, (d) => d.rows.length);
  const greyed = figureGreyed(query);
  const acctLabel = acct
    ? accts.data?.accounts.find((a) => a.id === acct)?.name : null;
  const clear = () => {
    setLive(""); setQ(""); setAcct(""); setCat(""); setDf(""); setDt("");
    setChannelF(""); setChecksF(false); setBucket(""); setAsOf("");
    setCounted(false); setMonthScope(false); setYearScope(false); setPage(1);
    setSpend(""); setMerchant(""); setSide("");
  };
  // What the list is narrowed to, said in one chip with its month: a deep
  // link's scope is the part that otherwise goes unsaid, and neither a
  // bucket nor a month's category is shown by any toolbar control.
  // The server's label is used only once it is the label OF THIS bucket —
  // the previous result stays on screen while the next loads — so until
  // then the link's own word stands in: the plan's name for the two
  // standard buckets, and a custom bucket is already its own name.
  const bucketLabel =
    (query.data?.bucket === bucket && query.data?.bucket_label)
    || (bucket === "food" ? "Food"
        : bucket === "other" ? "Everything else" : bucket);
  // a Spending figure's chip is the server's words (drill_label: the
  // figure and the days it was read over), printed once they are THIS
  // figure's answer
  const scopeChip = spend
    ? (query.data?.drill_label && !query.isPlaceholderData
       ? query.data.drill_label : null)
    : bucket
    ? `${bucketLabel} · ${yearScope ? y : monthShort}`
    : cat && monthScope ? `${catLabel(cat)} · ${monthShort}` : null;
  // ✕ on the chip drops the grouping and keeps the month it named; a
  // Spending figure's chip returns to the month browse
  const clearScope = () => {
    setBucket(""); setAsOf(""); setCounted(false); setCat("");
    setMonthScope(false); setYearScope(false); setPage(1);
    setSpend(""); setMerchant(""); setSide("");
  };
  // any filter change starts back at page 1
  const set = <T,>(fn: (v: T) => void) => (v: T) => {
    fn(v); setPage(1); leaveScope();
  };
  // count of the filters hiding behind "more", so a collapsed panel can
  // never silently shape the results
  const moreN = [df, dt_, ownerOn, personOn, scopeF, channelF]
    .filter(Boolean).length
    + (reimbF ? 1 : 0) + (checksF ? 1 : 0);
  const rows = useMemo(() => query.data?.rows ?? [], [query.data]);
  // a stable slice identity lets the memoized table skip re-rendering when
  // this page re-renders for one of its other queries (owners, accounts,
  // reimb counts, /me) resolving — the rows themselves haven't changed
  const monthRows = useMemo(
    () => (searching ? rows : rows.slice(0, shown)),
    [rows, searching, shown]);
  // each day's rows in the whole month the page holds, so a day "show
  // more" has cut names its part. A search page is the server's slice:
  // its days' whole counts are the server's (day_rows, from the query its
  // whole-day spend comes from), so a day the page boundary cuts says so
  // too; an older server sends none and the rows sent are the count.
  const dayRows = useMemo(() => {
    if (searching) return query.data?.day_rows;
    const n: Record<string, number> = {};
    for (const r of rows) n[r.date.slice(0, 10)] = (n[r.date.slice(0, 10)] ?? 0) + 1;
    return n;
  }, [rows, searching, query.data]);
  // rendering a few hundred ledger rows in one synchronous pass is this
  // page's measured main-thread stall — deferring the table's copy of the
  // rows lets React time-slice that work (and keep showing the previous
  // rows meanwhile) instead of blocking the frame; everything above the
  // table still updates immediately
  const tableRows = useDeferredValue(monthRows);
  useEffect(() => {
    if (shownTarget == null) return;
    if (searching || shown >= shownTarget) { setShownTarget(null); return; }
    // the table hasn't committed the last chunk yet — this effect runs
    // again when it has (tableRows is what the table actually shows)
    if (tableRows.length < Math.min(shown, shownTarget)) return;
    const id = requestAnimationFrame(
      () => setShown(Math.min(shown + MONTH_CHUNK, shownTarget)));
    return () => cancelAnimationFrame(id);
  }, [shownTarget, shown, searching, tableRows]);

  // the primary checking balance heads the ledger: the account the
  // household chose, as the server names it (ledger_checking_id),
  // available balance first like the runway. While Today asks for a pick
  // the header asks the same (ledger_checking_ask) and names no account.
  // Nothing when the household has no checking account; "balance not
  // set" when the row has none yet. older-server path: stands in for
  // `ledger_checking_id` — the forecast's start account, as it always read
  const headerId = accts.data?.ledger_checking_id !== undefined
    ? accts.data.ledger_checking_id : accts.data?.primary_checking_id;
  const primary = headerId
    ? accts.data?.accounts.find((a) => a.id === headerId)
    : undefined;
  const checkingAsk = primary ? null : (accts.data?.ledger_checking_ask ?? null);
  const primaryBal = primary
    ? (primary.balance_available ?? primary.balance_current) : null;

  return (
    <>
      {/* a receipt can be snapped before its charge is here — the ledger
          is where people look for the charge, so the camera sits beside
          it, and what is still waiting links to the list */}
      <div style={{ display: "flex", gap: ".6rem", alignItems: "center",
                    flexWrap: "wrap" }}>
        <h1 style={{ marginRight: "auto" }}>Transactions</h1>
        {primary && (
          <Link to="/accounts" style={{ textDecoration: "none", textAlign: "right" }}
                title="primary checking — the account the cash forecast starts from; change it on Accounts">
            <span className="sub" style={{ display: "block" }}>
              {primary.name}{primary.mask ? ` ••${primary.mask}` : ""}
            </span>
            <span className={`kpi sm ${(primaryBal ?? 0) < 0 ? "neg" : ""}`}
                  style={{ display: "block", lineHeight: 1.1 }}>
              {primaryBal == null ? "balance not set" : money(primaryBal)}
            </span>
          </Link>
        )}
        {checkingAsk && (
          <Link to="/accounts" className="sub" style={{ color: "var(--amber)" }}>
            {checkingAsk}</Link>
        )}
        <WaitingBadge />
        {canEdit(me) && <SnapReceiptButton />}
      </div>
      {/* a FAILED background refetch (server mid-deploy, network blip)
          keeps the rows it had; say so, and when. A failed first read says
          so in the list's place below. */}
      <StaleLine query={query} />
      {/* HERO. Without this the month view states no total — only searches
          do — and the DEFAULT state of the ledger answers nothing about the
          month on screen. Money out / money in, the count, and the two
          counts that are actually destinations rather than filters. */}
      <div className="card" style={{ marginTop: 0,
                                     opacity: greyed ? 0.55 : undefined }}>
        <div style={{ display: "flex", gap: "1rem", alignItems: "baseline",
                      flexWrap: "wrap" }}>
          {/* the month arrows belong to any view that IS a month — the
              browse, a bucket, a month's category — so a plan label's
              rows can be walked back through the year in place */}
          {(!searching || monthScope) && (
            <span style={{ display: "inline-flex", gap: ".35rem", alignItems: "center" }}>
              <button onClick={prev} title="previous month" aria-label="Previous month">‹</button>
              <b style={{ minWidth: "9.5rem", textAlign: "center" }}>{label}</b>
              {!isCurrent && <button onClick={next} title="next month"
                                      aria-label="Next month">›</button>}
              {!isCurrent && <button title="jump to current month"
                onClick={() => { setPage(1); setY(now.getFullYear());
                                 setM(now.getMonth() + 1); }}>today</button>}
            </span>
          )}
          {!searching ? (
            <>
              {/* the month's cash flow (income / spend / net, the Cash Flow
                  page's definitions) — transfers and card payments are money
                  moved, not money made or spent, so they are not in these */}
              {query.data?.out_sum !== undefined && (
                <div className="grid cols4 herotiles" style={{ flex: "1 1 100%",
                                                     marginTop: 0, gap: ".6rem" }}>
                  {/* in and net are null for a month before the bank feed
                      starts — its income is unknown, so it reads "—", and
                      there is no net to show rather than a false loss */}
                  <div className="tile">
                    <div className="sub">In</div>
                    <div className={"kpi sm " + (query.data.in_sum == null
                                                  ? "mut" : "pos")}>
                      {query.data.in_sum == null ? "—"
                        : money$(query.data.in_sum)}</div>
                    {/* the current month: what has landed, and the paychecks
                        still due before month end — the Budget plan's income
                        is the two together */}
                    <div className="sub"
                         title="paychecks still due this month, at their current amount">
                      {(query.data.in_expected ?? 0) > 0
                        ? `+${money$(query.data.in_expected!)} expected`
                        : "landed"}</div>
                  </div>
                  <div className="tile">
                    <div className="sub">Out</div>
                    <div className="kpi sm">{money$(query.data.out_sum)}</div>
                    <div className="sub">spent</div>
                  </div>
                  <div className="tile">
                    <div className="sub">Net</div>
                    <div className={"kpi sm " + (query.data.net_sum == null
                        ? "mut" : query.data.net_sum < 0 ? "neg" : "pos")}>
                      {query.data.net_sum == null ? "—"
                        : (query.data.net_sum < 0 ? "" : "+")
                          + money$(query.data.net_sum)}</div>
                    {/* mid-month the net is the month so far, with
                        paychecks still to come beside it under In */}
                    <div className="sub">
                      {(query.data.in_expected ?? 0) > 0 ? "so far" : "in less out"}</div>
                  </div>
                  <div className="tile"
                       title={query.data.per_day != null
                         ? `spending over ${query.data.per_day_days} day${
                             query.data.per_day_days === 1 ? "" : "s"}`
                         : undefined}>
                    <div className="sub">A day</div>
                    <div className={"kpi sm " + (query.data.per_day == null
                                                  ? "mut" : "")}>
                      {query.data.per_day == null ? "—"
                        : money$(query.data.per_day)}</div>
                    <div className="sub">spent on average</div>
                  </div>
                </div>
              )}
            </>
          ) : (
            <span style={{ fontSize: "1.35rem", fontWeight: 700,
                           letterSpacing: "-.01em" }}>
              {shownTotal ?? UNKNOWN_FIGURE}
              <span className="sub" style={{ fontWeight: 400 }}>
                {" "}result{shownTotal === 1 ? "" : "s"}</span>
              {/* a bucket's or a counted category's rows: the label's
                  own figure; any other search: out / in / net */}
              {(bucket || counted || spend) ? (
                <>
                  {" · "}
                  <b className={shownSum !== null && shownSum < 0 ? "pos" : ""}>
                    {money(shownSum === null ? null : -shownSum)}</b>
                  <span className="sub" style={{ fontWeight: 400 }}> total</span>
                </>
              ) : flow && (
                <>
                  {" · "}
                  <span className="sub" style={{ fontWeight: 400 }}>out </span>
                  <b>{money(flow.money_out)}</b>
                  {" · "}
                  <span className="sub" style={{ fontWeight: 400 }}>in </span>
                  <b className={flow.money_in > 0 ? "pos" : ""}>
                    {money(flow.money_in)}</b>
                  {" · "}
                  <span className="sub" style={{ fontWeight: 400 }}
                        title="money in less money out; transfers and card payments are in neither">
                    net </span>
                  <b className={flow.net < 0 ? "neg" : flow.net > 0 ? "pos" : ""}>
                    {(flow.net > 0 ? "+" : "") + money(flow.net)}</b>
                </>
              )}
              {/* the figure the label wore, when the raw sum of its rows
                  is not it: reimbursements netted, an envelope's overflow
                  counted only past the envelope */}
              {bucket && query.data?.bucket === bucket
                && query.data.bucket_amount != null
                && shownSum !== null
                && Math.abs(query.data.bucket_amount - shownSum) >= 0.005 && (
                <span className="sub" style={{ fontWeight: 400 }}
                      title="what the label counted: reimbursements netted, envelope overflow counted the way the plan counts it">
                  {" · counted as "}<b>{money(query.data.bucket_amount)}</b>
                </span>
              )}
              {/* the total says how much has gone to this merchant; the
                  average says what one visit costs, which is usually the
                  question a merchant search is really asking. Server-side
                  over the WHOLE result set (averaging the visible page would
                  change as you page), and over spending only, so a transfer
                  to the same payee cannot dilute it. Absent when nothing
                  matched counts as spending — $0.00 would read as an
                  average rather than as "no purchases here". */}
              {query.data?.spend_avg != null && (
                <>
                  {" · "}
                  <b>{money(query.data.spend_avg)}</b>
                  <span className="sub" style={{ fontWeight: 400 }}>
                    {" "}avg of {query.data.spend_count}
                  </span>
                </>
              )}
              {/* per DAY over the window asked for — a month's category, a
                  bucket, a date range — beside the per-visit average */}
              {query.data?.per_day != null && (
                <>
                  {" · "}
                  <b>{money$(query.data.per_day)}</b>
                  <span className="sub" style={{ fontWeight: 400 }}
                        title={`spending over ${query.data.per_day_days} day${
                          query.data.per_day_days === 1 ? "" : "s"}`}>
                    /day</span>
                </>
              )}
              {/* transaction totals overstate an item search — a mixed box
                  counts the whole charge — so when the term matched Amazon
                  order items, also state the true per-item spend */}
              {query.data?.amazon_items && (
                <>
                  {" · "}
                  <b>{money(query.data.amazon_items.sum)}</b>
                  <span className="sub" style={{ fontWeight: 400 }}>
                    {" "}on {query.data.amazon_items.count} Amazon item
                    {query.data.amazon_items.count === 1 ? "" : "s"}
                    {query.data.amazon_items.unpriced > 0 &&
                      ` (${query.data.amazon_items.unpriced} without a price)`}
                  </span>
                </>
              )}
            </span>
          )}
          {/* the page as a file — the same filters, every page of rows,
              named after what was asked for. Fetched same-origin (the
              server refuses a cross-site start); the href stays so the
              link still reads as a download. The ledger as a file is the
              owner's to take — the door refuses a member or a viewer, so
              they are not shown a link that could only fail */}
          {query.data && isOwner(me) && (
            <span className="sub" style={{ marginLeft: "auto", fontSize: ".85rem",
                                           whiteSpace: "nowrap" }}
                  title="download these rows, filters included">
              {exporting ? (
                <span aria-live="polite">preparing {exporting.toUpperCase()}…</span>
              ) : (
                <>
                  <a href={`/api/transactions/export?${exportQs}&format=csv`} download
                     onClick={startExport("csv")}>CSV</a>
                  {" · "}
                  <a href={`/api/transactions/export?${exportQs}&format=xlsx`} download
                     onClick={startExport("xlsx")}>XLSX</a>
                </>
              )}
            </span>
          )}
        </div>
        <div className="sub" style={{ marginTop: ".2rem", display: "flex",
                                      gap: ".9rem", flexWrap: "wrap",
                                      alignItems: "center" }}>
          {!searching ? (
            <span>{shownCount !== null
                && <>{shownCount} transaction{shownCount === 1 ? "" : "s"}</>}
              {/* a month narrowed by a lens (whose money, business rows,
                  reimbursements) keeps the month's cash flow above; the
                  listed rows are a subset, so say what THEY spent — the
                  server's figure, spending only (card payments, transfers
                  and money in count nothing; a business's spending when
                  every listed row is a business's), as the phone prints it */}
              {(ownerOn || personOn || scopeF || reimbF) && query.data?.mode === "month" && (
                <> · <b style={{ color: "var(--ink)" }}>
                  {money(query.data.listed_spend)}</b>{" "}
                  {listedSpendWord(query.data.listed_scope)}</>
              )}
              {/* the out/in figures above are household money; say how
                  many listed rows are a business's so the two agree */}
              {(query.data?.biz_count ?? 0) > 0 && (
                <span className="mut"> · {query.data!.biz_count} business
                  (not in the totals)</span>
              )}</span>
          ) : (
            <span>
              in <b style={{ color: "var(--ink)" }}>{acctLabel || "all accounts"}</b>
              {/* a month-scoped category is already named by the chip
                  below, with its month — saying it twice reads as two
                  different filters */}
              {cat && !monthScope && !spend && <> · {catLabel(cat)}</>}
              {(df || dt_) && <> · {df ? mmdd(df) : "start"} – {dt_ ? mmdd(dt_) : "now"}</>}
              {" · newest first"}
              {(query.data?.biz_count ?? 0) > 0 && scopeF !== "business" && (
                <span className="mut"> · {query.data!.biz_count} business
                  (not in the total)</span>
              )}
              {/* the term matched an account by name, so that account's
                  rows are in the result. A renamed account found through
                  the BANK'S name states both, or a "CREDIT CARD" search
                  lists rows that show neither word */}
              {(query.data?.account_hits ?? []).map((h) => h.rows_listed ? (
                <span key={h.id} className="mut">
                  {" · includes "}<b style={{ color: "var(--ink)" }}>{h.label}</b>
                  {h.via_bank && <> (the bank calls it “{h.bank_name}”)</>}
                </span>
              ) : (
                /* the term matched rows by their own text, so the account
                   named like it is not in these figures — its rows are
                   one tap away instead */
                <span key={h.id} className="mut">
                  {" · also: "}
                  <button type="button" className="linkish"
                          onClick={() => { setLive(""); setQ(""); setPage(1);
                                           leaveScope(); setAcct(h.id); }}>
                    rows on {h.label}</button>
                </span>
              ))}
            </span>
          )}
          {/* what a deep link narrowed the list to, and the way out of it:
              a plan label sends a bucket or a month's category, neither of
              which any toolbar control shows */}
          {scopeChip && (
            <span className="pill b">{scopeChip}{" "}
              <button aria-label={`clear ${scopeChip}`} className="chip-x"
                      title="back to the whole month"
                      onClick={clearScope}>✕</button>
            </span>
          )}
          {/* destinations, not filters: inside the filter form they read
              as ways to narrow the list */}
          {awaitingN > 0 && (
            <Link to="/reimburse" style={{ textDecoration: "none" }}
                  title="charges flagged as reimbursement-expected, waiting to be matched">
              <span className="pill a" style={{ marginRight: ".3rem" }}>{awaitingN}</span>
              awaiting reimbursement</Link>
          )}
          {searching && (
            <button type="button" onClick={clear} style={{ marginLeft: "auto" }}
                    title="back to the monthly view">✕ clear</button>
          )}
        </div>
      </div>

      <div className="card" style={{ display: "flex", gap: ".6rem", alignItems: "center", flexWrap: "wrap" }}>
        <form style={{ display: "flex", gap: ".5rem", flexWrap: "wrap",
                       alignItems: "center", width: "100%" }}
              onSubmit={(e) => { e.preventDefault(); setLive(q.trim());
                                 setPage(1); if (q.trim()) leaveScope(); }}>
          <input aria-label="Search all accounts and history"
                 placeholder="search payee, category…" size={20} value={q}
                 onChange={(e) => setQ(e.target.value)} />
          <select aria-label="Account" value={acct} style={{ maxWidth: "13rem" }}
                  onChange={(e) => set(setAcct)(e.target.value)}>
            <option value="">all accounts</option>
            {/* an account with no rows has nothing to list — the
                phone's rule, so the two pickers offer the same accounts */}
            {accts.data?.accounts.filter((a) => a.txns > 0
                                               && a.balance_current !== null).map((a) => (
              <option key={a.id} value={a.id}>
                {accountLabel(a)}
              </option>
            ))}
            {(accts.data?.accounts.some((a) => a.txns > 0
                                               && a.balance_current === null)) && (
              <optgroup label="── Archived / closed ──">
                {accts.data!.accounts.filter((a) => a.txns > 0
                                                    && a.balance_current === null).map((a) => (
                  <option key={a.id} value={a.id}>
                    {accountLabel(a)}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
          <select aria-label="Category" value={cat} style={{ maxWidth: "11rem" }}
                  onChange={(e) => set(setCat)(e.target.value)}>
            <option value="">all categories</option>
            {cats.data?.categories.map((c) => (
              <option key={c} value={c}>{catLabel(c)}</option>
            ))}
          </select>
          <button className="pri">🔎 Search</button>
          <button type="button" aria-expanded={more}
                  style={moreN ? { borderColor: "var(--blue)",
                                   color: "var(--blue)" } : undefined}
                  title="date range, owner, business rows, reimbursement-only"
                  onClick={() => setMore(!more)}>
            more{moreN ? ` (${moreN})` : ""} {more ? "▴" : "▾"}</button>

          {/* the rarely-touched filters. The count on the button above is
              load-bearing: a collapsed panel must never silently shape the
              results. */}
          {more && (
          <span className="daterange"
                style={{ flexBasis: "100%", display: "flex", gap: ".7rem",
                         alignItems: "center", flexWrap: "wrap",
                         marginTop: ".2rem", paddingTop: ".55rem",
                         borderTop: "1px dashed var(--line)" }}>
            {/* the site-wide This month … All vocabulary — one click
                instead of two typed dates; a typed pair matching none of
                them lights nothing, and All is the no-date-filter state */}
            {/* the windows are Cash Flow's, sent by the server with every
                page (TxnPage.ranges): complete months, "This month" to
                today, All unbounded — so "3m" lists what Cash Flow's 3m
                counts. Until a page has answered there are no dates to
                set, and the buttons wait; after that they keep the last
                answer's windows through a failed read. */}
            <SegmentedControl label="Date range" size="sm"
              value={RANGES.find((r) => {
                const v = ranges?.[r];
                return !!v && df === v.start && dt_ === v.end;
              }) ?? null}
              onChange={(r) => { const v = ranges?.[r];
                                 if (!v) return;
                                 setDf(v.start); setDt(v.end); setPage(1);
                                 leaveScope(); }}
              options={RANGES.map((r) => ({
                value: r, label: RANGE_LABEL[r], disabled: !ranges?.[r],
                title: r === "all" ? "no date filter"
                  : ranges?.[r] ? `${mmdd(ranges[r].start)} – ${mmdd(ranges[r].end)}`
                  : undefined }))} />
            <label className="mut" style={{ fontSize: 12, whiteSpace: "nowrap" }}>
              from <input type="date" value={df}
                          onChange={(e) => set(setDf)(e.target.value)} /></label>
            <label className="mut" style={{ fontSize: 12, whiteSpace: "nowrap" }}>
              to <input type="date" value={dt_}
                        onChange={(e) => set(setDt)(e.target.value)} /></label>
            {byPerson && (
              <select aria-label="Person" value={personF}
                      style={{ maxWidth: "9rem", fontSize: 12 }}
                      title="whose the charge is (month view)"
                      onChange={(e) => { leaveScope(); setPersonF(e.target.value); setPage(1); }}>
                <option value="">all people</option>
                {livePeople.map((p) => (
                  <option key={p.id} value={p.id}>{p.name}</option>))}
                <option value="shared">Shared</option>
              </select>
            )}
            {!byPerson && (owners.data?.owners.length ?? 0) > 0 && (
              <select aria-label="Owner" value={ownerF} style={{ maxWidth: "9rem", fontSize: 12 }}
                      title="owner lens — whose money (month view)"
                      onChange={(e) => { leaveScope(); setOwnerF(e.target.value); setPage(1); }}>
                <option value="">all owners</option>
                {owners.data!.owners.map((o) => (
                  <option key={o} value={o}>{o}</option>))}
              </select>
            )}
            {!bizGated && (
              <select aria-label="Household or business"
                      value={scopeF} style={{ maxWidth: "12rem", fontSize: 12 }}
                      title="business-entity accounts are listed with a named pill; narrow to household only or business only"
                      onChange={(e) => { setScopeF(e.target.value); setPage(1);
                                         leaveScope(); }}>
                <option value="">household + business</option>
                <option value="personal">household only</option>
                <option value="business">business only</option>
              </select>
            )}
            <select aria-label="How it was paid"
                    value={channelF} style={{ maxWidth: "9rem", fontSize: 12 }}
                    title="how it was paid — the bank's payment channel"
                    onChange={(e) => { setChannelF(e.target.value); setPage(1);
                                       leaveScope(); }}>
              <option value="">any channel</option>
              <option value="in store">in store</option>
              <option value="online">online</option>
              <option value="other">other</option>
            </select>
            <button type="button" className="tgl" aria-pressed={checksF}
                    style={{ fontSize: 12 }}
                    title="only transactions the bank reports as checks"
                    onClick={() => { setChecksF(!checksF); setPage(1);
                                     leaveScope(); }}>
              Checks only{checksF ? " ✓" : ""}</button>
            <button type="button" className="tgl" aria-pressed={reimbF}
                    style={{ fontSize: 12 }}
                    title="show only reimbursement activity — matched pairs and awaiting flags"
                    onClick={() => { setReimbF(!reimbF); setPage(1);
                                     leaveScope(); }}>
              Reimbursement activity only{reimbF ? " ✓" : ""}</button>
          </span>
          )}
        </form>
      </div>

      {/* the result summary is the hero above — a second one here would
          repeat the same counts, the same total and "page N of M" */}

      <div className="card stickyhead">
        {query.isPending && <p className="mut">loading…</p>}
        {query.data === undefined && query.isError && (
          <FailedLine q={query} what="transactions" />
        )}
        {/* a filter that matches nothing is said as that, with no
            action: the way out is the filter just used; "Connect or
            import" only when the household has no accounts at all */}
        {query.data && rows.length === 0 && (
          searching || ownerOn || personOn || scopeF || reimbF
            ? <EmptyState title={EMPTY_LINES.filtered} />
            : noAccounts ? <NoAccountsLine />
            : <EmptyState title={EMPTY_LINES.monthNoTransactions} />
        )}
        {/* the ledger is the one long, date-ordered list in the app, so it
            is the one surface where a day divider is structure */}
        {query.data && rows.length > 0 && (
          <TxnTable rows={tableRows} showAccount={!acct} dayGroups
                    daySpend={query.data?.day_spend} dayRows={dayRows} />
        )}
        {!searching && rows.length > monthRows.length && (
          <div className="sub" style={{ marginTop: ".6rem", display: "flex",
                                        gap: ".8rem", alignItems: "center" }}>
            <span>{monthRows.length} of {rows.length} shown</span>
            <button onClick={() => setShown(shown + MONTH_CHUNK)}>show more</button>
            <button onClick={() => setShownTarget(rows.length)}>show all</button>
          </div>
        )}
      </div>

      {searching && totalPages > 1 && (
        <div className="card" style={{ marginTop: ".6rem", display: "flex", gap: ".8rem",
                                       alignItems: "center", justifyContent: "center" }}>
          {page > 1 && (
            <>
              <button onClick={() => setPage(1)}>« first</button>
              <button onClick={() => setPage(page - 1)}>‹ prev</button>
            </>
          )}
          <span className="mut">page {page} of {totalPages}</span>
          {page < totalPages && (
            <>
              <button onClick={() => setPage(page + 1)}>next ›</button>
              <button onClick={() => setPage(totalPages)}>last »</button>
            </>
          )}
        </div>
      )}
    </>
  );
}
