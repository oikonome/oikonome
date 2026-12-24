// The phone's bank links and account sheets, run rather than read: the
// link poller with the native modules stood in for, and the Accounts and
// Import screens' own handlers, lifted out of their source and called with
// the screen in the state a slow reply finds it in.
//
//   node --experimental-strip-types scripts/bank-screens-tests.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks, stripTypeScriptTypes } from "node:module";
import test from "node:test";

const native = globalThis.__native = {
  browser: "opened", opened: [], appState: new Set() };
const STUBS = {
  "@tanstack/react-query": "export const useQueryClient = () => null;",
  "expo-web-browser":
    "const n = globalThis.__native;"
    + "export const openBrowserAsync = async (u) => {"
    + " n.opened.push(u); return { type: n.browser }; };"
    + "export const dismissBrowser = () => {};",
  "react": "export const useEffect = () => {};"
    + "export const useRef = (v) => ({ current: v });"
    + "export const useSyncExternalStore = (_s, get) => get();",
  "react-native":
    "const n = globalThis.__native;"
    + "export const AppState = { addEventListener: (_e, f) => {"
    + " n.appState.add(f); return { remove: () => n.appState.delete(f) }; } };",
};
registerHooks({
  resolve(spec, ctx, next) {
    if (STUBS[spec])
      return { url: "data:text/javascript," + encodeURIComponent(STUBS[spec]),
               shortCircuit: true };
    if (/^\.\.?\//.test(spec) && !/\.[a-z]+$/.test(spec))
      return next(spec + ".ts", ctx);
    return next(spec, ctx);
  },
});
const plaid = await import("../src/lib/plaid.ts");
const pure = await import("../src/lib/pure.ts");

// a watched link polls for as long as the bank's page can be open
test.after(() => plaid.resetPendingLinks());

const srcOf = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const ACCOUNTS = "../src/app/(tabs)/accounts.tsx";
const IMPORTS = "../src/app/imports.tsx";
const HUB = "../src/app/connect-hub.tsx";
const WELCOME = "../src/app/welcome.tsx";
const WEB_HUB = "../../webapp/src/components/ConnectHub.tsx";
const turns = async (n = 20) => {
  for (let i = 0; i < n; i += 1) await new Promise((r) => setImmediate(r)); };

/** A bank whose sign-in never finishes: every status poll says "not yet". */
function bank(token) {
  const calls = { polls: 0, aside: [] };
  return { calls,
    plaidLinkStart: async () => ({ link_token: token, kind: "add",
      hosted_link_url: "https://bank.example/" + token, institution: null }),
    plaidLinkStatus: async () => { calls.polls += 1; return { done: false }; },
    req: async (path, init) => { calls.aside.push([init?.method, path]); } };
}

for (const browser of ["opened", "cancel"])
  test(`cancelling a pending link tells the server (browser: ${browser})`,
    async () => {
      native.browser = browser;
      const c = bank("tok-" + browser);
      const token = await plaid.startPlaidLink(c, null, { kind: "relink",
        relinkItemId: "item-1" }, () => {});
      await turns();
      assert.deepEqual(c.calls.aside, []);
      plaid.cancelPendingLink(token);
      await turns();
      assert.deepEqual(c.calls.aside,
        [["DELETE", "/accounts/plaid/link/" + token]]);
      assert.deepEqual(plaid.usePendingLinks().pending, []);
    });

test("a sign-out ends the links being watched, without a word", async () => {
  native.browser = "opened";
  const c = bank("tok-out");
  let answers = 0;
  await plaid.startPlaidLink(c, null, { kind: "add" }, () => { answers += 1; });
  await turns();
  assert.equal(plaid.usePendingLinks().pending.length, 1);
  const polls = c.calls.polls;
  plaid.resetPendingLinks();
  assert.deepEqual(plaid.usePendingLinks(), { pending: [], outcomes: [] });
  await turns();
  // the poller that was asleep woke, asked nothing more and said nothing
  plaid.nudgePolls();
  await turns();
  assert.equal(c.calls.polls, polls);
  assert.equal(answers, 0);
  // nor does the other screen's watcher, answered a moment too late
  plaid.markPendingResumed("tok-resumed", "add");
  plaid.resetPendingLinks();
  plaid.resolvePending("tok-resumed", { kind: "add", institution: "Fern" });
  assert.deepEqual(plaid.usePendingLinks(), { pending: [], outcomes: [] });
});

test("a link that starts as its household signs out is not shown to the next",
  async () => {
    native.opened.length = 0;
    const c = bank("tok-late");
    let go;
    const start = c.plaidLinkStart;
    c.plaidLinkStart = async () => { await new Promise((r) => { go = r; });
                                     return start(); };
    const p = plaid.startPlaidLink(c, null, { kind: "add" }, () => {});
    await turns();
    plaid.resetPendingLinks();
    go();
    await p;
    await turns();
    assert.deepEqual(plaid.usePendingLinks().pending, []);
    assert.deepEqual(native.opened, []);
    assert.equal(c.calls.polls, 0);
  });

test("signing in or out drops the links the last person was waiting on", () => {
  const src = srcOf("../src/lib/session.tsx");
  for (const [from, to] of [["const credentialsLost = useCallback", "await "],
                            ["const completeLogin = useCallback", "await "]]) {
    const at = src.indexOf(from);
    assert.ok(at >= 0, from);
    assert.ok(src.slice(at, src.indexOf(to, at)).includes("resetPendingLinks();"),
              `${from}: before anything is waited for`);
  }
  // and a late 401 answering the last person's client ends nobody's session
  assert.match(src, /tokenNow\.current === token\) onAuthLost\(\)/);
});

