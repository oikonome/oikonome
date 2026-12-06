// The click handler for a create button: the mutation runs once however
// fast the button is clicked. `isPending` reaches the page a render late,
// so it greys the button but cannot be what stops the second click.
import { useRef } from "react";

import { singleFlight } from "./singleFlight";

/** `const addOnce = useSingleFlight(add)`, then `addOnce(vars)` where the
 *  button called `add.mutate(vars)`. A click while one is in flight is
 *  dropped; the mutation's own onSuccess/onError still report the first. */
export function useSingleFlight<V = void>(
    m: { mutateAsync: (vars: V) => Promise<unknown> }): (vars: V) => void {
  const gate = useRef<ReturnType<typeof singleFlight> | null>(null);
  if (gate.current === null) gate.current = singleFlight();
  const run = gate.current;
  // the mutation's onError has already shown the refusal
  return (vars) => { run(() => m.mutateAsync(vars).catch(() => {})); };
}
