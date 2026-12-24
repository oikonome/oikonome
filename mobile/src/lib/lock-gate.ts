// Is the app open to the person right now: signed in, past the biometric
// gate, and in front? Work that outlasts the lock on purpose (a download, a
// save) asks here before it puts anything on screen, because a share sheet
// or an alert opened by the system is drawn above the app's lock screen.
// Shut until session.tsx says otherwise. React-free, so the logic tests
// drive it.
let unlocked = false;
let inFront = true;
const waiting = new Set<() => void>();

const isOpen = () => unlocked && inFront;
function settle(): void {
  if (!isOpen()) return;
  const go = [...waiting];
  waiting.clear();
  for (const fn of go) fn();
}

export function setUnlocked(yes: boolean): void { unlocked = yes; settle(); }
export function setInFront(yes: boolean): void { inFront = yes; settle(); }

/** Resolves once the app is open, or once `signal` says the session ended,
 *  whichever is first: the caller checks the signal afterwards. */
export function whenOpen(signal: AbortSignal | undefined): Promise<void> {
  if (isOpen() || signal?.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const done = () => {
      waiting.delete(done);
      signal?.removeEventListener("abort", done);
      resolve();
    };
    waiting.add(done);
    signal?.addEventListener("abort", done);
  });
}