// ---- the Accounts screen's handlers ----

/** `const <name> = ...` from a screen, evaluated with `scope` in reach. */
function lift(rel, name, scope) {
  const src = srcOf(rel);
  const at = src.indexOf(`\n  const ${name} = `) + 1;
  assert.ok(at > 0, `${name} not found in ${rel}`);
  const stop = src.slice(at).search(/\n {2}\}\)?;\n/);
  const body = src.slice(at, at + stop) + src.slice(at + stop).match(/\n {2}\}\)?;/)[0];
  return new Function(...Object.keys(scope),
    stripTypeScriptTypes(body) + `\nreturn ${name};`)(...Object.values(scope));
}
const A = { id: "acct-a", item_id: "item-a", name: "Fern checking",
            kind: "depository/checking", owner: null, bank_name: "Fern checking",
            balance_current: 100, aggregator: "manual",
            institution_name: "Manual", user_removed_at: null };
const B = { ...A, id: "acct-b", item_id: "item-b", name: "Moss savings",
            bank_name: "Moss savings" };

/** The screen with `sheet` open on `open`, as state a handler reads. */
function screen({ editing = null, removing = null, answer = async () => ({}) } = {}) {
  const st = { editing, removing, notice: null, calls: [], patched: [],
               removed: [], invalidated: [], alerts: [], mutated: [] };
  const setter = (k) => (v) => { st[k] = typeof v === "function" ? v(st[k]) : v; };
  const door = (name) => (...args) => { st.calls.push([name, ...args]);
                                        return answer(name, ...args); };
  st.scope = {
    useMutation: (o) => ({ ...o, isPending: false,
                           mutate: (v) => st.mutated.push(v), reset() {} }),
    client: new Proxy({}, { get: (_t, k) => door(k) }),
    qc: { invalidateQueries: ({ queryKey }) => st.invalidated.push(queryKey[0]) },
    editing, removing, rmMode: "disconnect", primary: null,
    excludedSet: new Set(),
    sheetNow: { current: (removing ?? editing)?.id ?? null },
    setEditing: setter("editing"), setRemoving: setter("removing"),
    setNotice: (text, bad = false) => { st.notice = { text, bad }; },
    patchList: (_q, _k, _l, hit, p) =>
      st.patched.push(...[A, B].filter(hit).map((x) => [x.id, p])),
    removeFromList: (_q, _k, _l, hit) =>
      st.removed.push(...[A, B].filter(hit).map((x) => x.id)),
    patchQuery: () => {}, errText: (e) => e.message,
    Alert: { alert: (...a) => st.alerts.push(a) },
    isManual: () => true, owedKind: () => false,
    parseMoneyDraft: Number, classifyChange: () => null,
    accountRemoveMoved: pure.accountRemoveMoved,
    accountRemoveNote: pure.accountRemoveNote,
    keptRowsQuestion: pure.keptRowsQuestion,
    purgeKeptRows: pure.purgeKeptRows,
  };
  return st;
}
const KEPT = { status: 409, message: "refused", body: {
  error: "kept_rows_unconfirmed", detail: "3 imported rows on this account" } };

