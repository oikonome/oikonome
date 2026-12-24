// Asking the assistant: the rules both apps follow before a question is
// sent and when its answer does not come back.
//
//   node --experimental-strip-types scripts/assistant-ask-tests.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import * as phone from "../src/lib/assistant-ask.ts";
import * as web from "../../webapp/src/assistantask.ts";

const srcOf = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const SCREENS = ["../src/app/assistant.tsx",
                 "../../webapp/src/pages/Assistant.tsx"];

test("the web and the phone hold the same rules", () => {
  const body = (rel) => srcOf(rel).replace(/^import .*;\n/gm, "");
  assert.equal(body("../src/lib/assistant-ask.ts"),
               body("../../webapp/src/assistantask.ts"));
});

test("the limit is the server's", () => {
  const py = srcOf("../../server/oikonome/engine/assistant.py");
  assert.equal(phone.QUESTION_MAX,
               Number(/^QUESTION_MAX = (\d+)$/m.exec(py)[1]));
});

for (const [side, x] of [["phone", phone], ["web", web]]) {
  test(`${side}: a question past the limit says so instead of being cut`, () => {
    assert.equal(x.tooLong("x".repeat(1000)), null);
    assert.equal(x.tooLong(`  ${"x".repeat(1000)}\n`), null);
    assert.match(x.tooLong("x".repeat(1204)), /^1,204 characters.*1,000/);
    // the server counts characters, not UTF-16 halves
    assert.equal(x.tooLong("\u{1F600}".repeat(1000)), null);
  });
}

