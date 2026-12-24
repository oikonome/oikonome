// The one way a picked receipt or check reaches the server: the transaction
// screen, the snap button and the offer of a photo an earlier run of the
// app left unsent all send through here.
import * as Crypto from "expo-crypto";

import { discardPicked, type Client } from "./api";
import { askAgain, askKeepUnattached, sayNotKept } from "./ask-again";
import { receiptTooLarge } from "./pure";
import { cacheEpochSignal } from "./query";
import { chargeGone, FileRefused, sendPicked } from "./send-picked";
import { noteUnsent, type Unsent } from "./unsent";

type Snapped = Awaited<ReturnType<Client["receiptSnap"]>>;

/** `clientNow`: a second try may come after a lock, which replaces the
 *  client. A file past the server's cap is refused here, in the cap's
 *  words, rather than sent whole to be refused. The picker's copy (a check
 *  carries the full account number) is gone when this settles, unless the
 *  question about it went away unanswered: it is then offered again at the
 *  next launch.
 *
 *  Resolves with the snap door's answer when the file was stored as a
 *  receipt with no transaction (snapped so, or its transaction was gone and
 *  the person kept it), null when it is on its transaction. */
export function sendReceipt(picked: Unsent,
    clientNow: { readonly current: Client | null }, title: string):
    Promise<Snapped | null> {
  const p = { ...picked, sendId: picked.sendId ?? Crypto.randomUUID() };
  let on = p.door === "attach" ? p.txnId : undefined;
  return sendPicked(async () => {
    const big = receiptTooLarge(p.size);
    if (big) throw new FileRefused(big);
    const c = clientNow.current!;
    if (!on) return c.receiptSnap(p.uri, p.name, p.type, p.sendId);
    await c.receiptUpload(on, p.uri, p.kind, p.name, p.type, p.sendId);
    return null;
  }, { signal: cacheEpochSignal(),
       note: () => noteUnsent(p, clientNow.current!),
       discard: () => discardPicked(p.uri),
       lost: (e) => sayNotKept(title, e),
       ask: async (e) => {
         if (!on || !chargeGone(e)) return askAgain(title, e);
         const keep = await askKeepUnattached();
         if (keep) on = undefined;
         return keep;
       } });
}
