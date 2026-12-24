// Small rules a phone screen and its web page share: each is run where it
// is plain code, and read out of the source where it is markup.
//
//   node --experimental-strip-types scripts/screens-agree-tests.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import * as wizard from "../src/components/wizard-logic.ts";
import * as pure from "../src/lib/pure.ts";

const srcOf = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");

// ---- banks a wider history choice does not reach ----
test("only a bank that can be relinked is named as short of history", () => {
  const bank = (over) => ({ aggregator: "plaid", status: "ok",
                            status_kind: "ok", history_months: 1, ...over });
  const short = (over) => wizard.shortOfHistory(bank(over), 12);
  assert.equal(short({}), true);
  assert.equal(short({ status: "error:X", status_kind: "reauth" }), true);
  // back from an export without its sign-in, or removed: there is no
  // "pull more history" on its row
  assert.equal(short({ status: "restored", status_kind: "gone" }), false);
  assert.equal(short({ status: "reaped", status_kind: "gone" }), false);
  // a server from before status_kind
  assert.equal(short({ status: "reaped", status_kind: undefined }), false);
  assert.equal(short({ aggregator: "mx" }), false);
  assert.equal(short({ history_months: 12 }), false);
});

test("both history choices list the banks by that rule", () => {
  for (const rel of ["../src/components/wizard-history.tsx",
                     "../../webapp/src/components/HistoryChoice.tsx"])
    assert.match(srcOf(rel),
      /const narrower = [\s\S]{0,120}shortOfHistory\(c, current\)/, rel);
  const body = (rel) => {
    const src = srcOf(rel);
    const at = src.indexOf("export function shortOfHistory");
    return src.slice(src.indexOf("return", at), src.indexOf("\n}", at))
      .replace(/\s+/g, " ");
  };
  assert.equal(body("../../webapp/src/components/HistoryChoice.tsx"),
               body("../src/components/wizard-logic.ts"));
});

// ---- a link that repeats a parameter ----
test("a payee repeated in a link opens the first one's history", () => {
  // expo-router hands a repeated parameter over as a list
  assert.equal(pure.routeText(["Lantern Goods", "Harbor Cafe"]),
               "Lantern Goods");
  assert.equal(pure.routeText("Lantern Goods"), "Lantern Goods");
  assert.equal(pure.routeText(undefined), "");
  assert.equal(pure.routeText([]), "");
  assert.equal(pure.billHistoryTitle(pure.routeText(["Lantern Goods", "x"])),
               "History — Lantern Goods");
  const src = srcOf("../src/app/bill-history.tsx");
  assert.match(src, /const payee = routeText\(sp\.payee\);/);
  assert.match(src, /const linked = routeText\(sp\.window\);/);
});

// ---- a payee's long ledger ----
test("a payee's history draws its rows in the same steps on both clients",
  () => {
    const steps = (rel) => {
      const src = srcOf(rel);
      return [/setShownTxns\] = useState\((\d+)\)/.exec(src)?.[1],
              /d\.txns\.slice\(0, shownTxns\)/.test(src),
              /setShownTxns\(\(n\) => n \+ (\d+)\)/.exec(src)?.[1],
              /show more — \{d\.txns\.length - shownTxns\} older rows/
                .test(src)];
    };
    const phone = steps("../src/app/bill-history.tsx");
    assert.deepEqual(phone, ["60", true, "120", true]);
    assert.deepEqual(steps("../../webapp/src/pages/BillsHistory.tsx"), phone);
  });

// ---- interest & fees paid ----
test("this year's interest and fees are labelled with this year", () => {
  for (const rel of ["../src/app/cashflow.tsx",
                     "../../webapp/src/pages/CashFlow.tsx"]) {
    const src = srcOf(rel);
    const card = src.slice(src.indexOf("function CashCosts("));
    assert.match(card, /\$\{r\.year[^}]*\} so far/, rel);
    // the newest charged year is not this year when nothing was charged
    assert.doesNotMatch(card.slice(0, 6000), /by_year\[0\]/, rel);
  }
});