for (const [side, x] of [["phone", phone], ["web", web]]) {
  const sent = Date.parse("2026-03-02T15:00:00Z");
  const at = (s) => new Date(sent + s * 1000).toISOString();
  const page = Object.assign(new Error("524: an error page"), { status: 524 });
  const me = "Sam@example.test";
  const turn = (over) => ({ id: "t1", thread_id: "t1", question: "coffee?",
                            asked_at: at(120), asked_by: "sam@example.test",
                            ...over });

  test(`${side}: an answer that outlasts its request is found in the log`, () => {
    const watch = x.watchFor(page, sent, sent + 100_000, at(-60));
    assert.equal(watch.slow, true);
    const row = { q: "coffee?", thread: null, watch };
    assert.equal(x.answerFor(row, [turn()], me).id, "t1");
    // the same words answered before this was sent, another question, and
    // a follow-up elsewhere are not it
    assert.equal(x.answerFor(row, [turn({ asked_at: at(-60) }),
      turn({ question: "tea?" }), turn({ thread_id: "t0" })], me), undefined);
    // a follow-up lands in its own conversation only
    const next = { ...row, thread: "t0" };
    assert.equal(x.answerFor(next, [turn()], me), undefined);
    assert.equal(x.answerFor(next, [turn({ thread_id: "t0" })], me).id, "t1");
    // a log not read yet: an old answer to the same words is still old
    const blind = { ...row, watch: x.watchFor(page, sent, sent + 100_000) };
    assert.equal(x.answerFor(blind, [turn({ asked_at: at(-86400) })], me), undefined);
    assert.ok(x.answerFor(blind, [turn()], me));
  });

  test(`${side}: a log that cannot be read ends the wait too`, () => {
    const row = { q: "coffee?", thread: null,
                  watch: x.watchFor(page, sent, sent + 100_000, at(-60)) };
    const over = sent + x.ANSWER_WAIT_MS;
    const broken = Object.assign(new Error("500: x"), { status: 500 });
    let rows = [row];
    // while an answer may still come, a failed read says nothing
    assert.equal(x.missedRead(rows, broken, over - 1), rows);
    // past that, a minute of failed reads is enough, however long it slept
    rows = x.missedRead(rows, broken, over + 3_600_000);
    assert.ok(rows[0].watch);
    rows = x.missedRead(rows, broken, over + 3_600_000 + 59_000);
    assert.ok(rows[0].watch);
    rows = x.missedRead(rows, broken, over + 3_600_000 + 60_000);
    assert.equal(rows[0].watch, undefined);
    // a read still hanging counts the same: there is no error to show yet
    const hung = x.missedRead([row], null, over);
    assert.equal(x.missedRead(hung, null, over + 60_000)[0].watch, undefined);
    // a server that keeps no log has nowhere for the answer to land
    const none = Object.assign(new Error("404: x"), { status: 404 });
    assert.equal(x.missedRead([row], none, sent + 100_000)[0].watch, undefined);
  });

  test(`${side}: another member's answer to the same words is not mine`, () => {
    const row = { q: "coffee?", thread: null,
                  watch: x.watchFor(page, sent, sent + 100_000, at(-60)) };
    const theirs = turn({ asked_by: "alex@example.test" });
    assert.equal(x.answerFor(row, [theirs], me), undefined);
    assert.equal(x.answerFor(row, [theirs, turn({ id: "t2", thread_id: "t2" })],
                             me).id, "t2");
    // who is asking is not known yet: nothing is matched, and nothing ends
    assert.equal(x.answerFor(row, [turn()], undefined), undefined);
    const rows = [row];
    assert.equal(x.endWatches(rows, [turn()], undefined,
                              sent + x.ANSWER_WAIT_MS), rows);
  });

  test(`${side}: only an answer that may still come is waited for`, () => {
    const late = sent + 100_000;
    const err = (status, over) =>
      Object.assign(new Error(`${status}: x`), { status, ...over });
    // the server's own refusals and failures are answers
    for (const s of [400, 404, 429, 500, 502, 503])
      assert.equal(x.watchFor(err(s), sent, late), undefined, String(s));
    // a proxy that gave up, or a connection that dropped
    for (const e of [err(504, { restarting: true }), err(408), page,
                     new TypeError("Failed to fetch")])
      assert.equal(x.watchFor(e, sent, late).slow, true, e.message);
    // the app gone, or no connection at all: said as a failure, watched too
    assert.equal(x.watchFor(err(502, { restarting: true }), sent, late).slow, false);
    assert.equal(x.watchFor(new TypeError("Failed to fetch"), sent,
                            sent + 500).slow, false);
  });

  test(`${side}: the wait ends after the longest an ask can take`, () => {
    const py = srcOf("../../server/oikonome/engine/assistant.py");
    const n = (name) => Number(new RegExp(`^${name} = (\\d+)$`, "m").exec(py)[1]);
    assert.ok(x.ANSWER_WAIT_MS > 1000 * n("_HOP_TIMEOUT")
              * (n("MAX_TOOL_HOPS") + 1 + n("_FINAL_RETRIES")));
    const rows = [{ key: 1, watch: x.watchFor(page, sent, sent + 100_000) },
                  { key: 2 }];
    assert.equal(x.endWatches(rows, [], me, sent + 100_000), rows);
    assert.deepEqual(x.endWatches(rows, [], me, sent + x.ANSWER_WAIT_MS)
      .map((r) => r.watch), [undefined, undefined]);
  });

  test(`${side}: a device that slept past the wait still finds its answer`, () => {
    // the answer was kept while nobody was looking: the read that would
    // end the wait is the one that carries it
    const row = { q: "coffee?", thread: null,
                  watch: x.watchFor(page, sent, sent + 100_000, at(-60)) };
    const woke = sent + 3 * x.ANSWER_WAIT_MS;
    const rows = [row];
    assert.equal(x.endWatches(rows, [turn()], me, woke), rows);
    assert.equal(x.endWatches(rows, [], me, woke)[0].watch, undefined);
  });
}

