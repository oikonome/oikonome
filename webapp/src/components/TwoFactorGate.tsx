import { useState } from "react";
import { type QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, errText } from "../api/client";
import { smsPauseNote } from "../api/cache";
import { answerLost } from "../moneymath";
import { signOut } from "../push";
import { AccountExit } from "./AccountExits";
import { RecoverySheetButtons } from "./RecoverySheetButtons";
import Note from "./Note";

/** a blocking enrollment gate. Hosted accounts must set up a
 *  second factor (authenticator app OR passkey) before the app is usable
 *  — /api/me.needs_2fa drives whether App renders this instead of the
 *  routes. Enrolling TOTP as the first factor returns one-time recovery
 *  codes, shown here once so a lost authenticator isn't a lockout. */
const passkeysAvailable = () =>
  typeof window !== "undefined" && window.isSecureContext &&
  !!window.PublicKeyCredential;

/** A first second factor on an owner's account also removes the members
 *  who joined in the last days through the owner's own invites — the same
 *  rule the Settings security cards report. The roster, the invite list and
 *  the settings banner that records the removal are refetched, and the
 *  owner is told who went before the app opens. Empty when nobody was
 *  removed. */
function membersRemovedNote(
  qc: QueryClient,
  r: { members_removed?: { email: string }[] } | null | undefined,
): string {
  qc.invalidateQueries({ queryKey: ["members"] });
  qc.invalidateQueries({ queryKey: ["invites"] });
  qc.invalidateQueries({ queryKey: ["settings"] });
  const gone = r?.members_removed ?? [];
  if (!gone.length) return "";
  return ` Removed ${gone.length} ${gone.length === 1 ? "member" : "members"}`
    + ` who joined through your recent invites: `
    + `${gone.map((m) => m.email).join(", ")} — invite back the ones that `
    + "are yours.";
}

const inputStyle = {
  width: "100%", padding: ".5rem", background: "var(--hover)",
  border: "1px solid var(--line)", borderRadius: "var(--rs)",
  color: "var(--ink)",
} as const;

