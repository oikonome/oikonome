// What a bank connection's state is called in Settings → Manage accounts,
// and whether signing in again can fix it. Read from the server's
// `status_kind`, in the words the Accounts page and the phone
// (connectionStateWords in mobile/src/lib/pure.ts) use.

export type ConnectionPill = {
  text: string;
  /** the pill's class: green, amber or red */
  tone: "g" | "a" | "r";
  /** Link's update mode can repair it; false for a bank's own outage (the
   *  next sync clears it) and for a removed link (only a new one helps) */
  fix: boolean;
};

export function connectionPill(c: { status?: string | null;
                                    status_kind?: string | null }): ConnectionPill {
  // an older server sends no kind
  const kind = c.status_kind
    ?? (c.status && c.status !== "ok" ? "attention" : "ok");
  if (kind === "ok") return { text: "connected", tone: "g", fix: false };
  if (kind === "retrying")
    return { text: c.status === "restored" || c.status === "stale"
               ? "not synced recently" : "bank having trouble — retrying",
             tone: "a", fix: false };
  if (kind === "gone")
    return { text: c.status === "restored"
               ? "restored from an export — link it again"
               : "connection removed", tone: "r", fix: false };
  if (c.status === "new_accounts")
    return { text: "new accounts to share", tone: "a", fix: true };
  return { text: kind === "reauth" ? "sign-in expired" : "needs attention",
           tone: "r", fix: true };
}
