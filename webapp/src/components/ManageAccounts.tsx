// Settings → Banks & data → Manage accounts: an accordion whose
// rows are quiet and scannable — name · mask · type
// · state pills · balance — and exactly ONE editor opens at a time.
// Connection actions live on the institution header: ↻ sync
// always, fix ↗ PROMOTED out of the menu when the connection is broken
// (that is the moment it is the most important thing on the page), the
// rest behind ⋯. The Accounts page stays the balances/holdings view;
// both surfaces drive the same API doors.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, errText, money, type Account, type Connection,
         type KeptOutBank, type Settings } from "../api/client";
import { patchList, removeFromList } from "../api/cache";
import { parseMoneyDraft } from "../moneymath";
import { connectionPill } from "../connstate";
import { openPlaidHostedLink, plaidLinkOutcome, StopWaiting, useLinkWait }
  from "./ConnectHub";
import { KINDS, RemoveAccountPanel, secondCopyQuestion, type DoneFn,
         type Moved } from "./RemoveAccountPanel";
import { isOwner } from "../role";
import { sharedLock } from "../sharedlogin";
import Note from "./Note";

interface Grp {
  itemId: string;
  institution: string;
  conn: Connection | null;
  accounts: Account[];
}

export default function ManageAccounts() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  // Everything on this panel acts on a CONNECTION — relink, choose what
  // the bank shares, disconnect, hide, remove — so it is the owner's
  // whole. A member renames and classifies accounts from the table on the
  // Accounts page, which is the part of this that is data.
  const owner = isOwner(me);
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const conns = useQuery({ queryKey: ["connections"],
                           queryFn: api.connections });
  const [notice, setNotice] = useState<string | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [syncing, setSyncing] = useState<string | null>(null);
  // the manual and imported groups, folded until asked for
  const [showOffline, setShowOffline] = useState(false);

  // Callers say what their write moved; the editors below patch the cached
  // rows first, so the refetch confirms rather than reveals. No list means
  // everything — the Plaid relink paths really do change all of it.
  const done: DoneFn = (msg, moved) => {
    setNotice(msg);
    const keys: Moved[] = moved
      ?? ["accounts", "connections", "settings", "today", "me", "holdings"];
    for (const k of keys) qc.invalidateQueries({ queryKey: [k] });
    // Belt and braces for a caller that named "connections" without "me":
    // the institutions-used figure rides /api/me, and every path that
    // moves a connection moves it too.
    if (keys.includes("connections") && !keys.includes("me"))
      qc.invalidateQueries({ queryKey: ["me"] });
  };

  const sync = useMutation({
    mutationFn: (itemId: string) => api.accountSync(itemId),
    onMutate: (itemId) => setSyncing(itemId),
    onSuccess: (r) => done(r.message, ["accounts", "connections", "today"]),
    onError: (e) => done(errText(e)),
    onSettled: () => setSyncing(null),
  });

  if (!owner)
    return <p className="mut">Account management is owner-only.</p>;
  if (!accounts.data || !conns.data)
    return <p className="mut">loading…</p>;

  // Link's fix and shared-accounts sessions renew a bank credential, which
  // the shared demonstration login is refused: those buttons are shown
  // switched off, with the refusal's sentence said once above the list
  const credLock = sharedLock(me.data, "credential");
  // the saved pin (the editor's switch) and the account the forecast
  // actually starts from, with the server's words for why a pin is passed
  // over — the Accounts page's pair, so the two surfaces name one anchor
  const primary = settings.data?.checking_account_id ?? null;
  const anchor = accounts.data.primary_checking_id ?? null;
  const pinUnused = accounts.data.primary_pin_unused ?? null;
  const excluded = new Set(settings.data?.excluded_accounts ?? []);
  const connById = new Map(conns.data.connections.map((c) => [c.id, c]));
  const groups = new Map<string, Grp>();
  for (const a of accounts.data.accounts) {
    const key = a.item_id || "manual";
    let g = groups.get(key);
    if (!g) {
      g = { itemId: a.item_id, institution: a.institution_name || "Manual",
            conn: connById.get(a.item_id) ?? null, accounts: [] };
      groups.set(key, g);
    }
    g.accounts.push(a);
  }
  const ordered = [...groups.values()].sort((x, y) =>
    Number(y.conn !== null) - Number(x.conn !== null)
    || x.institution.localeCompare(y.institution));
  // The live bank links are what this list is for; the manual and imported
  // groups (old statements, closed accounts, a past app's history) can
  // run to dozens of rows, so they wait behind one button — unless there
  // is nothing linked, when they are the whole list.
  const linked = ordered.filter((g) => g.conn !== null);
  const offlineCount = ordered.filter((g) => g.conn === null)
    .reduce((n, g) => n + g.accounts.length, 0);

  return (
    <div>
      {notice && (
        <Note as="p" onDismiss={() => setNotice(null)}>
          {notice}</Note>
      )}
      <ReplacedConnections conns={conns.data.connections} lock={credLock}
                           onDone={done} />
      <KeptOutBanks banks={conns.data.kept_out} lock={credLock}
                    onDone={done} />
      {credLock && ordered.some((g) => g.conn !== null) && (
        <p className="sub" style={{ color: "var(--amber)" }}>{credLock}</p>
      )}
      {(showOffline || !linked.length ? ordered : linked).map((g) => (
        <GroupPanel key={g.itemId || g.institution} g={g} primary={primary}
                    anchor={anchor} pinUnused={pinUnused}
                    credLock={credLock}
                    excluded={excluded} openId={openId} setOpenId={setOpenId}
                    syncing={syncing === g.itemId}
                    onSync={() => sync.mutate(g.itemId)} onDone={done} />
      ))}
      {linked.length > 0 && offlineCount > 0 && (
        <button type="button" className="show-more"
                aria-expanded={showOffline}
                onClick={() => setShowOffline(!showOffline)}>
          {showOffline ? "Hide manual and imported accounts"
            : `Show ${offlineCount} manual or imported account${
                offlineCount === 1 ? "" : "s"}`}</button>)}
      <p className="sub" style={{ marginTop: ".8rem" }}>
        Balances, holdings and history live on{" "}
        <Link to="/accounts">Accounts</Link> · add a bank or import files
        from the providers above.</p>
    </div>
  );
}

