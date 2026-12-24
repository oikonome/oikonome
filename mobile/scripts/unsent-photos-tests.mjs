// A photo the app was still sending when it was closed: kept by the next
// launch, offered to the same sign-in only, cleared by a sign-out; and an
// upload that never ends is given up on with the photo kept. The app's own
// modules run with the native ones stood in for; each launch loads them
// afresh, as a new process does.
//
//   node --experimental-strip-types scripts/unsent-photos-tests.mjs
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import test from "node:test";

const phone = globalThis.__phone = {
  dir: "file:///data/one/cache/", disk: new Map(), keys: new Map(),
  storeBroken: false,
  sha: (s) => createHash("sha256").update(s).digest("hex") };
const STUBS = {
  "expo-file-system/legacy": `
    const p = globalThis.__phone;
    const rel = (u) => u.startsWith(p.dir) ? u.slice(p.dir.length) : null;
    export const cacheDirectory = p.dir;
    export const readDirectoryAsync = async (u) => {
      const at = rel(u) ?? "";
      return [...new Set([...p.disk.keys()].filter((k) => k.startsWith(at))
        .map((k) => k.slice(at.length).split("/")[0]))]; };
    export const getInfoAsync = async (u) => {
      const at = rel(u);
      if (at?.endsWith("/")) return { isDirectory: true,
        exists: [...p.disk.keys()].some((k) => k.startsWith(at)) };
      return { exists: p.disk.has(at), isDirectory: false,
               modificationTime: p.disk.get(at) }; };
    export const deleteAsync = async (u) => { p.disk.delete(rel(u)); };`,
  "expo-file-system": `export class File extends Blob {
    constructor(uri) { super(["bytes"]); this.uri = uri; }
    get name() { return "r.jpg"; } }`,
  "expo-secure-store": `
    const p = globalThis.__phone;
    export const WHEN_UNLOCKED_THIS_DEVICE_ONLY = 1;
    const ok = () => { if (p.storeBroken) throw new Error("locked"); };
    export const getItemAsync = async (k) => { ok(); return p.keys.get(k) ?? null; };
    export const setItemAsync = async (k, v) => { ok(); p.keys.set(k, v); };
    export const deleteItemAsync = async (k) => { ok(); p.keys.delete(k); };`,
  "expo-crypto": `
    export const CryptoDigestAlgorithm = { SHA256: "SHA-256" };
    export const digestStringAsync = async (_a, s) => globalThis.__phone.sha(s);`,
};
registerHooks({
  resolve(spec, ctx, next) {
    const launch = /[?&]launch=\d+/.exec(ctx.parentURL ?? "")?.[0]
      ?? /[?&]launch=\d+/.exec(spec)?.[0];
    if (STUBS[spec])
      return { url: "data:text/javascript,"
                 + encodeURIComponent(STUBS[spec] + `\n// ${phone.dir}`),
               shortCircuit: true };
    const r = next(spec, ctx);
    return launch && r.url.startsWith("file:") && !r.url.includes("launch=")
      ? { ...r, url: r.url + "?" + launch.slice(1) } : r;
  },
});

let n = 0;
/** The app opens: fresh modules, and the sweep a launch does. */
async function launch() {
  const q = `?launch=${n += 1}`;
  const app = { api: await import("../src/lib/api.ts" + q),
                unsent: await import("../src/lib/unsent.ts" + q),
                sendPicked: await import("../src/lib/send-picked.ts" + q),
                gate: await import("../src/lib/lock-gate.ts" + q) };
  await app.api.sweepDownloads(app.api.SHARE_GRACE_S, 0);
  app.gate.setUnlocked(true);
  return app;
}
/** Modules without the launch sweep: the app is already open. */
async function open() {
  const kept = new Map(phone.disk);
  const app = await launch();
  phone.disk.clear();
  for (const [k, v] of kept) phone.disk.set(k, v);
  return app;
}
const fresh = () => { phone.dir = "file:///data/one/cache/";
                      phone.disk.clear(); phone.keys.clear();
                      phone.storeBroken = false; };
const who = (token, baseUrl = "https://books.example") =>
  ({ baseUrl, authHeader: { Authorization: `Bearer ${token}` } });
const SHOT = "ImagePicker/shot.jpg";
const shoot = (file = SHOT) => { phone.disk.set(file, Date.now() / 1000);
                                 return phone.dir + file; };
const pic = (uri, more = {}) => ({ uri, name: "receipt.jpg",
  type: "image/jpeg", size: 9, door: "snap", ...more });
const spin = async () => {
  for (let i = 0; i < 20; i += 1) await new Promise((r) => setImmediate(r));
};
/** Send `p`, and close the app while the server has not answered. */
async function closedMidSend(app, p, sender) {
  void app.sendPicked.sendPicked(() => new Promise(() => {}), {
    note: () => app.unsent.noteUnsent(p, sender), signal: undefined,
    ask: async () => false, lost: () => {},
    discard: () => app.api.discardPicked(p.uri) });
  await spin();
}

test("a photo the app was sending when it closed is offered at the next launch",
  async () => {
    fresh();
    const uri = shoot();
    phone.disk.set("ImagePicker/never-sent.jpg", 0);
    await closedMidSend(await open(), pic(uri, { door: "attach",
      txnId: "t1", kind: "check" }), who("tok"));
    const app = await launch();
    assert.deepEqual([...phone.disk.keys()], [SHOT],
                     "a pick nobody sent is still cleared");
    assert.deepEqual(await app.unsent.leftUnsent(who("tok")),
      [pic(uri, { door: "attach", txnId: "t1", kind: "check" })]);
    assert.deepEqual(await app.unsent.leftUnsent(who("tok")), [],
                     "offered once a launch");
  });
