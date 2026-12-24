// A link into the Transactions tab, followed twice: the real tab router
// decides what the screen's params are, and the screen's own module decides
// whether they are a new question.
//
//   node --experimental-strip-types scripts/ledger-link-tests.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";

import { ledgerLinkKey, takenLedgerLink } from "../src/lib/ledger-link.ts";

const require = createRequire(import.meta.url);
const routers = "../node_modules/expo-router/build/react-navigation/routers/";
const { TabRouter } = require(routers + "TabRouter.js");
const setParams = (key, params) =>
  ({ type: "SET_PARAMS", source: key, payload: { params } });

/** The tabs, with a Transactions screen that copies each new question. */
function app() {
  const router = TabRouter({});
  const opts = { routeNames: ["index", "transactions"], routeParamList: {},
                 routeGetIdList: {} };
  let state = router.getInitialState(opts);
  let seen;                      // the effect's last key
  const asked = [];              // questions copied into the filters
  const route = () => state.routes.find((r) => r.name === "transactions");
  const render = () => {
    const params = route().params ?? {};
    const key = ledgerLinkKey(params);
    if (key === seen) return;
    seen = key;
    if (key === null) return;
    asked.push(params.bucket ?? params.acct ?? "");
    if (!/[^|]/.test(key)) return;
    state = router.getStateForAction(
      state, setParams(route().key, takenLedgerLink()), opts);
    render();
  };
  const go = (name, params) => {
    state = router.getStateForAction(state,
      { type: "NAVIGATE", payload: { name, params } }, opts);
    render();
  };
  return { asked, go, route };
}

test("the same Today label opens its rows every time it is tapped", () => {
  const a = app();
  const food = () => ({ bucket: "food", y: "2026", m: "12" });
  a.go("transactions", food());
  // the person clears the chip there, goes back and taps it again
  a.go("index");
  a.go("transactions", food());
  a.go("index");
  a.go("transactions", { acct: "a1" });
  a.go("index");
  a.go("transactions", { acct: "a1" });
  assert.deepEqual(a.asked, ["food", "food", "a1", "a1"]);
});

test("the tab's own button leaves the filters as the person set them", () => {
  const a = app();
  a.go("transactions", { bucket: "food", y: "2026", m: "12" });
  a.go("index");
  // the tab bar navigates with the params the route already has
  a.go("transactions", a.route().params);
  assert.deepEqual(a.asked, ["food"]);
});

test("a link with no question after one with clears it", () => {
  const a = app();
  a.go("transactions", { bucket: "food", y: "2026", m: "12" });
  a.go("transactions", undefined);
  assert.deepEqual(a.asked, ["food", ""]);
});

test("the Transactions screen takes a link the way tested here", () => {
  const src = readFileSync(
    new URL("../src/app/(tabs)/transactions.tsx", import.meta.url), "utf8");
  assert.match(src, /const linkKey = ledgerLinkKey\(sp\);/);
  assert.match(src, /if \(linkKey === null\) return;/);
  assert.match(src, /navigation\.setParams\(takenLedgerLink\(\)/);
  // every param the screen reads is one the key tells apart and the mark
  // clears
  const cleared = Object.keys(takenLedgerLink());
  for (const [, k] of src.matchAll(/\bsp\.([a-z_]+)/g))
    assert.ok(cleared.includes(k), k);
});
