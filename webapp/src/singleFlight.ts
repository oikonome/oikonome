// The gate behind a create button, kept free of React so a plain-node test
// can exercise it. The phone's copy is singleFlight in
// mobile/src/lib/pure.ts; the two behave alike.

/** A door that runs one request at a time. A button greyed by `isPending`
 *  is still live between the click and the render that greys it, so both
 *  clicks of a double click get through; this gate shuts in the same tick
 *  as the first. Returns a runner: it calls `start` and answers true, or
 *  answers false without calling it while the last one has not settled. A
 *  refusal reopens it, as does a `start` that throws before it returns. */
export function singleFlight(): (start: () => Promise<unknown>) => boolean {
  let busy = false;
  const open = () => { busy = false; };
  return (start) => {
    if (busy) return false;
    busy = true;
    try { start().then(open, open); }
    catch (e) { busy = false; throw e; }
    return true;
  };
}
