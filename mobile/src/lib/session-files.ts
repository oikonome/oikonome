// A file fetched or written for the share sheet belongs to the session that
// asked for it. The native download is not a fetch: it takes no
// AbortSignal, so a sign-out left it running, and the household's export
// landed in the cache after the sweep and opened a share sheet in the next
// person's session. Both doors here take the cache epoch's signal
// (query.ts), captured before the request, and hand on nothing once it is
// aborted.
//
// The app lock is not the end of a session and does not abort that signal
// (lockQueryCache): a download goes on behind it. The system draws the share
// sheet above the lock screen, though, so the sheet waits until the app is
// open again (lock-gate.ts).
//
// The native modules are passed in, so the logic tests can stand in for them.
import type * as Legacy from "expo-file-system/legacy";
import type * as SharingModule from "expo-sharing";

import { whenOpen } from "./lock-gate.ts";

type Files = Pick<typeof Legacy, "createDownloadResumable" | "deleteAsync">;
type Share = Pick<typeof SharingModule, "shareAsync">;

export const SESSION_ENDED_FILE =
  "The file was dropped because you were signed out. Sign in and try again.";

async function drop(files: Pick<Files, "deleteAsync">,
                    dest: string): Promise<never> {
  await files.deleteAsync(dest, { idempotent: true }).catch(() => {});
  throw new Error(SESSION_ENDED_FILE);
}

/** Download `url` to `dest`; an aborted `signal` cancels the transfer,
 *  deletes what landed and throws. */
export async function downloadForSession(
    files: Files, url: string, dest: string,
    headers: Record<string, string>, signal: AbortSignal | undefined,
): Promise<Legacy.FileSystemDownloadResult> {
  if (signal?.aborted) return drop(files, dest);
  const task = files.createDownloadResumable(url, dest, { headers });
  const stop = () => { void task.cancelAsync().catch(() => {}); };
  signal?.addEventListener("abort", stop);
  try {
    const r = await task.downloadAsync();
    // a cancelled transfer answers with nothing
    if (r && !signal?.aborted) return r;
  } catch (e) {
    if (!signal?.aborted) throw e;
  } finally {
    signal?.removeEventListener("abort", stop);
  }
  return drop(files, dest);
}

// One sheet at a time: files held for the same unlock would otherwise all
// open at once, and the system shows one (Android refuses the second, iOS
// may never answer for it). The next goes when a sheet closes, fails or its
// session ends. One that never answers gives up its turn after a while.
export const SHEET_WAIT_MS = 120_000;
let turn: Promise<void> = Promise.resolve();

function letGo(sheet: Promise<void>, signal: AbortSignal | undefined):
    Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, SHEET_WAIT_MS);
    signal?.addEventListener("abort", done);
    sheet.then(done, done);
  });
}

/** Open the share sheet on `uri` once the app is unlocked and in front, while
 *  the session that made the file lasts; after it, the file is deleted and
 *  this throws. */
export async function shareForSession(
    files: Pick<Files, "deleteAsync">, sharing: Share, uri: string,
    signal: AbortSignal | undefined, options?: SharingModule.SharingOptions,
): Promise<void> {
  const before = turn;
  let pass = () => {};
  turn = new Promise((resolve) => { pass = resolve; });
  try {
    await before;
    await whenOpen(signal);
    if (signal?.aborted) return await drop(files, uri);
    const sheet = sharing.shareAsync(uri, options);
    void letGo(sheet, signal).then(pass);
    await sheet;
  } catch (e) {
    pass();
    throw e;
  }
}
