// A row read back from the server while the person keeps editing it. The
// answer holds the row as it was when the server read it, so one that was
// on its way while another write landed would put that write's old value
// back on screen. Free of React so the pure-logic suite can run it.

/** Reads of one row that never land over a newer write.
 *  `wrote()` is called as each write to the row lands. `read(ask)` answers
 *  with what `ask` returns, asking again when a write landed meanwhile, or
 *  with undefined when a later read has taken over (that one answers). */
export function readBehindWrites() {
  let writes = 0;
  let reads = 0;
  return {
    wrote: () => { writes += 1; },
    read: async <T>(ask: () => Promise<T>): Promise<T | undefined> => {
      reads += 1;
      const mine = reads;
      for (;;) {
        const at = writes;
        const got = await ask();
        if (mine !== reads) return undefined;
        if (at === writes) return got;
      }
    },
  };
}

/** Several writes of one field sent in order while each is echoed on the tap.
 *  `begin(shown)` starts a write, `shown` being the value on screen before
 *  its echo; `landed(n, value)` and `failed(n)` end write `n`. Only the last
 *  write speaks for the screen: `landed` says whether that is this one, and
 *  `failed` answers with the value to put back, the last one the server
 *  took, or undefined while a later write's echo is showing. */
export function writesInOrder<T>() {
  let last = 0;
  let waiting = 0;
  let saved: T;
  return {
    begin: (shown: T): number => {
      if (waiting === 0) saved = shown;
      waiting += 1;
      last += 1;
      return last;
    },
    landed: (n: number, value: T): boolean => {
      waiting -= 1;
      saved = value;
      return n === last;
    },
    failed: (n: number): { back: T } | undefined => {
      waiting -= 1;
      return n === last ? { back: saved } : undefined;
    },
  };
}