test("a removal acts on the account it was confirmed for, whatever sheet is open",
  async () => {
    const st = screen({ removing: B });
    const remove = lift(ACCOUNTS, "remove", st.scope);
    await remove.mutationFn({ a: A, mode: "purge", forceKept: false });
    assert.deepEqual(st.calls, [["accountRemove", A.id, "purge", false]]);
  });

test("\"Delete anyway\" re-sends the removal the question was about", () => {
  // another account's sheet is open, or none, by the time the refusal lands
  for (const removing of [B, null]) {
    const st = screen({ removing });
    const remove = lift(ACCOUNTS, "remove", st.scope);
    remove.onError(KEPT, { a: A, mode: "purge", forceKept: false });
    const [, text, buttons] = st.alerts[0];
    assert.ok(text.includes(A.name), "the question names its account");
    buttons.find((b) => b.text === "Delete anyway").onPress();
    assert.deepEqual(st.mutated, [{ a: A, mode: "purge", forceKept: true }]);
  }
});

test("a removal that lands late leaves the sheet opened since alone", () => {
  const st = screen({ removing: B });
  const remove = lift(ACCOUNTS, "remove", st.scope);
  remove.onSuccess({ note: "Deleted." }, { a: A, mode: "purge",
                                           forceKept: false });
  assert.equal(st.removing, B);
  assert.deepEqual(st.removed, [A.id]);
  // its own sheet still closes
  const own = screen({ removing: A });
  lift(ACCOUNTS, "remove", own.scope).onSuccess({ note: "Deleted." },
    { a: A, mode: "purge", forceKept: false });
  assert.equal(own.removing, null);
});

test("a refused disconnect re-reads what it may already have disconnected", () => {
  const st = screen({ removing: A });
  lift(ACCOUNTS, "remove", st.scope).onError(
    { status: 409, message: "Disconnected, but the local data was not deleted" },
    { a: A, mode: "disconnect_purge", forceKept: false });
  for (const k of ["connections", "accounts", "me"])
    assert.ok(st.invalidated.includes(k), k);
  // the open sheet says it; the page under the sheet would hide it
  assert.equal(st.notice, null);
  const moved = screen({ removing: null });
  lift(ACCOUNTS, "remove", moved.scope).onError(
    { status: 409, message: "a sync is running" },
    { a: A, mode: "purge", forceKept: false });
  assert.equal(moved.notice.bad, true);
  assert.ok(moved.notice.text.includes(A.name));
});

const FORM = { name: "Fern everyday", owner: "", kind: A.kind, primary: null,
               excl: null, bal: "" };

test("a save writes and patches the account it was pressed on", async () => {
  const st = screen({ editing: B });
  const save = lift(ACCOUNTS, "save", st.scope);
  await save.mutationFn({ a: A, form: FORM });
  assert.deepEqual(st.calls, [["accountRename", A.id, FORM.name]]);
  save.onSuccess(null, { a: A, form: FORM });
  assert.deepEqual(st.patched.map(([id]) => id), [A.id]);
  assert.equal(st.editing, B, "the form opened since keeps what was typed");
  const own = screen({ editing: A });
  lift(ACCOUNTS, "save", own.scope).onSuccess(null, { a: A, form: FORM });
  assert.equal(own.editing, null);
});

