import { Alert } from "react-native";

import { errText } from "./api";
import { timedOut } from "./pure";

/** "Try again" with the file just refused, or let it go. Null when the alert
 *  goes away unanswered (another one took its place): nobody let it go. */
export function askAgain(title: string, e: unknown): Promise<boolean | null> {
  return new Promise((resolve) => Alert.alert(title,
    `${timedOut(e) ? "It took too long to send." : errText(e)}\n\nTry again sends the same file. Discard deletes the `
      + "app's copy of it.",
    [{ text: "Discard", style: "destructive", onPress: () => resolve(false) },
     { text: "Try again", onPress: () => resolve(true) }],
    { cancelable: false, onDismiss: () => resolve(null) }));
}

/** The transaction the photo was for is gone: keep it as a receipt with no
 *  transaction, or let it go. Null as in askAgain. */
export function askKeepUnattached(): Promise<boolean | null> {
  return new Promise((resolve) => Alert.alert("That transaction is gone",
    "It is no longer in the ledger, so the photo can't be attached to it. "
      + "Save as a receipt keeps it under More → Receipts, waiting for a "
      + "transaction. Discard deletes the app's copy of it.",
    [{ text: "Discard", style: "destructive", onPress: () => resolve(false) },
     { text: "Save as a receipt", onPress: () => resolve(true) }],
    { cancelable: false, onDismiss: () => resolve(null) }));
}

/** The sign-in ended before the file was stored, and its copy goes with the
 *  session: say so, or the person takes it for sent. */
export function sayNotKept(title: string, e: unknown): void {
  Alert.alert(title, errText(e) + "\n\n"
    + "The app did not keep this photo or file. Sign in, then attach it again.");
}