// ---- a refused save in the web's account editor (the phone's sheet stays) ----
test("a failed save leaves the account editor open and is never drawn green",
  () => {
    const page = srcOf("../../webapp/src/pages/Accounts.tsx");
    const editor = page.slice(page.indexOf("function EditRow("),
                              page.indexOf("function ConnectCard("));
    const links = page.slice(page.indexOf("function LinkControls("),
                             page.indexOf("function EditRow("));
    const remove = srcOf("../../webapp/src/components/RemoveAccountPanel.tsx");
    for (const [name, src] of [["editor", editor], ["links", links],
                               ["remove", remove]])
      // onDone closes the editor: a failure never goes through it
      assert.doesNotMatch(src, /onDone\(\s*errText/, name);
    for (const src of [editor, remove])
      assert.match(src, /\{err && <Note tone="bad"/);
    // elsewhere on the page a failure is told apart from a result
    for (const [, args] of page.matchAll(/onDone\(errText\(e\)([^;\n]*)\)/g))
      assert.match(args, /, true/, args);
    assert.match(page, /if \(!bad\) setEditId\(null\)/);
    assert.match(page, /notice\.bad \? "var\(--red\)" : "var\(--green\)"/);
  });

// ---- the assistant's log: page 1 moves under the older pages ----
import * as phoneLog from "../src/lib/answer-pure.ts";
const webLog = await import("../../webapp/src/assistantlog.ts")
  .catch(() => ({}));

const T = (n, over = {}) => ({ id: `t${n}`, thread_id: `t${n}`,
  asked_at: `2026-12-01T10:${String(n).padStart(2, "0")}:00Z`, ...over });
const pageOf = (turns, more = true) => ({ turns, more });
const ids = (turns) => turns && turns.map((t) => t.id);

for (const [side, log] of [["phone", phoneLog], ["web", webLog]]) {
  test(`${side}: the turn a new question pushes off page 1 is kept`, () => {
    const was = pageOf([T(9), T(8), T(7)]);
    assert.deepEqual(ids(log.fellOffPage(was, pageOf([T(10), T(9), T(8)]),
                                         new Set())), ["t7"]);
    // two rows of one instant: the page's last row is told by its id
    const twin = T(8, { id: "t7z", thread_id: "t7z" });
    assert.deepEqual(ids(log.fellOffPage(pageOf([T(9), T(8), twin]),
      pageOf([T(10), T(9), T(8)]), new Set())), ["t7z"]);
  });

  test(`${side}: a turn removed from page 1 is not brought back`, () => {
    const was = pageOf([T(9), T(8), T(7)]);
    // removed elsewhere: the page reaches past where it was
    assert.deepEqual(ids(log.fellOffPage(was, pageOf([T(9), T(7), T(6)]),
                                         new Set())), []);
    // removed here as a new question pushed the page along
    assert.deepEqual(ids(log.fellOffPage(was, pageOf([T(10), T(9), T(8)]),
                                         new Set(["t7"]))), []);
    // the log was cleared, or is all on this page
    assert.deepEqual(ids(log.fellOffPage(was, pageOf([], false),
                                         new Set())), []);
    assert.deepEqual(ids(log.fellOffPage(undefined, was, new Set())), []);
  });

  test(`${side}: a page that no longer meets the old one starts over`, () => {
    assert.equal(log.fellOffPage(pageOf([T(3), T(2), T(1)]),
      pageOf([T(9), T(8), T(7)]), new Set()), null);
  });
}

test("both assistants join the pages that way, and drop a page read before a clear",
  () => {
    for (const rel of ["../src/app/assistant.tsx",
                       "../../webapp/src/pages/Assistant.tsx"]) {
      const src = srcOf(rel);
      assert.match(src, /fellOffPage\(seenPage, page, dropped\.current\)/, rel);
      assert.match(src, /dropped\.current\.add\(threadId\)/, rel);
      const clear = src.slice(src.indexOf("const clear = useMutation"),
                              src.indexOf("const more = useMutation"));
      assert.match(clear, /logRead\.current \+= 1/, rel);
      assert.match(src.slice(src.indexOf("const more = useMutation")),
        /if \(ctx\.read !== logRead\.current\) return;/, rel);
    }
  });

// ---- a household with two businesses ----
const bizPages = { phone: srcOf("../src/app/business.tsx"),
                   web: srcOf("../../webapp/src/pages/Business.tsx") };

test("switching business starts every form of the page afresh", () => {
  // what a page holds for one business (an open form, a typed name) would
  // otherwise be saved onto the other
  assert.match(bizPages.web, /<EntityDetail key=\{entity\.id\} /);
  for (const tab of ["Overview", "ReviewQueue", "Books", "Tax",
                     "ReceiptsTab", "SettingsTab"])
    assert.match(bizPages.phone,
                 new RegExp(`<${tab} key=\\{entity\\.id\\} entity`), tab);
  // the typed name of a permanent delete belongs to one business
  assert.match(bizPages.web, /<DeleteForeverCard key=\{nuking\}/);
  // a link to another business's guided setup
  assert.match(srcOf("../../webapp/src/pages/BusinessSetup.tsx"),
               /<BusinessWizard key=\{params\.get\("entity"\)/);
  assert.match(srcOf("../src/app/business-wizard.tsx"),
               /<BusinessWizard key=\{p\.resume/);
});

test("the figures a cost moves are the same list on both clients", () => {
  const keys = (src, at) => {
    const from = src.slice(src.indexOf(at));
    return [...from.slice(0, from.indexOf(";"))
      .matchAll(/"([a-z-]+)"/g)].map((x) => x[1]).sort();
  };
  const web = keys(bizPages.web.slice(
    bizPages.web.indexOf("const costFiguresMoved")), "for (const k of");
  assert.deepEqual(web, ["balancesheet", "biz-suggestions", "entity",
                         "equity", "esttax", "pnl"]);
  assert.deepEqual(keys(srcOf("../src/lib/cache.ts"),
                        "export const costFigureKeys"), web);
});

test("a business section whose read failed says so, in the same words", () => {
  for (const what of ["the balance sheet", "the owner equity",
                      "the mileage log", "the members", "the tax estimate"])
    for (const [side, src] of Object.entries(bizPages))
      assert.ok(src.includes(`what="${what}"`), `${side}: ${what}`);
  // the web's tax tab has its own estimate card beside the overview's
  assert.equal(bizPages.web.split('what="the tax estimate"').length, 3);
});

test("only an archived business is labelled archived", () => {
  for (const [side, src] of Object.entries(bizPages))
    assert.match(src, /entity\.status !== "active" &&[\s(]*<[^>]*archived · read-only|entity\.status !== "active" &&\s*<span className="pill m">archived · read-only/, side);
});