function GroupPanel({ g, primary, anchor, pinUnused, credLock, excluded,
                      openId, setOpenId, syncing, onSync, onDone }: {
  g: Grp; primary: string | null; anchor: string | null;
  pinUnused: string | null; credLock: string | null;
  excluded: Set<string>;
  openId: string | null; setOpenId: (id: string | null) => void;
  syncing: boolean; onSync: () => void; onDone: DoneFn;
}) {
  const qc = useQueryClient();
  const c = g.conn;
  const live = c !== null && c.status !== "archived" && c.status !== "reaped";
  // no credential to sync or to edit with (a bank an export brought back)
  const gone = c?.status_kind === "gone";
  // the server's reading of the state: a bank's own outage is not broken,
  // and signing in again could not repair it
  const pill = c && live ? connectionPill(c) : null;
  const plaid = c?.aggregator === "plaid";
  const disc = useMutation({
    mutationFn: () => api.connectionDisconnect(g.itemId),
    onSuccess: (r) => {
      // a disconnected connection is not served by the list any more, and
      // the header pill reads that list from the cache — drop it now rather
      // than after the next poll lands
      removeFromList<{ connections: Connection[] }, Connection>(
        qc, ["connections"], "connections", (x) => x.id === g.itemId);
      // "me" — the freed institution slot is on the plan allowance
      onDone(r.note || "Disconnected — history kept.",
             ["accounts", "connections", "today", "me"]);
    },
    onError: (e) => onDone(errText(e)),
  });
  // one Link session per click — the bank tab is slow to come back
  const wait = useLinkWait();
  const closeMenu = (e: React.MouseEvent) =>
    (e.currentTarget as HTMLElement).closest("details")
      ?.removeAttribute("open");
  return (
    <div className="macct-grp">
      <div className="macct-head">
        <b>{g.institution}</b>
        {c === null
          ? <span className="pill m">manual / import</span>
          : pill
            ? <span className={`pill ${pill.tone}`}>{pill.text}</span>
            : <span className="pill m">{c.status}</span>}
        <span className="macct-headact">
          {live && !gone && (
            <button type="button" className="macct-quiet" disabled={syncing}
                    onClick={onSync} title="pull from this institution now">
              {syncing ? "syncing…" : "↻ sync"}</button>
          )}
          {pill?.fix && plaid && (
            <button type="button" className="pri"
                    disabled={wait.waiting || !!credLock}
                    title={credLock ?? "re-authenticate this connection"}
                    onClick={() => {
                      wait.begin();
                      // new accounts at the bank are offered only with
                      // Link's account checklist switched on
                      void openPlaidHostedLink(g.itemId,
                          { manageAccounts: c!.status === "new_accounts",
                            cancelled: wait.cancelled })
                      .then((s) => onDone(plaidLinkOutcome(s,
                        c!.status === "new_accounts" ? "manage" : "fix").text))
                      .catch((e) => onDone(errText(e)))
                      .finally(wait.end);
                    }}>
              {c!.status === "new_accounts" ? "share ↗" : "fix ↗"}</button>
          )}
          <StopWaiting wait={wait} />
          {live && (plaid || c !== null) && (
            <details className="usermenu macct-menu">
              <summary title="more connection actions"
                       aria-label="More connection actions">⋯</summary>
              <div className="usermenu-panel">
                {plaid && !gone && (
                  <button type="button" disabled={wait.waiting || !!credLock}
                    onClick={(e) => {
                      closeMenu(e);
                      wait.begin();
                      void openPlaidHostedLink(g.itemId,
                          { manageAccounts: true, cancelled: wait.cancelled })
                        .then((s) => onDone(
                          plaidLinkOutcome(s, "manage").text))
                        .catch((err) => onDone(errText(err)))
                        .finally(wait.end);
                    }}
                    title={credLock ?? "choose what " + g.institution
                           + " shares — "
                           + "unshared accounts stop syncing and stop "
                           + "counting toward Plaid usage"}>
                    edit connected accounts ↗</button>
                )}
                <button type="button" style={{ color: "var(--red, #c44)" }}
                        disabled={disc.isPending || !!credLock}
                        title={credLock ?? undefined}
                        onClick={(e) => {
                          closeMenu(e);
                          if (window.confirm(
                              `Disconnect ${g.institution}? It stops `
                              + "syncing; history is kept."))
                            disc.mutate();
                        }}>
                  disconnect…</button>
              </div>
            </details>
          )}
        </span>
      </div>
      {c?.repair_text && (
        <p className="sub" style={{ margin: "0 0 .4rem" }}>
          {c.repair_text}</p>)}
      {g.accounts.map((a) => (
        <AccountRow key={a.id} a={a} isPrimary={a.id === primary}
                    isAnchor={a.id === anchor}
                    pinUnused={a.id === primary && a.id !== anchor
                      ? (pinUnused ?? "") : undefined}
                    isExcluded={excluded.has(a.id)} live={live}
                    open={openId === a.id}
                    onToggle={() => setOpenId(openId === a.id ? null : a.id)}
                    onDone={onDone} />
      ))}
    </div>
  );
}

