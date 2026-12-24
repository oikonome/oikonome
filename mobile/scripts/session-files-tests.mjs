// What the phone does with a file, an upload or a link once the session or
// the question it belonged to has changed: api.ts and the small modules
// behind it, run with the native modules stood in for.
//
//   node --experimental-strip-types scripts/session-files-tests.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import test from "node:test";

const native = globalThis.__files = {
  disk: new Map(), shared: [], cancelled: 0, finish: null, started: 0 };
const STUBS = {
  "expo-file-system/legacy": `
    const n = globalThis.__files;
    export const cacheDirectory = "file:///cache/";
    export const EncodingType = { Base64: "base64" };
    export const readDirectoryAsync = async () => [];
    export const getInfoAsync = async () => ({ exists: false });
    export const deleteAsync = async (u) => { n.disk.delete(u); };
    export const readAsStringAsync = async (u) => n.disk.get(u);
    export const writeAsStringAsync = async (u, b) => {
      n.disk.set(u, b); n.wrote?.(); };
    const run = (url, dest) => new Promise((res) => {
      n.started += 1;
      n.finish = (r) => { if (r) n.disk.set(dest, "bytes");
                          res(r ? { uri: dest, status: 200, headers: {} }
                                : undefined); }; });
    export const downloadAsync = run;
    export const createDownloadResumable = (url, dest) => ({
      downloadAsync: () => run(url, dest),
      cancelAsync: async () => { n.cancelled += 1;
        // half a file on disk, then nothing for an answer
        n.disk.set(dest, "half"); if (n.obeys) n.finish(null); } });`,
  // a picked file; Node's FormData takes a filename only with a real Blob
  "expo-file-system": `export class File extends Blob {
    constructor(uri) { super(["bytes"]); this.uri = uri; }
    get name() { return "r.jpg"; } }`,
  "expo-sharing":
    "export const shareAsync = async (u) => {"
    + " const n = globalThis.__files; n.shared.push(u);"
    + " if (n.sheet) await n.sheet(u); };",
};
registerHooks({
  resolve(spec, ctx, next) {
    if (STUBS[spec])
      return { url: "data:text/javascript," + encodeURIComponent(STUBS[spec]),
               shortCircuit: true };
    return next(spec, ctx);
  },
});
const api = await import("../src/lib/api.ts");
const gate = await import("../src/lib/lock-gate.ts");
gate.setUnlocked(true);

let epoch = new AbortController();
api.bindEpochSignal(() => epoch.signal);
const signOut = () => { epoch.abort(); epoch = new AbortController(); };
const fresh = () => { native.disk.clear(); native.shared.length = 0;
                      native.cancelled = 0; native.finish = null;
                      native.started = 0; native.wrote = null;
                      native.sheet = null; };
const until = async (ok) => {
  for (let i = 0; i < 200 && !ok(); i += 1)
    await new Promise((r) => setImmediate(r));
  assert.ok(ok(), "the step was never reached");
};
const client = () => api.makeClient("https://books.example", "tok", () => {});
const DEST = "file:///cache/oikonome-export.zip";

test("a finished download opens the share sheet", async () => {
  fresh();
  const p = client().download("/x", "oikonome-export.zip");
  await until(() => native.started);
  native.finish(true);
  await p;
  assert.deepEqual(native.shared, [DEST]);
});

for (const obeys of [true, false])
  test("a download still running at sign-out leaves no file and shares none"
       + (obeys ? "" : ", even if it finishes anyway"), async () => {
    fresh();
    native.obeys = obeys;
    const p = client().download("/x", "oikonome-export.zip");
    p.catch(() => {});
    await until(() => native.started);
    signOut();
    assert.equal(native.cancelled, 1);
    if (!obeys) native.finish(true);
    await assert.rejects(p, /you were signed out/);
    assert.deepEqual(native.shared, []);
    assert.equal(native.disk.size, 0);
  });

for (const [name, shut, open] of [
  ["the app is locked", () => gate.setUnlocked(false),
                        () => gate.setUnlocked(true)],
  ["another app is in front", () => gate.setInFront(false),
                              () => gate.setInFront(true)]]) {
  test(`a download that finishes while ${name} waits to open its share sheet`,
    async () => {
      fresh();
      const p = client().download("/x", "oikonome-export.zip");
      await until(() => native.started);
      shut();
      try {
        native.finish(true);
        for (let i = 0; i < 50; i += 1)
          await new Promise((r) => setImmediate(r));
        assert.deepEqual(native.shared, []);
        assert.equal(native.cancelled, 0, "the download itself goes on");
      } finally { open(); }
      await p;
      assert.deepEqual(native.shared, [DEST]);
      assert.equal(native.disk.size, 1);
    });
  test(`a file waiting while ${name} is deleted when the session ends`,
    async () => {
      fresh();
      const p = client().download("/x", "oikonome-export.zip");
      p.catch(() => {});
      await until(() => native.started);
      shut();
      try {
        native.finish(true);
        await until(() => native.disk.size);
        signOut();
        await assert.rejects(p, /you were signed out/);
      } finally { open(); }
      assert.deepEqual(native.shared, []);
      assert.equal(native.disk.size, 0);
    });
}

const { shareForSession, SHEET_WAIT_MS } =
  await import("../src/lib/session-files.ts");
