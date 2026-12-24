// "A photo wasn't sent": what an earlier run of the app was still sending
// when it was closed, offered once the same person has unlocked the app
// (lib/unsent.ts; specs/receipts.md).
import { useEffect, useRef } from "react";
import { Alert } from "react-native";

import { discardPicked, errText } from "../lib/api";
import { snapSavedText } from "../lib/pure";
import { cacheEpochSignal } from "../lib/query";
import { alreadyTold } from "../lib/send-picked";
import { useSession } from "../lib/session";
import { leftUnsent, offerUnsent, type Unsent } from "../lib/unsent";
import { useAttachReceipt, useSnapReceipt } from "../lib/waiting";

function ask(p: Unsent): Promise<boolean | null> {
  const what = p.kind === "check" ? "a check for one of your transactions"
    : p.door === "attach" ? "a receipt for one of your transactions"
    : "a receipt you snapped";
  return new Promise((resolve) => Alert.alert("A photo wasn't sent",
    `The app closed while it was sending ${what}, so it may not have been `
      + "saved. Sending it again is safe. Discard deletes the "
      + "app's copy of it.",
    [{ text: "Discard", style: "destructive", onPress: () => resolve(false) },
     { text: "Send", onPress: () => resolve(true) }],
    { cancelable: false, onDismiss: () => resolve(null) }));
}

/** Mounted once in the root layout. */
export function UnsentPhotos() {
  const { phase, client } = useSession();
  const snap = useSnapReceipt().mutateAsync;
  const attach = useAttachReceipt().mutateAsync;
  const doors = useRef({ client, snap, attach });
  doors.current = { client, snap, attach };
  const ready = phase === "ready" && !!client;
  useEffect(() => {
    if (!ready) return;
    const signal = cacheEpochSignal();
    void leftUnsent(doors.current.client!).then((left) => offerUnsent(left, {
      ask, signal, discard: discardPicked,
      send: async (p) => {
        try {
          if (p.door === "attach" && p.txnId) {
            const kept = await doors.current.attach({ ...p, txnId: p.txnId,
                                                      kind: p.kind ?? "receipt" });
            if (kept) Alert.alert("Receipt saved", snapSavedText(kept.txn_id));
            else Alert.alert(p.kind === "check" ? "Check saved" : "Receipt saved",
                        "It's on its transaction now.");
          } else {
            const { txn_id } = await doors.current.snap(p);
            Alert.alert("Receipt saved", snapSavedText(txn_id));
          }
        } catch (e) {
          if (!alreadyTold(e)) Alert.alert("Couldn't send it", errText(e));
        }
      },
    })).catch(() => { /* still on the list: the next launch offers it */ });
  }, [ready]);
  return null;
}
