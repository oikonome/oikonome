// A picked photo that could not be sent: kept only while the person is
// offered it again, and never past the session.
//
//   node --experimental-strip-types scripts/send-picked-tests.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { ApiError } from "../src/lib/api.ts";
import { setUnlocked } from "../src/lib/lock-gate.ts";
import { alreadyTold, canSendAgain, chargeGone, FileRefused, sendPicked }
  from "../src/lib/send-picked.ts";

setUnlocked(true);
const spin = async () => {
  for (let i = 0; i < 20; i += 1) await new Promise((r) => setImmediate(r));
};
// a refusal in the app's own words, as parseError builds one
const refused = (status, detail, more = {}) =>
  new ApiError(status, detail, { detail, ...more });
const readOnly = () => new ApiError(402, "this account is read-only");

function run({ fails, answers = [], ask }) {
  const epoch = new AbortController();
  const seen = { noted: 0, sent: 0, asked: 0, onDisk: true, sentWithoutFile: false, lost: 0 };
  const done = sendPicked(async () => {
    seen.sent += 1;
    if (!seen.onDisk) seen.sentWithoutFile = true;
    const e = fails.shift();
    if (e) throw e;
    return "stored";
  }, { signal: epoch.signal,
       note: async () => { seen.noted += 1; assert.equal(seen.sent, 0); },
       ask: ask ?? (async () => { seen.asked += 1; return answers.shift(); }),
       lost: () => { seen.lost += 1; },
       discard: async () => { seen.onDisk = false; } });
  done.catch(() => {});
  return { seen, done, epoch };
}

test("a photo refused by a read-only account can be sent again, then is deleted",
  async () => {
    const { seen, done } = run({ fails: [readOnly(), readOnly()],
                                 answers: [true, true] });
    assert.equal(await done, "stored");
    assert.deepEqual(seen, { noted: 1, sent: 3, asked: 2, onDisk: false,
                             sentWithoutFile: false, lost: 0 });
  });

test("a session that ended says once that the photo was not kept", async () => {
  const e = new ApiError(401, "not signed in");
  const { seen, done } = run({ fails: [e] });
  await assert.rejects(done, (x) => x === e);
  assert.equal(seen.lost, 1);
  assert.equal(seen.onDisk, false);
  assert.equal(alreadyTold(e), true, "no second alert without the words");
  const words = readFileSync(new URL("../src/lib/ask-again.ts",
                                     import.meta.url), "utf8");
  assert.match(words, /The app did not keep this photo or file/);
});

test("declining deletes the photo and is not told twice", async () => {
  const e = readOnly();
  const { seen, done } = run({ fails: [e], answers: [false] });
  await assert.rejects(done, (x) => x === e);
  assert.equal(seen.onDisk, false);
  assert.equal(alreadyTold(e), true);
});

test("a question that went away unanswered keeps the photo and is not a decline",
  async () => {
    const e = readOnly();
    const { seen, done } = run({ fails: [e], answers: [null] });
    await assert.rejects(done, (x) => x === e);
    assert.equal(seen.onDisk, true);
    assert.equal(alreadyTold(e), false, "the door still says it failed");
  });

test("a refusal that would only repeat deletes the photo without an offer",
  async () => {
    for (const e of [refused(413, "receipt too large (5 MB max)"),
                     refused(400, "images or PDF only"),
                     new FileRefused("This file is over the limit")]) {
      const { seen, done } = run({ fails: [e] });
      await assert.rejects(done, (x) => x === e);
      assert.equal(seen.asked, 0);
      assert.equal(seen.onDisk, false);
      assert.equal(alreadyTold(e), false);
    }
    assert.equal(chargeGone(new ApiError(404, "")), false);
    assert.ok(canSendAgain(new TypeError("Network request failed")));
    assert.ok(canSendAgain(new ApiError(503, "")));
  });