test("both apps watch the log for a late answer", () => {
  for (const rel of SCREENS) {
    const src = srcOf(rel);
    assert.match(src, /const watch = watchFor\(e, /, rel);
    assert.match(src, /answerFor\(p, page\.turns, email\)/, rel);
    // a wait ends on what a read begun after it says, never on the clock
    assert.match(src, /const from = Date\.now\(\);\s+const r = await history\.refetch\(\);/, rel);
    assert.match(src, /missedRead\(p, null, Date\.now\(\)\)/, rel);
    assert.match(src, /missedRead\(p, r\.error, Date\.now\(\)\)/, rel);
    assert.match(src, /r\.isSuccess && r\.dataUpdatedAt >= from/, rel);
    assert.match(src, /endWatches\(p, r\.data\.turns, emailRef\.current, from\)/, rel);
  }
});

test("a hidden web tab does not read the log, and reads it once shown", () => {
  const src = srcOf("../../webapp/src/pages/Assistant.tsx");
  assert.match(src, /const look = async \(\) => \{\s+if \(document\.hidden\) return;/);
  assert.match(src, /addEventListener\("visibilitychange", seen\)/);
  assert.match(src, /removeEventListener\("visibilitychange", seen\)/);
});

test("an answer landing after the web page was left does not reopen it", () => {
  const src = srcOf("../../webapp/src/pages/Assistant.tsx");
  assert.match(src, /const show = \(key: string \| null\) => \{\s+if \(!here\.current\) return;/);
  // set before the effects that open a conversation on arrival
  assert.ok(src.indexOf("here.current = true") < src.indexOf("show(NEW)"));
});

test("neither app sends a question past the limit, nor clips it", () => {
  for (const rel of SCREENS) {
    const src = srcOf(rel);
    assert.match(src, /if \(v && who && !tooLong\(v\) && !ask\.isPending\)/, rel);
    assert.match(src, /\{long && <Note/, rel);
    assert.doesNotMatch(src, /maxLength/, rel);
  }
});

for (const [side, x] of [["phone", phone], ["web", web]]) {
  test(`${side}: a question waited for outlives the screen that asked it`, () => {
    let told = 0;
    const off = x.onAsks(() => { told += 1; });
    x.setAsks((p) => [...p, { key: 1, q: "coffee?", thread: null }]);
    off();
    // no screen is up: its request fails, and the row says so on return
    x.setAsks((p) => p.map((r) => ({ ...r, err: "gone" })));
    assert.equal(told, 1);
    assert.deepEqual(x.asksNow(), [{ key: 1, q: "coffee?", thread: null, err: "gone" }]);
    // the next person to sign in here is not shown it
    x.forgetAsks();
    assert.deepEqual(x.asksNow(), []);
    // and a late failure of a forgotten question brings nothing back
    x.setAsks((p) => p.map((r) => ({ ...r, err: "late" })));
    assert.deepEqual(x.asksNow(), []);
  });
}

test("both apps keep the questions outside the screen, until sign-out", () => {
  for (const rel of SCREENS)
    assert.match(srcOf(rel), /useSyncExternalStore\(onAsks, asksNow\)/, rel);
  const app = srcOf("../../webapp/src/App.tsx");
  const lost = app.slice(app.indexOf("const onLost ="), app.indexOf('"oiko-auth-lost"'));
  assert.match(lost, /forgetAsks\(\)/);
  const query = srcOf("../src/lib/query.ts");
  assert.match(query.slice(query.indexOf("function wipeQueryCache")), /forgetAsks\(\)/);
});

for (const [side, x] of [["phone", phone], ["web", web]]) {
  test(`${side}: a question out is shown to the person who asked it alone`, () => {
    const owner = x.askerOf({ tenant_id: "h1", email: "Sam@example.test" });
    const viewer = x.askerOf({ tenant_id: "h1", email: "alex@example.test" });
    assert.equal(owner, x.askerOf({ tenant_id: "h1", email: "sam@example.test" }));
    assert.notEqual(owner, viewer);
    assert.notEqual(owner, x.askerOf({ tenant_id: "h2", email: "sam@example.test" }));
    assert.equal(x.askerOf(undefined), undefined);
    const row = { key: 1, by: owner, q: "coffee?", thread: null };
    x.setAsks(() => [row]);
    assert.deepEqual(x.asksOf(x.asksNow(), owner), [row]);
    // someone else signed in here, or who it is is not known yet
    assert.deepEqual(x.asksOf(x.asksNow(), viewer), []);
    assert.deepEqual(x.asksOf(x.asksNow(), undefined), []);
    // not known yet forgets nothing; someone else does
    x.keepAsksOf(undefined);
    x.keepAsksOf(owner);
    assert.deepEqual(x.asksNow(), [row]);
    x.keepAsksOf(viewer);
    assert.deepEqual(x.asksNow(), []);
  });
}

test("both apps show and keep only the current person's questions", () => {
  for (const rel of SCREENS) {
    const src = srcOf(rel);
    assert.match(src, /useMemo\(\(\) => asksOf\(asks, who\), \[asks, who\]\)/, rel);
    // nothing is sent that could not be told apart later
    assert.match(src, /if \(v && who && !tooLong/, rel);
    // and a log read for one person settles nothing for the next
    assert.match(src, /if \(asker !== whoRef\.current\) return;/, rel);
  }
  for (const rel of ["../../webapp/src/App.tsx", "../src/app/assistant.tsx"])
    assert.match(srcOf(rel), /useEffect\(\(\) => \{ keepAsksOf\(who\); \}, \[who\]\);/, rel);
});
