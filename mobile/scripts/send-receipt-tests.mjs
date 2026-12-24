// One photo, one id: every try of a receipt carries the id the photo was
// given when it was picked, a later launch's included; and a photo whose
// transaction is gone is offered as a receipt of its own, not deleted.
//
//   node --experimental-strip-types scripts/send-receipt-tests.mjs
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import test from "node:test";

const phone = globalThis.__phone = { asked: [], answers: [], notes: null,
                                     gone: [], ids: 0 };
const STUBS = {
  "react-native": `export const Alert = { alert: (title, body, buttons) => {
    const p = globalThis.__phone;
    p.asked.push(title);
    const say = p.answers.shift();
    buttons.find((b) => b.text === say).onPress(); } };`,
  "expo-crypto": `export const randomUUID = () =>
      "id-" + (globalThis.__phone.ids += 1);
    export const CryptoDigestAlgorithm = { SHA256: 1 };
    export const digestStringAsync = async () => "digest";`,
  "expo-secure-store": `const p = globalThis.__phone;
    export const WHEN_UNLOCKED_THIS_DEVICE_ONLY = 1;
    export const getItemAsync = async () => p.notes;
    export const setItemAsync = async (_k, v) => { p.notes = v; };
    export const deleteItemAsync = async () => { p.notes = null; };`,
  "expo-file-system/legacy": `export const cacheDirectory = "file:///c/";
    export const deleteAsync = async (u) => { globalThis.__phone.gone.push(u); };`,
  "./query": "const s = new AbortController().signal;"
    + "export const cacheEpochSignal = () => s;",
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
const { sendReceipt } = await import("../src/lib/send-receipt.ts");
const { ApiError } = await import("../src/lib/api.ts");
const { setUnlocked } = await import("../src/lib/lock-gate.ts");
setUnlocked(true);

const URI = "file:///c/ImagePicker/shot.jpg";
const shot = (more) => ({ uri: URI, name: "r.jpg", type: "image/jpeg",
                          size: 9, ...more });
/** A client whose doors take the next answer from `says`. */
function server(says) {
  const tries = [];
  const answer = (door, id, ok) => {
    tries.push([door, id, JSON.parse(phone.notes)[0].sendId]);
    const e = says.shift();
    if (e) throw e;
    return ok;
  };
  return { tries, current: { baseUrl: "https://books.example",
    authHeader: { Authorization: "Bearer t" },
    receiptUpload: async (...a) => answer("attach " + a[0], a[5], {}),
    receiptSnap: async (...a) => answer("snap", a[3], { id: "r1" }) } };
}
const fresh = (...answers) => Object.assign(phone,
  { asked: [], answers, notes: null, gone: [], ids: 0 });

test("every try of a photo carries its one id, written down before the first",
  async () => {
    fresh("Try again");
    const s = server([new TypeError("Network request failed")]);
    await sendReceipt(shot({ door: "snap" }), s, "t");
    assert.deepEqual(s.tries, [["snap", "id-1", "id-1"],
                               ["snap", "id-1", "id-1"]]);
    // the next photo has its own, and one offered at a later launch keeps
    // the id it was first sent with
    await sendReceipt(shot({ door: "snap" }), s, "t");
    await sendReceipt(shot({ door: "snap", sendId: "id-old" }), s, "t");
    assert.deepEqual(s.tries.slice(2).map((t) => t[1]), ["id-2", "id-old"]);
  });

const gone = () => new ApiError(400, "no such transaction",
  { error: "no_transaction", detail: "no such transaction" });
const place = { door: "attach", txnId: "t1", kind: "receipt" };

test("a photo whose transaction is gone is kept as a receipt of its own",
  async () => {
    fresh("Save as a receipt");
    const s = server([gone()]);
    assert.deepEqual(await sendReceipt(shot(place), s, "t"), { id: "r1" });
    assert.deepEqual(phone.asked, ["That transaction is gone"]);
    assert.deepEqual(s.tries.map((t) => t.slice(0, 2)),
                     [["attach t1", "id-1"], ["snap", "id-1"]]);
    assert.deepEqual(phone.gone, [URI], "let go only once stored");
  });

test("it is deleted only when the person discards it", async () => {
  fresh("Discard");
  const s = server([gone()]);
  await assert.rejects(sendReceipt(shot(place), s, "t"));
  assert.equal(s.tries.length, 1);
  assert.deepEqual(phone.gone, [URI]);
});

test("one that lands on its transaction asks nothing", async () => {
  fresh();
  assert.equal(await sendReceipt(shot(place), server([]), "t"), null);
  assert.deepEqual(phone.asked, []);
});
