// What keeps the app from reloading itself after a server restart while a
// secret shown only once (recovery codes, a new token, a one-time link) is
// on screen: the server keeps no readable copy, so a reload would lose it
// for good. Kept free of React so a plain-node test can run it; the panels
// use ReloadHold in useReloadHold.ts.

let held = 0;
const subs = new Set<() => void>();
const tell = () => { for (const f of [...subs]) f(); };

/** Hold the reload; call what it returns to let go (twice counts once). */
export function holdReload(): () => void {
  let on = true;
  held += 1;
  tell();
  return () => {
    if (!on) return;
    on = false;
    held -= 1;
    tell();
  };
}

/** Whether anything on screen is holding the reload now. */
export function reloadHeld(): boolean { return held > 0; }

/** Told whenever a hold is taken or let go. */
export function onReloadHold(f: () => void): () => void {
  subs.add(f);
  return () => { subs.delete(f); };
}