function AccountRow({ a, isPrimary, isAnchor, pinUnused, isExcluded, live,
                      open, onToggle, onDone }: {
  // isPrimary: the saved pin (seeds the editor's switch); isAnchor: the
  // account the forecast starts from (the pill); pinUnused: the server's
  // reason when this row is a pin the forecast passes over
  a: Account; isPrimary: boolean; isAnchor: boolean; pinUnused?: string;
  isExcluded: boolean; live: boolean;
  open: boolean; onToggle: () => void; onDone: DoneFn;
}) {
  const hidden = !!a.user_removed_at;
  const kindLabel = KINDS.find(([v]) => v === a.kind)?.[1]
    ?? a.kind.split("/")[0];
  return (
    <>
      <button type="button"
              className={"macct-row" + (hidden ? " dim" : "")}
              aria-expanded={open} onClick={onToggle}>
        <span className="macct-caret">{open ? "▾" : "▸"}</span>
        <span className="macct-nm">{a.name}</span>
        {a.mask && <span className="mut macct-sub">·{a.mask}</span>}
        <span className="mut macct-sub macct-kind">{kindLabel}</span>
        {isAnchor && <span className="pill b">primary</span>}
        {pinUnused !== undefined && <span className="pill m"
          title="pinned as primary checking, but the cash forecast starts from another account">
          pinned — not used{pinUnused ? `: ${pinUnused}` : ""}</span>}
        {isExcluded && <span className="pill m">excluded</span>}
        {hidden && <span className="pill m">hidden</span>}
        <span className="macct-bal">
          {a.balance_current !== null ? money(a.balance_current) : ""}</span>
      </button>
      {open && <Editor a={a} isPrimary={isPrimary} isExcluded={isExcluded}
                       live={live} hidden={hidden} onDone={onDone} />}
    </>
  );
}