test("a hide that lands after its sheet closed is still applied", async () => {
  for (const editing of [B, null]) {
    const st = screen({ editing });
    const hide = lift(ACCOUNTS, "setHidden", st.scope);
    await hide.mutationFn({ a: A, hidden: true });
    assert.deepEqual(st.calls, [["accountSetHidden", A.id, true]]);
    hide.onSuccess({ note: "Hidden." }, { a: A, hidden: true });
    assert.deepEqual(st.patched.map(([id]) => id), [A.id]);
    assert.equal(st.editing, editing);
    assert.ok(st.invalidated.includes("accounts"));
  }
});

test("a save or hide refused after its sheet closed is said on the page", () => {
  for (const [name, v] of [["save", { a: A, form: FORM }],
                           ["setHidden", { a: A, hidden: true }]]) {
    const st = screen({ editing: B });
    lift(ACCOUNTS, name, st.scope).onError(new Error("offline"), v);
    assert.deepEqual(st.notice, { text: `${A.name}: offline`, bad: true }, name);
    const own = screen({ editing: A });
    lift(ACCOUNTS, name, own.scope).onError(new Error("offline"), v);
    assert.equal(own.notice, null, `${name}: its own sheet says it`);
  }
});

test("an account's sheet opens without the last one's refusal", () => {
  const st = screen();
  const reset = [];
  const m = (name, isPending) => ({ isPending, reset: () => reset.push(name) });
  const open = lift(ACCOUNTS, "openEditor", { ...st.scope, save: m("save", false),
    setHidden: m("setHidden", false), reconnect: m("reconnect", false),
    linkAct: m("linkAct", true) });
  open(B);
  assert.equal(st.editing, B);
  // one still in flight keeps its handlers
  assert.deepEqual(reset.sort(), ["reconnect", "save", "setHidden"]);
});

test("each account sheet shows its own refusals inside itself", () => {
  const src = srcOf(ACCOUNTS);
  const editor = src.slice(src.indexOf("<Modal visible={!!editing}"),
                           src.indexOf("<Modal visible={!!removing}"));
  const ladder = src.slice(src.indexOf("<Modal visible={!!removing}"),
                           src.indexOf("<Modal visible={adding}"));
  for (const m of ["save", "setHidden", "linkAct", "reconnect"])
    assert.ok(editor.includes(`errText(${m}.error)`), m);
  assert.ok(ladder.includes("errText(remove.error)"));
});

