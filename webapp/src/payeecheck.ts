// "Which payee is this?": the words and choices for one charge's payee
// question, from the server's `payee_check` alone (specs/payee-answers.md).
// The server decides which charges are asked about and what is offered;
// nothing here judges a charge. Web and phone carry this file byte for
// byte (webapp/src/payeecheck.ts, mobile/src/lib/payee-check.ts), and the
// phone's logic tests run every case against both copies.

export type PayeeCheck = {
  state: "ask" | "other" | "bank";
  rule: "hold" | "repeat";
  bank_payee: string;
  offered_payee: string;
  /** what the answer door takes back; null when the answer shows and
   *  cannot be changed here */
  fp: string | null;
};

export type PayeeVerdict = "other" | "bank";

export const PAYEE_QUESTION = "Which payee is this?";
/** the chip beside the payee of an asked row, in a list */
export const PAYEE_CHIP = "Which payee?";
export const PAYEE_CHANGE = "Change";
export const PAYEE_CHANGED = "This charge changed since you opened it.";

/** The sentence under the question, or the answer a person gave. */
export function payeeWords(c: PayeeCheck): string {
  if (c.state === "other")
    return `You said this is ${c.offered_payee}. The bank says ${c.bank_payee}.`;
  if (c.state === "bank")
    return `You said the bank is right: ${c.bank_payee}.`;
  return c.rule === "hold"
    ? `The bank filed it under ${c.bank_payee}. While it was pending it said ${c.offered_payee}.`
    : `The bank filed it under ${c.bank_payee}. You said an earlier charge like it was ${c.offered_payee}.`;
}

/** The two buttons, the offered payee first: each is a verdict the door
 *  takes, labelled with the payee it files the charge under. */
export function payeeChoices(c: PayeeCheck):
    { verdict: PayeeVerdict; label: string }[] {
  return [{ verdict: "other", label: c.offered_payee },
          { verdict: "bank", label: c.bank_payee }];
}

/** A list row shows the chip only while the question is open. */
export const payeeAsked = (c: PayeeCheck | null | undefined): boolean =>
  !!c && c.state === "ask" && !!c.fp;

/** An answered charge offers "Change" only where the server will take
 *  one: a household whose questions are off sends no `fp`. */
export const payeeCanChange = (c: PayeeCheck | null | undefined): boolean =>
  !!c && c.state !== "ask" && !!c.fp;

/** Are the two buttons shown: while asked, or after "Change". Never
 *  without an `fp` to answer with, and never to a read-only member. */
export function payeeAnswerable(c: PayeeCheck | null | undefined,
                                changing: boolean, viewer: boolean): boolean {
  if (!c || !c.fp || viewer) return false;
  return c.state === "ask" || changing;
}

/** A refused answer, read from what the client threw. The door answers
 *  409 with the charge as it is now when it changed since it was opened
 *  (another tab or person answered, the feed restated it): `changed` is
 *  true, `check` is that state (null: nothing to answer any more) and
 *  `text` is the sentence to show. Null for any other failure. `status`
 *  and `body` are the response's own; `body` may be the parsed object or
 *  its JSON text. */
export function payeeConflict(status: number | null | undefined,
                              body: unknown):
    { changed: true; check: PayeeCheck | null; text: string } | null {
  if (status !== 409) return null;
  let parsed: unknown = body;
  if (typeof body === "string") {
    try { parsed = JSON.parse(body); } catch { return null; }
  }
  if (!parsed || typeof parsed !== "object"
      || !("payee_check" in (parsed as object))) return null;
  const raw = (parsed as { payee_check?: unknown }).payee_check;
  const check = raw && typeof raw === "object"
    && typeof (raw as PayeeCheck).state === "string"
    ? raw as PayeeCheck : null;
  // the charge as it is now says the rest; with nothing left to show,
  // the server's own sentence (questions turned off for this household)
  const detail = (parsed as { detail?: unknown }).detail;
  return { changed: true, check,
           text: check || typeof detail !== "string" || !detail
             ? PAYEE_CHANGED : detail };
}

/** The status and body of a client error thrown as "409: {…}" (the web's
 *  fetch wrapper), for `payeeConflict`. */
export function statusAndBody(e: unknown): [number | null, string] {
  const raw = e instanceof Error ? e.message : String(e);
  const m = /^(\d{3}):\s*([\s\S]*)$/.exec(raw);
  return m ? [Number(m[1]), m[2]] : [null, raw];
}