test("the note names no credential, and survives the app folder moving",
  async () => {
    fresh();
    await closedMidSend(await open(), pic(shoot()), who("secret-token"));
    const kept = JSON.stringify([...phone.keys]);
    assert.match(kept, /shot\.jpg/);
    assert.doesNotMatch(kept, /secret-token/);
    phone.dir = "file:///data/two/cache/";
    const app = await launch();
    assert.deepEqual(await app.unsent.leftUnsent(who("secret-token")),
                     [pic(phone.dir + SHOT)]);
  });

test("another account is never offered the photo, and it is deleted",
  async () => {
    for (const other of [who("tok2"), who("tok", "https://else.example")]) {
      fresh();
      await closedMidSend(await open(), pic(shoot()), who("tok"));
      const app = await launch();
      assert.equal(phone.disk.size, 1);
      assert.deepEqual(await app.unsent.leftUnsent(other), []);
      assert.equal(phone.disk.size, 0);
      assert.equal(phone.keys.size, 0);
    }
  });

test("signing out clears the photo and its note", async () => {
  fresh();
  await closedMidSend(await open(), pic(shoot()), who("tok"));
  const app = await launch();
  await app.unsent.clearUnsent();
  await app.api.sweepDownloads(0);
  assert.equal(phone.disk.size, 0);
  assert.equal(phone.keys.size, 0);
  const src = readFileSync(new URL("../src/lib/session.tsx", import.meta.url),
                           "utf8");
  const lost = src.slice(src.indexOf("const credentialsLost"),
                         src.indexOf("const goReady"));
  assert.ok(lost.indexOf("await clearUnsent()") > 0
    && lost.indexOf("await clearUnsent()") < lost.indexOf("clearCredentials()"),
    "the note goes before the credentials do");
});

test("a photo stored, refused or let go leaves nothing to offer", async () => {
  for (const end of ["stored", "declined"]) {
    fresh();
    const app = await open();
    const p = pic(shoot());
    await app.sendPicked.sendPicked(async () => {
      assert.equal(phone.keys.size, 1, "noted before it is sent");
      if (end === "declined") throw new TypeError("Network request failed");
    }, { note: () => app.unsent.noteUnsent(p, who("tok")), signal: undefined,
         ask: async () => false, lost: () => {},
         discard: () => app.api.discardPicked(p.uri) }).catch(() => {});
    assert.equal(phone.disk.size, 0, end);
    assert.equal(phone.keys.size, 0, end);
  }
});

test("a sweep in the middle of a session leaves an unsent photo alone",
  async () => {
    fresh();
    const app = await open();
    const uri = shoot();
    phone.disk.set(SHOT, 0);
    phone.disk.set("DocumentPicker/old.pdf", 0);
    await closedMidSend(app, pic(uri), who("tok"));
    await app.api.sweepDownloads(app.api.SHARE_GRACE_S);
    assert.deepEqual([...phone.disk.keys()], [SHOT]);
  });

test("a list that cannot be read deletes no picked file", async () => {
  fresh();
  shoot();
  phone.storeBroken = true;
  const app = await launch();
  assert.equal(phone.disk.size, 1);
  // and a phone that cannot keep the note still sends
  await app.unsent.noteUnsent(pic(phone.dir + SHOT), who("tok"));
  phone.storeBroken = false;
  await launch();
  assert.equal(phone.disk.size, 0);
});

test("the offer: sent, let go, or left for the next launch; none over a lock",
  async () => {
    fresh();
    const { unsent, gate } = await launch();
    const did = [];
    const doors = (answers, signal) => ({ signal,
      ask: async (p) => { did.push("ask " + p.uri); return answers.shift(); },
      send: async (p) => { did.push("send " + p.uri); },
      discard: async (u) => { did.push("discard " + u); } });
    const left = ["a", "b", "c"].map((u) => pic(u));
    await unsent.offerUnsent(left, doors([true, false, null]));
    assert.deepEqual(did, ["ask a", "send a", "ask b", "discard b", "ask c"]);
    did.length = 0;
    gate.setUnlocked(false);
    const out = new AbortController();
    const p = unsent.offerUnsent(left, doors([true], out.signal));
    await spin();
    assert.deepEqual(did, []);
    out.abort();
    await p;
    assert.deepEqual(did, [], "a sign-out ends it");
  });

test("an upload with no end is given up on, and its photo offered again",
  async () => {
    const { fetchUpload, UPLOAD_LIMIT_MS } =
      await import("../src/lib/connection.ts");
    const { canSendAgain } = await import("../src/lib/send-picked.ts");
    const { timedOut } = await import("../src/lib/pure.ts");
    const never = (_u, { signal }) => new Promise((_r, no) =>
      signal.addEventListener("abort", () => no(new Error("canceled"))));
    const e = await fetchUpload("https://books.example/x", { method: "POST" },
                                5, never).then(() => null, (x) => x);
    assert.ok(timedOut(e));
    assert.ok(canSendAgain(e));
    // 5 MB, the largest a receipt can be, at 10 KB/s
    assert.ok(UPLOAD_LIMIT_MS >= 5 * 1024 * 1024 / 10_000 * 1000);
    // a sign-out still ends it, and is no timeout
    const out = new AbortController();
    const p = fetchUpload("https://books.example/x",
      { method: "POST", signal: out.signal }, 10_000, never);
    out.abort();
    await assert.rejects(p, (x) => !timedOut(x));
    const api = readFileSync(new URL("../src/lib/api.ts", import.meta.url),
                             "utf8");
    assert.equal(api.match(/await fetchUpload\(/g).length, 2);
  });