test("only the owner is offered the bank's shared-accounts list", () => {
  const src = srcOf(ACCOUNTS);
  const at = src.lastIndexOf("{owner &&", src.indexOf("edit connected accounts ↗"));
  assert.ok(at >= 0);
  const door = src.slice(at, src.indexOf("edit connected accounts ↗"));
  assert.match(door, /^\{owner && editing\?\.aggregator === "plaid"/);
  assert.ok(!door.includes("catch"), "its refusals go through the shared path");
});

// ---- a bank that needs a hand has a way to give it one ----

test("a connection's repair: sign in again, share accounts, or link afresh", () => {
  const fix = (c) => pure.bankFix({ aggregator: "plaid", status: "ok", ...c });
  assert.equal(fix({ status_kind: "ok" }), null);
  assert.equal(fix({ status_kind: "reauth", status: "error:ITEM_LOGIN_REQUIRED" }),
               "fix");
  assert.equal(fix({ status_kind: "attention", status: "error:X" }), "fix");
  assert.equal(fix({ status_kind: "reauth", status: "new_accounts" }), "share");
  assert.equal(fix({ status_kind: "gone", status: "plaid-gone" }), "reconnect");
  assert.equal(fix({ status_kind: "gone", status: "reaped" }), "reconnect");
  // linked again since: history, not work
  assert.equal(fix({ status_kind: "gone", status: "reaped", replaced: true }), null);
  // a bank that is down clears by itself; another feed has its own doors
  assert.equal(fix({ status_kind: "retrying", status: "stale" }), null);
  assert.equal(fix({ status_kind: "reauth", aggregator: "mx" }), null);
  // a server too old to class the status
  assert.equal(fix({ status: "reaped" }), "reconnect");
  assert.equal(fix({ status: "error:X" }), "fix");
});

test("a bank restored from an export says so, and never that its first sync is running", () => {
  const c = { aggregator: "plaid", status: "restored", status_kind: "gone",
              last_ok: null };
  assert.equal(pure.bankFix(c), "reconnect");
  assert.equal(pure.connectionStateWords(c), "restored from an export — link it again");
  assert.equal(pure.lastPullWords(c, () => "2h ago"), "not synced yet");
  assert.equal(pure.lastPullWords({ ...c, status: "ok", status_kind: "ok" }, () => "2h ago"),
               pure.FIRST_SYNC_RUNNING);
  assert.equal(pure.lastPullWords({ ...c, last_ok: "2026-10-16T10:00:00Z" }, () => "2h ago"),
               "synced 2h ago");
  // every list of linked banks reads that one line
  for (const rel of [HUB, WELCOME, WEB_HUB])
    assert.ok(srcOf(rel).includes("lastPullWords(c, ago)"), rel);
  // with no credential there is nothing for the accounts checklist to edit
  const src = srcOf(ACCOUNTS);
  const at = src.lastIndexOf("{owner &&", src.indexOf("edit connected accounts ↗"));
  assert.ok(src.slice(at, src.indexOf("edit connected accounts ↗")).includes('!== "restored"'));
});

test("the Accounts list and the Connect screen both offer the repair", () => {
  assert.match(srcOf(ACCOUNTS), /connections \?\? \[\]\)\.filter\(bankFix\)/);
  const hub = srcOf(HUB);
  const row = hub.slice(hub.indexOf("{linked.map((c) => {"),
                        hub.indexOf("Bring your own data"));
  assert.ok(row.includes("bankFix(c)") && row.includes("fix.mutate(c)"));
});

test("the account pill calls a refused sign-in expired for every bank feed", () => {
  const src = srcOf(ACCOUNTS);
  const from = src.indexOf("const loginExpired =") + "const loginExpired =".length;
  const expired = new Function("kind", "st0",
    `return ${src.slice(from, src.indexOf(";", from))}`);
  // MX, SimpleFIN and Coinbase store no Plaid code
  assert.equal(expired("reauth", "error:LoginRequired"), true);
  assert.equal(expired("attention", "error:ConnectionLost"), false);
  // a server too old to class the status
  assert.equal(expired("attention", "error:ITEM_LOGIN_REQUIRED"), true);
});

const WEB = "../../webapp/src/";
const flat = (rel) => srcOf(rel).replace(/"\s*\+\s*"/g, "").replace(/\s+/g, " ");

test("a reconnect names the removed connection it replaces", async () => {
  native.browser = "opened";
  const c = bank("tok-again");
  const asked = [];
  const start = c.plaidLinkStart;
  c.plaidLinkStart = async (...a) => { asked.push(a); return start(); };
  await plaid.startPlaidLink(c, null, { kind: "add", againFor: "gone-1" },
                             () => {});
  await turns();
  assert.deepEqual(asked, [["", false, "", "gone-1"]]);
  plaid.resetPendingLinks();
  assert.match(srcOf(ACCOUNTS), /plaid\("", false, "", itemId!\)/);
  assert.match(srcOf(HUB), /link\.mutate\(c\.id\)/);
  assert.match(srcOf(WEB_HUB), /opts\.againFor \?\? ""\)/);
});

test("a bank disconnected while its sign-in was open is not called reconnected", () => {
  const out = plaid.linkOutcomeLine(
    { kind: "update_failed", error: "archived" }, "fix");
  assert.equal(out.ok, false);
  assert.equal(out.text, plaid.DISCONNECTED_MEANWHILE);
  assert.ok(flat(WEB_HUB).includes(plaid.DISCONNECTED_MEANWHILE));
});