const sheetDoors = async () => [await import("expo-file-system/legacy"),
                                await import("expo-sharing")];
const few = async () => {
  for (let i = 0; i < 20; i += 1) await new Promise((r) => setImmediate(r));
};

for (const how of ["is dismissed", "fails"])
  test(`files held together share one at a time, the next after one ${how}`,
    async () => {
      fresh();
      const doors = await sheetDoors();
      const close = [];
      native.sheet = () => new Promise((ok, no) => close.push(
        how === "fails" ? () => no(new Error("no app")) : ok));
      gate.setUnlocked(false);
      const all = ["a", "b"].map((u) =>
        shareForSession(...doors, u, epoch.signal));
      const ends = Promise.allSettled(all);
      gate.setUnlocked(true);
      await few();
      assert.deepEqual(native.shared, ["a"]);
      close[0]();
      await few();
      assert.deepEqual(native.shared, ["a", "b"]);
      close[1]();
      assert.equal((await ends)[0].status,
                   how === "fails" ? "rejected" : "fulfilled");
    });

test("a sheet that never answers blocks neither the next session nor for ever",
  async (t) => {
    const doors = await sheetDoors();
    fresh();
    native.sheet = (u) => u === "stuck" ? new Promise(() => {}) : undefined;
    shareForSession(...doors, "stuck", epoch.signal).catch(() => {});
    await few();
    signOut();
    await shareForSession(...doors, "next person", epoch.signal);
    t.mock.timers.enable({ apis: ["setTimeout"] });
    shareForSession(...doors, "stuck", epoch.signal).catch(() => {});
    await few();
    const later = shareForSession(...doors, "later", epoch.signal);
    await few();
    assert.equal(native.shared.at(-1), "stuck");
    t.mock.timers.tick(SHEET_WAIT_MS);
    await later;
    assert.equal(native.shared.at(-1), "later");
  });

test("a return from another app that locks never opens the gate in between",
  () => {
    const src = readFileSync(new URL("../src/lib/session.tsx",
                                     import.meta.url), "utf8");
    const at = src.indexOf('if (st === "active") {');
    const body = src.slice(at, src.indexOf("return () => sub.remove()", at));
    const shut = body.indexOf("setUnlocked(false)");
    assert.ok(shut > 0 && shut < body.indexOf("setInFront(true)"));
  });

test("a file written as the person signs out is deleted, not shared",
  async () => {
    const real = globalThis.fetch;
    globalThis.fetch = async () => new Response("<html></html>",
      { status: 200, headers: { "content-type": "text/html" } });
    try {
      fresh();
      native.wrote = signOut;
      await assert.rejects(client().assistantReport(
        [{ question: "q", blocks: [] }]), /you were signed out/);
      assert.deepEqual(native.shared, []);
      assert.equal(native.disk.size, 0);
    } finally { globalThis.fetch = real; }
  });

test("no file leaves api.ts by a door that skips the session check", () => {
  const src = readFileSync(new URL("../src/lib/api.ts", import.meta.url),
                           "utf8");
  assert.doesNotMatch(src, /Sharing\.shareAsync\(|\.downloadAsync\(/);
});

// ---- receipt uploads answer a refusal like every other request ----
const uploads = [["receiptUpload", (c) => c.receiptUpload("t1", "file:///r.jpg")],
                 ["receiptSnap", (c) => c.receiptSnap("file:///r.jpg")]];
const answering = async (status, detail, run) => {
  const real = globalThis.fetch;
  const append = FormData.prototype.append;
  FormData.prototype.append = function (k) { append.call(this, k, "part"); };
  globalThis.fetch = async () => new Response(JSON.stringify({ detail }),
    { status, headers: { "content-type": "application/json" } });
  try { await run(); } finally {
    globalThis.fetch = real; FormData.prototype.append = append; }
};

for (const [name, send] of uploads) {
  test(`${name}: a session closed elsewhere signs the phone out`, () =>
    answering(401, "not signed in", async () => {
      let lost = 0;
      const c = api.makeClient("https://books.example", "tok",
                               () => { lost += 1; });
      await assert.rejects(send(c), (e) => e.status === 401);
      assert.equal(lost, 1);
    }));
  test(`${name}: a read-only account's refusal raises the app's notice`, () =>
    answering(402, "this account is read-only", async () => {
      const said = [];
      // one notice per short window: step past the previous test's
      const now = Date.now;
      const later = now() + 3600_000 * (1 + uploads.findIndex(([n]) => n === name));
      Date.now = () => later;
      try {
        const c = api.makeClient("https://books.example", "tok", () => {},
                                 (m) => said.push(m));
        await assert.rejects(send(c), (e) => e.status === 402);
        assert.equal(said.length, 1);
      } finally { Date.now = now; }
    }));
}

test("every signed-in request in the client reads its refusal the one way",
  () => {
    const src = readFileSync(new URL("../src/lib/api.ts", import.meta.url),
                             "utf8");
    const body = src.slice(src.indexOf("export function makeClient("),
                           src.indexOf("export type Client ="));
    const calls = body.split("await fetchStamped(").slice(1);
    assert.ok(calls.length > 8);
    for (const c of calls)
      assert.match(c.slice(0, 700), /await checkAuth\(/, c.slice(0, 90));
  });