test("any answer that does not name the photo's own fault keeps it",
  async () => {
    for (const e of [
      // the charge is gone, not the photo: marked, or an older server's words
      refused(400, "it left the ledger", { error: "no_transaction" }),
      refused(400, "no such transaction"), refused(404, "no such transaction"),
      // a lock another change held (a server that still calls it a conflict)
      refused(409, "another change to this account is in progress",
              { error: "busy" }),
      // room can be made, and the same photo sent again
      refused(413, "this household's file storage is full",
              { error: "storage_full" }),
      // a proxy's page, not the app's words: it never saw the photo
      new ApiError(404, ""), new ApiError(413, ""), new ApiError(400, ""),
      refused(403, "your role changed"), new ApiError(425, ""),
      new ApiError(502, ""), refused(503, "server busy"),
      // the reply could not be read, or the send broke off some other way
      new ApiError(200, "unreadable"), new Error("socket closed"),
      new TypeError("Network request failed")]) {
      const { seen, done } = run({ fails: [e], answers: [true] });
      assert.equal(await done, "stored", String(e));
      assert.deepEqual(seen, { noted: 1, sent: 2, asked: 1, onDisk: false,
                               sentWithoutFile: false, lost: 0 }, String(e));
    }
  });

test("signing out under the open offer deletes the photo", async () => {
  const { seen, done, epoch } = run({ fails: [readOnly()],
                                      ask: () => new Promise(() => {}) });
  await spin();
  assert.equal(seen.onDisk, true);
  epoch.abort();
  await assert.rejects(done);
  assert.equal(seen.onDisk, false);
  assert.equal(seen.sent, 1);
});

test("the offer waits for the unlock, and so does a tap made over the lock",
  async () => {
    let answer;
    setUnlocked(false);
    let asked = 0;
    const { seen, done } = run({ fails: [readOnly()], ask: () => {
      asked += 1; return new Promise((r) => { answer = r; }); } });
    await spin();
    assert.equal(asked, 0);
    setUnlocked(true);
    await spin();
    assert.equal(asked, 1);
    setUnlocked(false);
    answer(true);
    await spin();
    assert.equal(seen.sent, 1);
    setUnlocked(true);
    assert.equal(await done, "stored");
  });

test("a sign-out while the offer waits for the unlock deletes the photo",
  async () => {
    setUnlocked(false);
    const { seen, done, epoch } = run({ fails: [readOnly()] });
    await spin();
    epoch.abort();
    await assert.rejects(done);
    assert.equal(seen.asked, 0);
    assert.equal(seen.onDisk, false);
    setUnlocked(true);
  });

test("both receipt doors send this way, and a launch clears leftover picks",
  () => {
    const read = (f) => readFileSync(new URL(`../src/${f}`, import.meta.url),
                                     "utf8");
    assert.match(read("app/txn.tsx"), /useAttachReceipt\(/);
    assert.doesNotMatch(read("app/txn.tsx"), /receiptUpload\(/);
    assert.equal(read("lib/waiting.ts").match(/sendReceipt\(/g).length, 2);
    assert.doesNotMatch(read("lib/waiting.ts"), /receiptUpload\(|receiptSnap\(/);
    const door = read("lib/send-receipt.ts");
    assert.match(door, /sendPicked\(/);
    assert.match(door, /throw new FileRefused\(big\)/);
    assert.match(door, /lost: \(e\) => sayNotKept\(/);
    assert.match(door, /note: \(\) => noteUnsent\(p, /);
    assert.match(read("lib/session.tsx"), /sweepDownloads\(SHARE_GRACE_S, 0\)/);
  });

test("the saved message says where the receipt is: waiting, or on its charge",
  async () => {
    const { snapSavedText } = await import("../src/lib/pure.ts");
    assert.match(snapSavedText(null), /waits under More/);
    assert.match(snapSavedText("t1"), /already on its charge/);
    assert.doesNotMatch(snapSavedText("t1"), /wait/);
    // a server older than the field only ever stores a waiting one
    assert.equal(snapSavedText(undefined), snapSavedText(null));
  });