test("a removed bank linked again since is offered no other link", () => {
  for (const [rel, door] of [
    [ACCOUNTS, "{owner && reaped && !conn?.replaced && ("],
    [WEB + "pages/Accounts.tsx", "{reaped && !g.conn?.replaced && ("]]) {
    const src = srcOf(rel);
    assert.ok(src.includes(door), rel);
    assert.ok(src.indexOf("reconnect ↗", src.indexOf(door)) > 0, rel);
  }
  // nor more history, which only a live link can be relinked for
  assert.match(srcOf(WEB_HUB), /!bad && !gone && windowNarrower\(/);
  assert.match(srcOf(WELCOME), /const wider = !bad && !gone/);
});

test("a connection with no fix button shows the server's repair words", () => {
  for (const rel of [ACCOUNTS, HUB, WELCOME, WEB_HUB, WEB + "pages/Accounts.tsx",
                     WEB + "components/ManageAccounts.tsx"])
    assert.match(srcOf(rel), /repair_text/, rel);
});

test("the web account row names a refused sign-in for every feed", () => {
  const src = srcOf(WEB + "pages/Accounts.tsx");
  // a feed with no fix button still gets the pill, in the shared words
  assert.match(src, /const broken = [^;]*!plaidConn\s+&& \(kind === "reauth" \|\| kind === "attention"\);/);
  assert.match(src, /\{broken && \(\s+<>\{" "\}<span className="pill r">\{connectionPill\(g\.conn!\)\.text\}/);
  // and the way forward beside it, not in a tooltip
  assert.match(src, /<span className="sub">\{g\.conn\.repair_text\}<\/span>/);
  // the dot never reads out the stored error code
  assert.doesNotMatch(src, /title=\{conn\.status \?\?/);
});

test("deleting a script-fed account says the script brings it back", () => {
  const web = WEB + "components/RemoveAccountPanel.tsx";
  assert.ok(flat(web).includes(pure.SCRIPT_FED));
  for (const rel of [ACCOUNTS, web]) {
    assert.match(srcOf(rel), /a\.script \? SCRIPT_FED/, rel);
    assert.ok(flat(rel).includes("its next run brings both back without your changes."),
              rel);
  }
  // and is never offered a disconnect, which would not stop the script
  assert.match(srcOf(ACCOUNTS), /!a\.script && \["plaid", "mx"/);
});

test("the MX section reads the stored keys from the settings, not a first look", () => {
  const src = srcOf(HUB);
  const mx = src.slice(src.indexOf("function MxFlow("),
                       src.indexOf("function SimplefinFlow("));
  assert.ok(mx.includes("const saved = !!d?.mx_api_key_set;"));
  assert.ok(mx.includes('patchQuery(qc, ["settings"], { mx_api_key_set: true })'));
  assert.ok(mx.includes('patchQuery(qc, ["settings"], { mx_api_key_set: false })'));
});

// ---- the Import screen ----

test("an import waits for a history choice still being saved", () => {
  const src = srcOf(IMPORTS);
  assert.ok(src.includes("onBusy={setHistoryBusy}"));
  // the picker, and each card whose button sends rows to the server
  assert.match(src, /disabled=\{demo \|\| historyBusy \|\| escalate\.isPending/);
  for (const card of ["PlanReview", "MappingCard", "YnabAccountsCard"]) {
    assert.match(src, new RegExp(`<${card} [^>]*?saving=\\{historyBusy\\}`), card);
    const at = src.indexOf(`function ${card}(`);
    const body = src.slice(at, src.indexOf("\n}\n", at));
    assert.match(body, /disabled=\{saving \|\| /, card);
  }
});

function importScreen({ drop = null, submitted = null, assets = [],
                        inUse = [] } = {}) {
  const gone = [], sent = [];
  const noop = () => {};
  return { gone, sent, scope: {
    DocumentPicker: { getDocumentAsync: async () => ({ canceled: false, assets }) },
    drop, taxFiles: [], submitted: { current: submitted },
    inUse: { current: inUse },
    discardPicked: (uri) => gone.push(uri),
    setOutcome: noop, setMapping: noop, setTaxFiles: noop, setDrop: noop,
    isArchive: () => false, mayRestore: false, restore: { mutate: noop },
    escalate: { mutate: (v) => sent.push(v), variables: undefined },
    routeDrop: () => ({ nameTax: [] }), nextId: () => 2, isTaxDoc: () => false,
    handOffs: () => [], refresh: noop, YNAB_SEVERAL: /several/,
    qc: { invalidateQueries: noop } } };
}
const file = (n) => ({ uri: `cache/${n}`, name: n });

test("a new pick keeps the files a running import may still ask about", async () => {
  const files = [file("a.csv"), file("b.csv")];
  const drop = { uploaded: files, photos: [file("c.jpg")] };
  const during = importScreen({ drop, assets: [file("d.csv")],
    submitted: { jobId: "j1", decided: [], files } });
  await lift(IMPORTS, "pick", during.scope)();
  assert.deepEqual(during.gone, ["cache/c.jpg"]);
  const idle = importScreen({ drop, assets: [file("d.csv")] });
  await lift(IMPORTS, "pick", idle.scope)();
  assert.deepEqual(idle.gone, ["cache/a.csv", "cache/b.csv", "cache/c.jpg"]);
});

test("a new pick keeps the files of an import that is only starting", async () => {
  const files = [file("a.csv"), file("b.csv")];
  const drop = { uploaded: files, photos: [file("c.jpg")] };
  // pressed, not answered: no job is known yet
  const s = importScreen({ drop, assets: [file("d.csv")], inUse: files });
  await lift(IMPORTS, "pick", s.scope)();
  assert.deepEqual(s.gone, ["cache/c.jpg"]);
  // the job settled while the picker was open, and one file is on its way
  // to be mapped
  const open = importScreen({ drop, assets: [file("d.csv")],
    submitted: { jobId: "j1", files,
                 decided: [{ index: 1, account_id: "x", amount_sign: "bank" }] } });
  open.scope.DocumentPicker.getDocumentAsync = async () => {
    lift(IMPORTS, "bulkSettled", open.scope)({ job_id: "j1", files: [
      { index: 0, ok: true },
      { index: 1, ok: false, error: "import it alone to map them" }] });
    return { canceled: false, assets: [file("d.csv")] };
  };
  await lift(IMPORTS, "pick", open.scope)();
  assert.equal(open.sent[0].f, files[1]);
  assert.ok(!open.gone.includes("cache/b.csv"));
  // the press, not the answer, is what holds them
  assert.match(srcOf(IMPORTS), /onMutate: \(c\) => onStarting\(c\.uploaded\)/);
});

test("a settled import lets go of the replaced files, except the one it maps", () => {
  const files = [file("a.csv"), file("b.csv")];
  const job = { job_id: "j1", files: [
    { index: 0, ok: true },
    { index: 1, ok: false, error: "import it alone to map them" }] };
  const submitted = { jobId: "j1", files,
    decided: [{ index: 1, account_id: "x", amount_sign: "bank" }] };
  const s = importScreen({ submitted, drop: { uploaded: [file("d.csv")],
                                              photos: [] } });
  lift(IMPORTS, "bulkSettled", s.scope)(job);
  assert.equal(s.sent[0].f, files[1]);
  assert.deepEqual(s.gone, ["cache/a.csv"]);
  // still the drop on screen: its rows may be read or run again
  const same = importScreen({ submitted: { ...submitted },
                              drop: { uploaded: files, photos: [] } });
  lift(IMPORTS, "bulkSettled", same.scope)(job);
  assert.deepEqual(same.gone, []);
});

test("storing a tax document refreshes the stored list and the tax estimate", () => {
  for (const rel of [IMPORTS, "../../webapp/src/pages/Import.tsx"]) {
    const src = srcOf(rel);
    const at = src.indexOf("taxdocCommit(plan!.token");
    assert.ok(at >= 0, rel);
    const done = src.slice(at, src.indexOf("onError", at));
    for (const k of ["taxdoc-stored", "esttax"])
      assert.ok(done.includes(`queryKey: ["${k}"]`), `${rel}: ${k}`);
  }
});
