// Photos and files being sent to the server, written down before each send
// so that an app closed mid-upload can offer them again (specs/receipts.md,
// "The phone keeps a photo until its fate is known"). A camera shot exists
// nowhere else, and the launch sweep would otherwise delete it.
//
// The note holds no picture and no credential: which file in the picker's
// cache folder, where it was going, and a digest of the sign-in that sent
// it. It is let go of with the file (discardPicked), and a sign-out clears
// the whole list. Native modules load on first use, so the logic tests can
// stand in for them.
import { whenOpen } from "./lock-gate.ts";
import { isPickerScratch } from "./pure.ts";

const KEY = "oikonome.unsentPhotos";

/** Where a picked file was going. */
export interface Place {
  door: "snap" | "attach";
  /** the charge, for "attach" */
  txnId?: string;
  kind?: "receipt" | "check";
}
export interface Picked {
  uri: string; name?: string; type?: string; size?: number;
  /** the photo's own id, the same on every try: the server finds what an
   *  earlier try stored by it, however long ago (receipts.md) */
  sendId?: string;
}
/** `file` is the path inside the cache folder: iOS gives the app a new
 *  container path with each update, so a whole address would go stale. */
type Note = Place & Omit<Picked, "uri"> & { file: string; owner: string };
export type Unsent = Place & Picked;

/** The sign-in a note belongs to: one device token is one person in one
 *  household on one server. */
export interface Sender {
  baseUrl: string; authHeader: Record<string, string>;
}

// the files this run of the app sent or has offered already: only what an
// earlier run left is offered
const seen = new Set<string>();

const store = () => import("expo-secure-store");

async function load(): Promise<Note[]> {
  const v: unknown = JSON.parse(
    (await (await store()).getItemAsync(KEY)) ?? "[]");
  return Array.isArray(v) ? v : [];
}

// every change is a read-modify-write queued behind the last one
let chain: Promise<unknown> = Promise.resolve();
function change(fn: (list: Note[]) => Note[]): Promise<void> {
  const run = chain.then(async () => {
    const S = await store();
    const list = fn(await load().catch(() => []));
    if (list.length)
      await S.setItemAsync(KEY, JSON.stringify(list), {
        keychainAccessible: S.WHEN_UNLOCKED_THIS_DEVICE_ONLY });
    else await S.deleteItemAsync(KEY);
  });
  chain = run.catch(() => {});
  return run;
}

async function cacheDir(): Promise<string | null> {
  return (await import("expo-file-system/legacy")).cacheDirectory;
}

async function ownerOf(who: Sender): Promise<string> {
  const C = await import("expo-crypto");
  return C.digestStringAsync(C.CryptoDigestAlgorithm.SHA256,
    `${who.baseUrl}\n${who.authHeader.Authorization}`);
}

/** Write down a file about to be sent. Never throws: a phone that cannot
 *  keep the note still sends the photo. */
export async function noteUnsent(p: Unsent, who: Sender): Promise<void> {
  try {
    const dir = await cacheDir();
    if (!isPickerScratch(p.uri, dir)) return;
    const { uri, ...rest } = p;
    const file = uri.slice(dir!.length);
    seen.add(file);
    const owner = await ownerOf(who);
    await change((l) => [...l.filter((x) => x.file !== file),
                         { ...rest, file, owner }]);
  } catch { /* the send goes on without a note */ }
}

/** The file is stored, refused for good or let go: nothing to offer. */
export async function forgetUnsent(uri: string): Promise<void> {
  try {
    const dir = await cacheDir();
    if (!isPickerScratch(uri, dir)) return;
    const file = uri.slice(dir!.length);
    if (seen.has(file)) await change((l) => l.filter((x) => x.file !== file));
  } catch { /* the file goes all the same, and a note without one is dropped */ }
}

/** Signing out: nothing of this person's is offered to the next. */
export async function clearUnsent(): Promise<void> {
  await change(() => []).catch(() => {});
}

/** The files a sweep must leave alone. Throws when the list cannot be read:
 *  the sweep then leaves every picked file for a later one. */
export async function unsentFiles(): Promise<Set<string>> {
  await chain;
  return new Set((await load()).map((x) => x.file));
}

/** What an earlier run of the app left unsent by this same sign-in, each
 *  handed out once a run. Another sign-in's is deleted, not shown. */
export async function leftUnsent(who: Sender): Promise<Unsent[]> {
  const FS = await import("expo-file-system/legacy");
  const dir = FS.cacheDirectory;
  if (!dir) return [];
  const owner = await ownerOf(who);
  await chain;
  const left = (await load()).filter((x) => !seen.has(x.file));
  for (const x of left) seen.add(x.file);
  const out: Unsent[] = [];
  const gone = new Set<string>();
  for (const { file, owner: whose, ...rest } of left) {
    const uri = dir + file;
    if (whose === owner && (await FS.getInfoAsync(uri)).exists) {
      out.push({ ...rest, uri });
      continue;
    }
    gone.add(file);
    if (isPickerScratch(uri, dir))
      await FS.deleteAsync(uri, { idempotent: true });
  }
  if (gone.size) await change((l) => l.filter((x) => !gone.has(x.file)));
  return out;
}

export interface OfferDoors {
  /** true to send, false to discard, null when the question went away
   *  unanswered: the file then stays for the next launch. */
  ask: (p: Unsent) => Promise<boolean | null>;
  /** sends it as its own door does, which tells the outcome and lets the
   *  file go */
  send: (p: Unsent) => Promise<void>;
  discard: (uri: string) => Promise<void>;
  signal: AbortSignal | undefined;
}

/** Offer each one, one at a time, only while the app is open: an alert is
 *  drawn above the lock screen. A sign-out ends it; its files went then. */
export async function offerUnsent(left: readonly Unsent[],
    { ask, send, discard, signal }: OfferDoors): Promise<void> {
  for (const p of left) {
    await whenOpen(signal);
    if (signal?.aborted) return;
    const yes = await ask(p);
    if (signal?.aborted) return;
    if (yes === null) continue;
    if (!yes) { await discard(p.uri); continue; }
    await whenOpen(signal);
    if (signal?.aborted) return;
    await send(p);
  }
}