// onHold: a screen shown only once is up (the recovery codes, or what the
// enrolment changed), and the factor already counts on the server — so the
// shell keeps the gate until onDone, whatever /api/me says meanwhile
export default function TwoFactorGate({ onDone, onHold }: {
  onDone: () => void; onHold: () => void;
}) {
  const qc = useQueryClient();
  // the shell only renders this gate once /api/me has answered, so the
  // role is read from the same cached query, not asked for again
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, retry: false });
  const [mode, setMode] = useState<
    "choose" | "totp" | "codes" | "note" | "lost">("choose");
  const [enroll, setEnroll] = useState<{ secret: string; qr: string } | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // what the enrolment changed besides the factor itself (a paused text
  // number, a waiting email change withdrawn, members removed) — said before the gate hands over, since the
  // app it opens has no other place that says it
  const [note, setNote] = useState<string | null>(null);

  const finish = () => { qc.invalidateQueries({ queryKey: ["me"] }); onDone(); };
  // recovery codes first (they are shown once); otherwise a note holds the
  // gate open until it is read; otherwise straight into the app
  const after = (r: { recovery_codes?: string[] | null;
                      sms_number_needs_verify?: boolean;
                      email_change_withdrawn?: string | null;
                      members_removed?: { email: string }[] }) => {
    const n = (smsPauseNote(qc, r) + membersRemovedNote(qc, r)).trim();
    setNote(n || null);
    if (r.recovery_codes && r.recovery_codes.length) {
      onHold(); setCodes(r.recovery_codes); setMode("codes");
    } else if (n) { onHold(); setMode("note"); }
    else { finish(); }
  };

  // An enrolment whose answer was lost may be on file with recovery codes
  // nobody has seen. The gate is held, or the next /api/me would close it.
  const heldLost = () => { onHold(); setMode("lost"); };
  const recoverLost = async () => {
    setBusy(true); setErr(null);
    try {
      const now = await api.me();
      if (now.needs_2fa) {
        setMode("choose");
        setErr("That wasn't saved — set it up again.");
      } else after(await api.recoveryRegenerate());
    } catch (e) {
      setErr(errText(e));
    } finally { setBusy(false); }
  };

  const startTotp = async () => {
    setBusy(true); setErr(null);
    try {
      setEnroll(await api.totpEnroll());
      setMode("totp");
    } catch (e) {
      setErr(errText(e));
    } finally { setBusy(false); }
  };
  const confirmTotp = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await api.totpConfirm(enroll!.secret, code.trim());
      // the notify card then shows the paused text number, not "verified",
      // and the roster drops the members the change removed
      after(r);
    } catch (e) {
      if (answerLost(e)) heldLost();
      else setErr(String(e).includes("match")
        ? "That code didn't match — check your app's clock." : errText(e));
    } finally { setBusy(false); }
  };
  const addPasskey = async () => {
    setBusy(true); setErr(null);
    let sent = false;
    try {
      const { startRegistration } = await import("@simplewebauthn/browser");
      // elevation is proved up front: the server refuses to mint the
      // challenge without it, so the browser/password manager never creates
      // a credential the server then rejects (an orphan passkey in the vault)
      const o = await api.passkeyRegisterOptions();
      const cred = await startRegistration({
        optionsJSON: ((o.options as { publicKey?: unknown }).publicKey ??
          o.options) as never });
      const label = window.prompt("Name this passkey (e.g. 'laptop', 'phone'):") ?? "";
      sent = true;
      const r = await api.passkeyRegister(o.challenge_id, cred, label);
      // a passkey enrolled as the FIRST strong factor returns one-time
      // recovery codes — show them once (lockout protection) before finishing
      after(r);
    } catch (e) {
      if (String(e).includes("NotAllowedError")) { /* user cancelled */ }
      else if (sent && answerLost(e)) heldLost();
      else setErr(errText(e));
    } finally { setBusy(false); }
  };

  return (
    <div className="centered" style={{ minHeight: "100vh" }}>
      <div style={{ maxWidth: "30rem", width: "100%" }}>
      <div className="card">
        <h1 style={{ marginTop: 0 }}>Secure your account</h1>
        {err && <Note tone="bad" style={{ marginBottom: ".7rem" }}>{err}</Note>}

        {note && (mode === "codes" || mode === "note") && (
          <Note style={{ marginBottom: ".7rem" }}>{note}</Note>
        )}
        {mode === "lost" ? (
          <>
            <p>The server's answer didn't arrive, so your second factor may
              already be set up without your recovery codes having been
              shown. Check now: if it was saved, you get a new set to
              keep.</p>
            <button className="pri" disabled={busy} onClick={recoverLost}>
              {busy ? "checking…" : "Check and show my recovery codes"}</button>
          </>
        ) : mode === "note" ? (
          <button className="pri" onClick={finish}>Continue</button>
        ) : mode === "codes" ? (
          <>
            <p>Save these <b>recovery codes</b> somewhere safe — each works
              once to sign in if you lose your authenticator or passkey. They
              won't be shown again.</p>
            <div className="card" style={{ fontFamily: "monospace",
                 fontSize: 14, lineHeight: 1.9, letterSpacing: ".02em",
                 userSelect: "all", background: "var(--hover)" }}>
              {codes.map((c) => <div key={c}>{c}</div>)}
            </div>
            {/* the only showing: a refused copy keeps the codes up */}
            <div style={{ marginTop: ".8rem" }}>
              <RecoverySheetButtons codes={codes} onErr={setErr}
                onDone={finish} copyLabel="Copy & continue"
                doneLabel="Continue" />
            </div>
          </>
        ) : mode === "totp" ? (
          <>
            <p className="mut">Scan this QR with your authenticator app (or
              type the secret in manually), then enter the 6-digit code it
              shows.</p>
            {enroll?.qr && (
              <img src={enroll.qr} alt="Authenticator setup QR code"
                   width={180} height={180}
                   style={{ display: "block", background: "#fff", padding: 8,
                            borderRadius: 8, margin: "0 0 .6rem" }} />
            )}
            <p>Secret: <code style={{ userSelect: "all" }}>{enroll?.secret}</code></p>
            <input aria-label="6-digit code"
                   inputMode="numeric" autoComplete="one-time-code" autoFocus
                   placeholder="6-digit code" style={inputStyle}
                   value={code} onChange={(e) => setCode(e.target.value)} />
            <button className="pri" style={{ marginTop: ".7rem" }}
                    disabled={busy || !code.trim()} onClick={confirmTotp}>
              {busy ? "confirming…" : "Confirm & continue"}</button>
          </>
        ) : (
          <>
            <p className="mut">Oikonome protects your financial data — before
              you continue, add a second factor so a stolen password alone
              can't reach your account. You'll confirm your password once
              when you pick one.</p>
            <div style={{ display: "flex", flexDirection: "column",
                 gap: ".5rem", marginTop: ".8rem" }}>
              <button className="pri" disabled={busy} onClick={startTotp}>
                Set up an authenticator app</button>
              {passkeysAvailable() && (
                <button disabled={busy} onClick={addPasskey}>
                  Add a passkey (Face ID / fingerprint / security key)</button>
              )}
            </div>
            <p className="mut" style={{ fontSize: 13, marginTop: ".7rem" }}>
              An authenticator app works everywhere. Passkeys use your
              device's biometrics and need a secure (https) connection.</p>
          </>
        )}
        {/* a session that pre-dates the requirement (or an invite taken by
            mistake) must still be able to leave — the gate is not a trap */}
        {mode !== "codes" && mode !== "note" && (
          <p className="mut" style={{ fontSize: 13, marginTop: "1rem",
                                      marginBottom: 0 }}>
            <button type="button" className="as-link" onClick={(e) => { e.preventDefault();
              signOut().finally(() => { window.location.href = "/login"; });
            }}>Sign out</button>
          </p>
        )}
      </div>
      {/* Nor is it a toll: the server lets a factorless session erase the
          household (owner) or leave it (anyone else), so the gate offers
          that door too — hidden once a factor is in, when the app opens
          and Settings holds it. No export from here: the export door
          wants the factor first. */}
      {mode !== "codes" && mode !== "note" && (
        <AccountExit role={me.data?.role}
          exportHint={"Want a copy first? Secure the account above, then "
                      + "download it under Settings → Banks & data."} />
      )}
      </div>
    </div>
  );
}