function Editor({ a, isPrimary, isExcluded, live, hidden, onDone }: {
  a: Account; isPrimary: boolean; isExcluded: boolean; live: boolean;
  hidden: boolean; onDone: DoneFn;
}) {
  const qc = useQueryClient();
  const [name, setName] = useState(a.name);
  const [kind, setKind] = useState(a.kind);
  const [ownerLbl, setOwnerLbl] = useState(a.owner ?? "");
  // with two people an account is answered by person (Settings →
  // Household): the old label box goes (Accounts page, mobile same)
  const peopleQ = useQuery({ queryKey: ["people"], queryFn: api.people });
  const byPerson = peopleQ.data?.shown === true;
  const [prim, setPrim] = useState(isPrimary);
  const [excl, setExcl] = useState(isExcluded);
  // What the two switches showed when this editor opened (or last saved).
  // A switch counts as moved only against this, never against the live
  // props: a settings refetch replaces those, and comparing with them would
  // send a pin or exclusion the person never touched, undoing one another
  // device just made.
  const [seed, setSeed] = useState({ primary: isPrimary,
                                     excluded: isExcluded });
  const primMoved = prim !== seed.primary;
  const exclMoved = excl !== seed.excluded;
  const [bal, setBal] = useState(
    a.balance_current === null ? "" : String(a.balance_current));
  const [removing, setRemoving] = useState(false);
  const manual = a.institution_name === "Manual" || a.aggregator === "manual";

  const dirty = name !== a.name || kind !== a.kind
    || ownerLbl !== (a.owner ?? "") || primMoved || exclMoved
    || (manual && bal.trim() !== "" &&
        (parseMoneyDraft(bal) ?? NaN) !== a.balance_current);

  const save = useMutation({
    mutationFn: async () => {
      // Each field is its own API door, so a mid-sequence failure leaves
      // the earlier ones already persisted. The error has to say which
      // changes landed and which didn't, or the person retries from a
      // state they believe is untouched.
      const steps: [string, () => Promise<unknown>][] = [];
      // the name as the server stored it (a typed card number is cut to
      // its last four), which is what the cache and the editor then hold
      // (a holder, not a bare let: the step that sets it is a closure)
      const stored: { name: string | null } = { name: null };
      if (name.trim() && name !== a.name)
        steps.push(["name", async () => {
          stored.name = (await api.accountRename(a.id, name)).name ?? null;
        }]);
      // the exclusion goes before the pin: the pin door refuses an
      // excluded account, so including it and pinning it in one save
      // only works in this order
      if (exclMoved)
        steps.push(["exclusion", () => api.accountExclude(a.id, excl)]);
      if (kind !== a.kind || primMoved)
        steps.push([
          kind !== a.kind && primMoved ? "type/primary"
            : kind !== a.kind ? "type" : "primary flag",
          // the anchor rides along only when its switch moved
          () => api.accountClassify(a.id, kind,
                                    primMoved ? prim : undefined)]);
      if (!byPerson && ownerLbl.trim() !== (a.owner ?? ""))
        steps.push(["owner", () => api.setAccountOwner(a.id,
                                                       ownerLbl.trim())]);
      if (manual && bal.trim() !== "" &&
          (parseMoneyDraft(bal) ?? NaN) !== a.balance_current)
        steps.push(["balance", () => api.accountBalance(a.id, bal)]);
      const saved: string[] = [];
      for (const [label, run] of steps) {
        try { await run(); }
        catch (e) {
          const why = errText(e);
          const rest = steps.slice(saved.length + 1).map(([l]) => l);
          throw new Error(
            (saved.length ? `Saved ${saved.join(", ")}, but ` : "")
            + `${label} failed: ${why}`
            + (rest.length ? ` (${rest.join(", ")} not attempted)` : ""));
        }
        saved.push(label);
      }
      return stored.name;
    },
    onSuccess: (stored) => {
      // `dirty` and the row header both read the cache, so seed it with
      // what was just written: Save greys out and the header shows the new
      // name in the same frame, instead of after two refetches. The name
      // is the one the server answered with (it may cut what was typed);
      // every other door is a plain field write, so its prediction is exact.
      const newBal = (parseMoneyDraft(bal) ?? NaN);
      const savedName = stored ?? (name.trim() || a.name);
      if (stored !== null) setName(stored);
      patchList<{ accounts: Account[] }, Account>(qc, ["accounts"], "accounts",
        (x) => x.id === a.id,
        { name: savedName, kind, owner: ownerLbl.trim() || null,
          ...(manual && bal.trim() !== "" && Number.isFinite(newBal)
              ? { balance_current: newBal } : {}) });
      const moved = primMoved || exclMoved;
      // only the switch that was sent is predicted; the other keeps
      // whatever the cache holds now
      if (moved)
        qc.setQueryData<Settings>(["settings"], (old) => old && {
          ...old,
          ...(primMoved ? { checking_account_id: prim ? a.id
            : old.checking_account_id === a.id ? null
            : old.checking_account_id } : {}),
          ...(exclMoved ? { excluded_accounts: excl
            ? [...new Set([...(old.excluded_accounts ?? []), a.id])]
            : (old.excluded_accounts ?? []).filter((id) => id !== a.id) }
            : {}),
        });
      // the editor stays open, so what was just written is the new
      // starting point for the next save
      setSeed({ primary: prim, excluded: excl });
      // the anchor and the exclusion move the verdict; a rename does not
      onDone(`Saved ${savedName}.`,
             moved ? ["accounts", "today"] : ["accounts"]);
    },
    // a save is several doors in a row: one that fails can leave the
    // earlier ones written (an exclusion lands, the pin is then refused),
    // so the cache is re-read rather than left showing the old switches
    onError: (e) => onDone(errText(e), ["accounts", "settings", "today"]),
  });
  const setHidden = useMutation({
    mutationFn: (h: boolean) => api.accountSetHidden(a.id, h),
    onSuccess: (r, h) => {
      // the row's hidden pill and dim state read the cache; a hidden
      // account also drops its balance, which is what keeps it out of
      // every total
      patchList<{ accounts: Account[] }, Account>(qc, ["accounts"], "accounts",
        (x) => x.id === a.id,
        h ? { user_removed_at: new Date().toISOString(), balance_current: null }
          : { user_removed_at: null });
      // top holdings leaves a hidden account's positions out
      onDone(r.note, ["accounts", "today", "holdings"]);
    },
    onError: (e) => onDone(errText(e)),
  });

  const field = (label: string, node: React.ReactNode) => (
    <span>
      <span className="macct-lbl">{label}</span>
      {node}
    </span>
  );

  return (
    <div className="macct-ed">
      <form className="macct-fields"
            onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        {field("Name",
          <input aria-label="Name" type="text" value={name} style={{ width: "12rem" }}
                 title="display name — sync never overwrites it"
                 onChange={(e) => setName(e.target.value)} />)}
        {field("Type",
          <select aria-label="Type" value={kind} onChange={(e) => setKind(e.target.value)}>
            {KINDS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            {!KINDS.some(([v]) => v === a.kind) &&
              <option value={a.kind}>{a.kind}</option>}
          </select>)}
        {byPerson
          ? field("Person",
              <Link to="/settings/household" className="mut"
                    title="whose this account's charges are is answered by
                           person in Settings → Household">
                Settings → Household</Link>)
          : field("Owner",
          <input aria-label="Owner" type="text" value={ownerLbl} placeholder="ours"
                 style={{ width: "6rem" }}
                 title="whose money — a reporting filter, never the budget"
                 onChange={(e) => setOwnerLbl(e.target.value)} />)}
        {manual && field("Balance",
          <input aria-label="Balance" value={bal} size={8} placeholder="0.00"
                 style={{ textAlign: "right" }}
                 onChange={(e) => setBal(e.target.value)} />)}
        {(a.can_pin || prim) && <label className="mut macct-chk"
               title="anchor the cash forecast on this account">
          <input type="checkbox" checked={prim}
                 onChange={(e) => setPrim(e.target.checked)} /> primary
        </label>}
        {(a.can_exclude || excl) && <label className="mut macct-chk"
               title="exclude from budget math — its spending never counts">
          <input type="checkbox" checked={excl}
                 onChange={(e) => setExcl(e.target.checked)} /> excluded
        </label>}
      </form>
      <div className="macct-acts">
        <button type="button" className="pri"
                disabled={!dirty || save.isPending}
                onClick={() => save.mutate()}>
          {save.isPending ? "saving…" : "Save"}</button>
        <button type="button" disabled={setHidden.isPending}
                title={hidden
                  ? "bring this account back into totals and lists"
                  : "hide from every total, list and sync — connection and "
                    + "history stay"}
                onClick={() => {
                  const to = !hidden;
                  if (!to || window.confirm(
                      `Hide ${a.name}? It stops pulling new data and will `
                      + `not appear in or count toward anything.`))
                    setHidden.mutate(to);
                }}>
          {hidden ? "Unhide" : "Hide"}</button>
        <span style={{ flex: 1 }} />
        <button type="button" style={{ color: "var(--red, #c44)" }}
                onClick={() => setRemoving((v) => !v)}>
          {removing ? "close" : "Remove…"}</button>
      </div>
      {removing && (
        <RemoveAccountPanel a={a} liveConn={live}
          onDone={onDone} onCancel={() => setRemoving(false)} />
      )}
    </div>
  );
}


/** Links the bank feed removed that the household has since linked again
 *  (the server's `replaced`): history, not work, so they no longer raise
 *  "needs attention". Each is said once, with the server's words, beside a
 *  forget button — the disconnect door, which on a removed link only stops
 *  listing it; its history stays. */
export function ReplacedConnections({ conns, lock, onDone }: {
  conns: Connection[]; lock: string | null; onDone: DoneFn;
}) {
  const qc = useQueryClient();
  const forget = useMutation({
    mutationFn: (id: string) => api.connectionDisconnect(id),
    onSuccess: (_r, id) => {
      removeFromList<{ connections: Connection[] }, Connection>(
        qc, ["connections"], "connections", (c) => c.id === id);
      onDone("Forgotten — its history stays.", ["connections"]);
    },
    onError: (e) => onDone(errText(e), [], true),
  });
  const gone = conns.filter((c) => c.replaced);
  if (!gone.length) return null;
  return (
    <div className="card" style={{ marginTop: 0 }}>
      {gone.map((c) => (
        <div key={c.id} style={{ display: "flex", gap: ".6rem",
                                 alignItems: "baseline", flexWrap: "wrap" }}>
          <b>{c.institution_name || c.id}</b>
          <span className="sub" style={{ flex: 1 }}>{c.removed_text}</span>
          <button disabled={forget.isPending || !!lock} title={lock ?? undefined}
                  onClick={() => forget.mutate(c.id)}>forget</button>
        </div>
      ))}
    </div>
  );
}

/** Banks the owner deleted here that SimpleFIN still sends: they stay out,
 *  and this line is what says so and brings one back. */
function KeptOutBanks({ banks, lock, onDone }: {
  banks: KeptOutBank[]; lock: string | null; onDone: DoneFn;
}) {
  const addBack = useMutation({
    mutationFn: async (b: KeptOutBank) => {
      try {
        return await api.connectionAddBack(b.id);
      } catch (e) {
        // also connected another way: the server asks before a second copy
        const q = secondCopyQuestion(e);
        if (!q) throw e;
        if (!window.confirm(`${q}\n\nAdd it back anyway?`)) return null;
        return api.connectionAddBack(b.id, true);
      }
    },
    onSuccess: (r, b) => r && onDone(
      `${b.institution_name || "The bank"} comes back as a new connection `
      + "with the next sync.", ["connections"]),
    onError: (e) => onDone(errText(e), [], true),
  });
  if (!banks.length) return null;
  return (
    <div className="card" style={{ marginTop: 0 }}>
      {banks.map((b) => (
        <div key={b.id} style={{ display: "flex", gap: ".6rem",
                                 alignItems: "baseline", flexWrap: "wrap" }}>
          <b>{b.institution_name || b.id}</b>
          <span className="sub" style={{ flex: 1 }}>
            still sent by SimpleFIN — you deleted it here
            {b.already_connected && <><br />{b.already_connected}</>}</span>
          <button disabled={addBack.isPending || !!lock}
                  title={lock ?? undefined}
                  onClick={() => addBack.mutate(b)}>Add it back</button>
        </div>
      ))}
    </div>
  );
}
