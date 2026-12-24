// Your account — everything that is about the person signed in on this
// phone: the address and password they sign in with, two-step sign-in,
// this phone's own locks, everywhere else they are signed in, the way
// out. The household's roster lives on the Household screen. No card
// carries a password box: a posture change is refused once with
// elevation_required and the api client raises the one "confirm it's you"
// sheet (passkey / biometric where the account has one, else password +
// code), after which the session stays elevated for ten minutes. Deleting
// the account asks again every time.
import { type QueryClient, useMutation, useQuery, useQueryClient }
  from "@tanstack/react-query";
import { useState } from "react";
import { Alert, Pressable, StyleSheet, Switch, Text,
         TextInput, View } from "react-native";
import { SvgXml } from "react-native-svg";
import { DeleteCard, explain, LeaveCard } from "../components/account-exits";
import PullRefresh from "../components/pull-refresh";
import { SecretCopyButtons } from "../components/secret-copy";
import { At, confirmThen, DemoHold, SettingsScreen }
  from "../components/settings-kit";

import { FailedLine, StaleLine } from "../components/loaded";
import { Card, H, Pill, SharedLock, Note } from "../components/ui";
import { Me, NextCodeNeeded } from "../lib/api";
import { invalidateAfterRotation, patchQuery, removeFromList,
         smsPauseNote }
  from "../lib/cache";
import { answerLost, holdsSheet, localDayOf, membersRemovedNote, oneTimeCodeDigits,
         SHEET_ANSWER_LOST, sheetAnswerLost, signedOutOthers, signOutAction, svgFromDataUri }
  from "../lib/pure";
import { useSession } from "../lib/session";
import { browserFacts } from "../lib/settings-index";
import { C, mmddyy } from "../lib/theme";
import { useOwner, useSharedLock, useViewer } from "../lib/viewer";
import { fieldA11y } from "../components/field";
import { AboutCard, SupportAccessCard } from "./settings";

/** After a lost answer to a change that replaces the recovery codes: the
 *  cards show what the server holds now, not what they held when the
 *  button was pressed. */
function lostSheetRefetch(qc: QueryClient) {
  for (const k of ["me", "sessions", "devices"])
    qc.invalidateQueries({ queryKey: [k] });
}

function browserLabel(ua: string): string {
  if (!ua) return "Unknown device";
  if (/python|httpx|curl/i.test(ua)) return "API client";
  const browser = /edg/i.test(ua) ? "Edge"
    : /firefox/i.test(ua) ? "Firefox"
    : /chrome|chromium/i.test(ua) ? "Chrome"
    : /safari/i.test(ua) ? "Safari" : "";
  const os = /iphone|ipad/i.test(ua) ? "iOS"
    : /android/i.test(ua) ? "Android"
    : /windows/i.test(ua) ? "Windows"
    : /mac os/i.test(ua) ? "macOS"
    : /linux/i.test(ua) ? "Linux" : "";
  if (browser && os) return `${browser} on ${os}`;
  if (browser) return browser;
  if (/mobile/i.test(ua)) return "Mobile browser";
  return ua.slice(0, 40);
}

export default function Security() {
  const { client, signOut, gateOff, setGateOff,
          captureAllowed, setCaptureAllowed } = useSession();
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client });
  // Your own login (password, address, second step) is every role's to
  // change; which of Delete account / Leave household you are offered
  // keys on being the OWNER.
  const owner = useOwner();
  const viewer = useViewer();
  const demo = !!me.data?.demo;
  // the shared demonstration login is refused every change to itself and
  // every grant that would outlive it, so those cards stay visible but
  // switched off, each saying why (null = live)
  const lockLogin = useSharedLock("login");
  const lockGrant = useSharedLock("grant");
  return (
    <SettingsScreen
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                                      progressBackgroundColor={C.card}
                                      onRefresh={() => {
                                        // only what this screen shows —
                                        // a bare invalidate would refetch
                                        // every mounted tab behind it
                                        return Promise.all(
                                          ["me", "sessions", "devices"]
                                            .map((k) => qc.invalidateQueries(
                                              { queryKey: [k] })));
                                      }} />}>
      {/* the confirm-your-email card lives on Notifications alone (as on
          the web): one card in two places read as two things to do */}
      {/* reached from the forced two-step lockout: say where the way out
          is, since its card sits below the address and password ones
          (web: TwoFactorGate) */}
      {me.data?.needs_2fa && !demo && (
        <Card>
          <Text style={{ color: C.warn, fontSize: 13 }}>
            This server requires two-step sign-in. Set up an authenticator
            app under Two-step sign-in below — this phone stays signed in.
          </Text>
        </Card>
      )}
      {/* demo shows everything the real app shows, untouchable — the
          web renders the same cards inside a disabled fieldset */}
      <DemoHold>
        <SharedLock note={lockLogin}>
          {/* every role changes its own address, a view-only login
              included: the server keeps that door open, and the "email
              isn't arriving" banner sends them here to fix it */}
          <At card="email">
            <EmailCard email={me.data?.email ?? ""}
                       pending={me.data?.pending_email ?? null}
                       pendingUntil={
                         me.data?.pending_email_expires_at ?? null} />
          </At>
          <At card="password"><PasswordCard /></At>
          {me.data?.factor_reset_pending ? (
            <PendingRecoveryCard lands={me.data.factor_reset_pending} />
          ) : null}
          <At card="totp">
            <TwoFactorCard enabled={!!me.data?.totp_enabled}
                           left={me.data?.recovery_codes_left} />
          </At>
        </SharedLock>
        {/* passkeys exist on a hosted instance only; a self-hosted web
            app has no passkey card to send anyone to */}
        {!!me.data?.hosted && (
          <At card="passkeys">
            <Card>
              <H>Passkeys</H>
              <Text style={s.mut}>
                Passkey enrollment is managed on the web app.
              </Text>
            </Card>
          </At>
        )}
      </DemoHold>
      {/* This phone's own locks. Outside the demo hold on purpose: both
          are stored on the phone, never on the server, so a demo
          visitor's choice follows nobody. */}
      <At card="device">
      <Card>
        <H>This phone</H>
        <View style={{ flexDirection: "row", alignItems: "center",
                       gap: 10 }}>
          <Text style={{ color: C.text, fontSize: 14, flex: 1 }}>
            Unlock with fingerprint or face
          </Text>
          <Switch value={!gateOff}
                  accessibilityLabel="Unlock with fingerprint or face"
                  onValueChange={(on) => setGateOff(!on)}
                  trackColor={{ true: C.accent, false: C.hover }}
                  thumbColor={C.text} />
        </View>
        <Text style={s.mut}>
          Asked each time the app opens. Off means anyone holding the
          unlocked phone can open it.
        </Text>
        <View style={{ flexDirection: "row", alignItems: "center",
                       gap: 10, marginTop: 12 }}>
          <Text style={{ color: C.text, fontSize: 14, flex: 1 }}>
            Block screenshots
          </Text>
          <Switch value={!captureAllowed}
                  accessibilityLabel="Block screenshots and screen recording"
                  onValueChange={(on) => setCaptureAllowed(!on)}
                  trackColor={{ true: C.accent, false: C.hover }}
                  thumbColor={C.text} />
        </View>
        <Text style={s.mut}>
          On, every signed-in screen refuses screenshots and screen
          recording, and the app switcher shows a blank card. Turn it off
          to record a walkthrough or share your screen with support — this
          phone only.
        </Text>
      </Card>
      </At>
      <DemoHold>
        {/* the shared login's roster is withheld, so this renders
            nothing for it — no sign-out buttons to switch off */}
        <At card="sessions"><SessionsCard /></At>
      </DemoHold>
      <At card="signout"><SignOutCard /></At>
      <DemoHold>
        {/* the owner grants it; a member is told when it is open */}
        {!!me.data?.hosted && !viewer && (
          <At card="support">
            <SharedLock note={lockGrant}>
              <SupportAccessCard owner={owner} />
            </SharedLock>
          </At>
        )}
      </DemoHold>
      <At card="about"><AboutCard /></At>
      <DemoHold>
        <At card="exit">
          <SharedLock note={lockLogin}>
            {owner ? <DeleteCard onDeleted={signOut} />
                   : <LeaveCard onDeleted={signOut} />}
          </SharedLock>
        </At>
      </DemoHold>
    </SettingsScreen>
  );
}

// ---- sign out of this phone ----
function SignOutCard() {
  const { client, signOut } = useSession();
  const qc = useQueryClient();
  const devices = useQuery({
    queryKey: ["devices"],
    queryFn: () => client!.devices(),
    enabled: !!client, staleTime: 5 * 60_000,
  });
  // the sign-out dialog promised a revoked token; when that can't be
  // delivered, the broken promise is said out loud instead of papered over
  const offerLocalSignOut = () => {
    Alert.alert("Couldn't sign this phone out on the server",
      "The server couldn't confirm it. Signing out here anyway leaves "
      + "this phone's sign-in valid until it expires or you sign it out "
      + "from another device (Your account → Where you're signed in).",
      [{ text: "Cancel", style: "cancel" },
       { text: "Sign out here anyway", style: "destructive",
         onPress: () => signOut() }]);
  };
  const revoke = useMutation({
    mutationFn: (id: string) => client!.revokeSelf(id),
    onSuccess: (_d, id) => {
      const current = devices.data?.devices.find((d) => d.id === id)?.current;
      if (current) signOut();
      else removeFromList(qc, ["devices"], "devices",
                          (d: { id: string }) => d.id === id);
    },
    // a failed revoke must not strand the user with no way out — but
    // signing out locally over it has to be a stated choice, because
    // the token it leaves behind stays valid
    onError: offerLocalSignOut,
  });
  // The dialog promises this phone is signed out on the server too, so
  // the decision can't ride whatever the devices query happens to hold at
  // tap time — a fast tap or a failed fetch would silently take the
  // local-only path and leave the 90-day bearer valid server-side.
  // signOutAction (pure, tested) names the three honest outcomes; an
  // unloaded list gets one refetch before anything is decided.
  const doSignOut = async () => {
    let plan = signOutAction(devices.isSuccess, devices.data?.devices);
    if (plan.kind === "ask") {
      const r = await devices.refetch();
      plan = signOutAction(!!r.data, r.data?.devices);
    }
    if (plan.kind === "revoke") revoke.mutate(plan.id);
    else if (plan.kind === "local") signOut();
    else offerLocalSignOut();
  };
  const confirmSignOut = () => {
    Alert.alert("Sign out of this phone?", "This phone is signed out on "
      + "the server and the app returns to the sign-in screen.", [
      { text: "Cancel", style: "cancel" },
      { text: "Sign out", style: "destructive",
        onPress: () => { void doSignOut(); } },
    ]);
  };
  return (
    <Pressable accessibilityRole="button"
               style={[s.signOut, revoke.isPending && { opacity: 0.5 }]}
               disabled={revoke.isPending} onPress={confirmSignOut}>
      <Text style={s.signOutText}>
        {revoke.isPending ? "Signing out…" : "Sign out of this phone"}
      </Text>
    </Pressable>
  );
}

// ---- change password ----
function PasswordCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  // the question before the change names its cost for this role
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client });
  const [cur, setCur] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  // the change voided the recovery sheet; the new one is shown once
  const [codes, setCodes] = useState<string[] | null>(null);
  const run = useMutation({
    mutationFn: () => {
      if (next !== confirm)
        throw new Error("New passwords don't match.");
      if (next.length < 10)
        throw new Error("New password must be at least 10 characters.");
      return client!.passwordChange(cur, next);
    },
    onSuccess: (r) => {
      const cost = [
        r.passkeys_removed ? `${r.passkeys_removed} passkey(s) removed` : "",
        // the key that proved this change survives when it is the account's
        // last second factor; unexplained, a passkey that still works after
        // "every passkey was removed" reads as a bug
        r.passkeys_kept
          ? `${r.passkeys_kept} passkey(s) kept — your only second factor`
          : "",
        r.devices_revoked ? `${r.devices_revoked} device(s) signed out` : "",
        r.tokens_revoked ? `${r.tokens_revoked} script token(s) revoked` : "",
      ].filter(Boolean).join(", ");
      setMsg({ text: "Password changed — you were signed out everywhere else"
                     + (cost ? `; ${cost}.` : ".") + smsPauseNote(qc, r)
                     + membersRemovedNote(r),
               bad: false });
      setCur(""); setNext(""); setConfirm("");
      // The rotation voided the old recovery sheet (the account has a
      // second factor) and this is the one that stands.
      const fresh = r.recovery_codes?.length ? r.recovery_codes : null;
      setCodes(fresh);
      if (fresh)
        patchQuery<Me>(qc, ["me"], { recovery_codes_left: fresh.length });
      // the rotation empties all four lists, not just sessions, and an
      // owner's rotation also removes members who joined through the
      // owner's recent invites
      for (const k of ["sessions", "devices", "tokens", "invites", "members"])
        qc.invalidateQueries({ queryKey: [k] });
      invalidateAfterRotation(qc);
    },
    onError: (e) => {
      // an account with a second factor has its recovery codes replaced
      if (answerLost(e) && holdsSheet(me.data)) {
        setCodes(null);
        lostSheetRefetch(qc);
        setMsg({ text: SHEET_ANSWER_LOST, bad: true });
      } else setMsg({ text: explain(e), bad: true });
    },
  });
  return (
    <Card>
      <H>Password</H>
      <Text style={s.mut}>
        Changing it signs you out everywhere else.
      </Text>
      <TextInput {...fieldA11y("Current password")} style={s.input} placeholder="current password"
                 placeholderTextColor={C.mut} secureTextEntry
                 value={cur} onChangeText={setCur} />
      <TextInput {...fieldA11y("New password (at least 10 characters)")} style={s.input}
                 placeholder="new password (at least 10 characters)"
                 placeholderTextColor={C.mut} secureTextEntry
                 value={next} onChangeText={setNext} />
      <TextInput {...fieldA11y("Confirm new password", msg?.bad ? msg.text : null)}
                 style={s.input} placeholder="confirm new password"
                 placeholderTextColor={C.mut} secureTextEntry
                 value={confirm} onChangeText={setConfirm} />
      {codes && <ReissuedSheet codes={codes}
                               onDone={() => setCodes(null)} />}
      {msg && (
        <Note bad={msg.bad} style={{ color: msg.bad ? C.bad : C.good, fontSize: 12 }}
              onPress={() => setMsg(null)}>{msg.text}</Note>
      )}
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   (!cur || !next || !confirm || run.isPending)
                     && { opacity: 0.5 }]}
                 disabled={!cur || !next || !confirm || run.isPending}
                 onPress={() => confirmThen("changePassword",
                   { role: me.data?.role, hosted: me.data?.hosted },
                   () => run.mutate())}>
        <Text style={s.btnText}>
          {run.isPending ? "changing…" : "Change password"}
        </Text>
      </Pressable>
    </Card>
  );
}

// ---- change email ----
// (web: Settings → Your account "Email address") On hosted the address moves
// only when the new mailbox presses the button in its confirm mail; until
// then it is shown as pending, with a way to withdraw it.
function EmailCard({ email, pending, pendingUntil }: {
  email: string; pending: string | null; pendingUntil: string | null;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  // the question before the change names its cost for this role
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client });
  const [next, setNext] = useState("");
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  // the change voided the recovery sheet; the new one is shown once
  const [codes, setCodes] = useState<string[] | null>(null);
  const run = useMutation({
    mutationFn: () => client!.emailChange(next.trim()),
    onSuccess: (r) => {
      setMsg({ bad: false,
        text: (r.pending_email
          ? `Confirmation sent to ${r.pending_email} — your sign-in email `
            + "changes when you press the button in that mail."
          : "Email changed.")
          + (r.passkeys_removed
              ? ` ${r.passkeys_removed} passkey(s) were removed — re-add them.`
              : "")
          // the key that proved this change survives when it is the
          // account's last second factor — the same rule the password
          // card reports
          + (r.passkeys_kept
              ? ` ${r.passkeys_kept} passkey(s) kept — your only second `
                + `factor.`
              : "")
          + (r.hint ? ` Did you mean ${r.hint}?` : "")
          // the household's mail list named the old address, and it went
          // with it
          + (r.mail_list_entry_dropped
              ? " Your old address was removed from the household's email "
                + "list — ask the owner to add the new one."
              : "")
          + smsPauseNote(qc, r) + membersRemovedNote(r) });
      setNext("");
      // The rotation voided the old recovery sheet (the account has a
      // second factor) and this is the one that stands. Its code count
      // rides the same patch.
      const fresh = r.recovery_codes?.length ? r.recovery_codes : null;
      setCodes(fresh);
      // a pending change moved nothing — the sign-in address and its
      // verified state stand — so only the pending line is patched
      patchQuery<Me>(qc, ["me"], {
        ...(r.pending_email
          ? { pending_email: r.pending_email } : { email: r.email }),
        ...(fresh ? { recovery_codes_left: fresh.length } : {}) });
      qc.invalidateQueries({ queryKey: ["me"] });
      // the same credential rotation a password change is
      for (const k of ["sessions", "devices", "tokens", "invites", "members"])
        qc.invalidateQueries({ queryKey: [k] });
      invalidateAfterRotation(qc);
    },
    onError: (e) => {
      // the same rotation a password change is
      if (answerLost(e) && holdsSheet(me.data)) {
        setCodes(null);
        lostSheetRefetch(qc);
        setMsg({ text: SHEET_ANSWER_LOST, bad: true });
      } else setMsg({ text: explain(e), bad: true });
    },
  });
  // only takes something away, so no step-up
  const withdraw = useMutation({
    mutationFn: () => client!.emailChangeCancel(),
    onSuccess: () => {
      setMsg({ text: `The change to ${pending} was withdrawn.`, bad: false });
      patchQuery<Me>(qc, ["me"], { pending_email: null,
                                   pending_email_expires_at: null });
      qc.invalidateQueries({ queryKey: ["me"] });
    },
    onError: (e) => setMsg({ text: explain(e), bad: true }),
  });
  return (
    <Card>
      <H>Email address</H>
      <Text style={s.mut}>
        You sign in as{" "}
        <Text style={{ color: C.text, fontWeight: "700" }}>{email}</Text>.
        Changing it signs you out everywhere else.
      </Text>
      {pending && (
        <View style={{ flexDirection: "row", alignItems: "center", gap: 8,
                       flexWrap: "wrap", marginTop: 6 }}>
          <Text style={[s.mut, { flexShrink: 1 }]}>
            Waiting for confirmation:{" "}
            <Text style={{ color: C.text, fontWeight: "700" }}>{pending}</Text>
            {pendingUntil
              ? ` (the link works until ${mmddyy(localDayOf(pendingUntil))})`
              : ""}
          </Text>
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                             withdraw.isPending && { opacity: 0.5 }]}
                     disabled={withdraw.isPending}
                     onPress={() => withdraw.mutate()}>
            <Text style={s.btnText}>
              {withdraw.isPending ? "withdrawing…" : "Withdraw"}
            </Text>
          </Pressable>
        </View>
      )}
      <TextInput {...fieldA11y("New email", msg?.bad ? msg.text : null)}
                 style={s.input} placeholder="new email"
                 placeholderTextColor={C.mut} keyboardType="email-address"
                 autoCapitalize="none" value={next} onChangeText={setNext} />
      {codes && <ReissuedSheet codes={codes}
                               onDone={() => setCodes(null)} />}
      {msg && (
        <Note bad={msg.bad} style={{ color: msg.bad ? C.bad : C.good, fontSize: 12 }}
              onPress={() => setMsg(null)}>{msg.text}</Note>
      )}
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   (!next.trim() || run.isPending) && { opacity: 0.5 }]}
                 disabled={!next.trim() || run.isPending}
                 onPress={() => confirmThen("changeEmail",
                   { role: me.data?.role, hosted: me.data?.hosted,
                     name: next.trim() },
                   () => run.mutate())}>
        <Text style={s.btnText}>
          {run.isPending ? "saving…" : "Change email address"}
        </Text>
      </Pressable>
    </Card>
  );
}

// ---- the sheet a password or email change reissued ----
// (web: the recovery-codes note on the password and email cards) The
// same anatomy as the two-factor card's sheet, plus the line saying the
// old codes are dead — the change voided them.
function ReissuedSheet({ codes, onDone }: {
  codes: string[]; onDone: () => void;
}) {
  return (
    <View style={{ backgroundColor: C.bg, borderColor: C.warn,
                   borderWidth: 1, borderRadius: 8, padding: 10,
                   marginTop: 8, gap: 4 }}>
      <Text style={{ color: C.text, fontSize: 13, fontWeight: "700" }}>
        Recovery codes — save these somewhere safe.
      </Text>
      <Text style={s.mut}>
        Each works once to sign in if you lose your passkey or
        authenticator; they won&apos;t be shown again. The codes you had
        before no longer work.
      </Text>
      <Text style={{ color: C.text, fontFamily: "monospace",
                     fontSize: 14, lineHeight: 24 }} selectable>
        {codes.join("\n")}
      </Text>
      <SecretCopyButtons text={codes.join("\n")} what="codes" plural
                         onDone={onDone} />
    </View>
  );
}

// ---- two-factor + recovery codes ----
// ---- a factor-clearing recovery someone asked for ----
// The recovery notice sends people here, and a phone that is already
// signed in makes no new sign-in to cancel it — so the cancel lives here.
function PendingRecoveryCard({ lands }: { lands: string }) {
  const { client } = useSession();
  const qc = useQueryClient();
  const [err, setErr] = useState<string | null>(null);
  const cancel = useMutation({
    mutationFn: () => client!.cancelPendingRecovery(),
    onSuccess: () => patchQuery<Me>(qc, ["me"],
                                    { factor_reset_pending: null }),
    onError: (e) => setErr(explain(e)),
  });
  return (
    <Card>
      <H>Recovery requested</H>
      <Text style={[s.mut, { color: C.warn }]}>
        Someone asked for a recovery that removes this account's
        two-factor methods. It lands {mmddyy(localDayOf(lands))}. Not you? Cancel it.
      </Text>
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   cancel.isPending && { opacity: 0.5 }]}
                 disabled={cancel.isPending}
                 onPress={() => cancel.mutate()}>
        <Text style={s.btnText}>
          {cancel.isPending ? "cancelling…" : "Cancel recovery"}
        </Text>
      </Pressable>
      {err ? <Note bad style={[s.mut, { color: C.warn }]}>{err}</Note> : null}
    </Card>
  );
}

function TwoFactorCard({ enabled, left }: {
  enabled: boolean; left?: number;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  // the live code: what confirms an enrollment, and what turning 2FA off
  // ALWAYS demands on top of elevation, elevated or not — switching the
  // second factor off is a downgrade, so the authenticator being removed
  // must still be in hand
  const [code, setCode] = useState("");
  const [enroll, setEnroll] =
    useState<{ secret: string; qr: string } | null>(null);
  // whether that enrollment is for a first authenticator: once one is on,
  // the form is finished, even when the answer that said so was lost
  const [first, setFirst] = useState(false);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  const fail = (e: unknown) => setMsg({ text: explain(e), bad: true });
  // confirm, turn off and regenerate each replace the recovery codes
  const failSheet = (e: unknown) => {
    if (!answerLost(e)) { fail(e); return; }
    setCode("");
    setCodes(null);
    lostSheetRefetch(qc);
    setMsg({ text: sheetAnswerLost({ totp_enabled: enabled,
                                    recovery_codes_left: left }), bad: true });
  };
  const start = useMutation({
    mutationFn: () => client!.totpEnroll(),
    onSuccess: (r) => { setMsg(null); setEnroll(r); setFirst(!enabled); },
    onError: (e) => {
      // "current one-time code required to re-enroll" means 2FA is
      // already ON server-side and this card's cached state is stale
      // (enabled from the web or another device). The enroll branch has
      // no code field, so retrying can never succeed — refetch the
      // truth so the card flips to its enabled form, and say what
      // happened instead of explain()'s clock-skew reading.
      if (String(e).includes("re-enroll")) {
        qc.invalidateQueries({ queryKey: ["me"] });
        setMsg({ text: "Two-step sign-in is already on for this account — "
                       + "it was turned on elsewhere. Showing the "
                       + "current state.", bad: false });
        return;
      }
      fail(e);
    },
  });
  const confirm = useMutation({
    mutationFn: () => client!.totpConfirm(enroll!.secret, code),
    onSuccess: (r) => {
      setEnroll(null); setCode("");
      if (r.recovery_codes?.length) setCodes(r.recovery_codes);
      setMsg({ text: (enabled ? "Your new authenticator is set up — the "
                       + "old one no longer works"
                     : "Two-step sign-in is on") + " — you were signed out "
                     + "everywhere else." + smsPauseNote(qc, r)
                     + membersRemovedNote(r), bad: false });
      // setEnroll(null) above already re-rendered the card; without this
      // it shows the "off" form under the "on" message until ["me"] lands
      // needs_2fa too: the tabs layout's forced-2FA lockout lifts on it and
      // re-sends this phone's push registration and widget credential,
      // which the server refused while no factor was on
      patchQuery<Me>(qc, ["me"], { totp_enabled: true, needs_2fa: false,
        ...(r.recovery_codes ? { recovery_codes_left: r.recovery_codes.length }
                             : {}) });
      // a second-factor change removes members who joined through the
      // owner's recent invites, the same as a password change
      for (const k of ["sessions", "members", "invites"])
        qc.invalidateQueries({ queryKey: [k] });
      invalidateAfterRotation(qc);
    },
    onError: failSheet,
  });
  const disable = useMutation({
    mutationFn: () => client!.totpDisable(code),
    onSuccess: (r) => {
      setCode("");
      // a passkey stays, so the old recovery sheet was voided and this is
      // the one that stands — shown like the replace flow's
      if (r.recovery_codes?.length) setCodes(r.recovery_codes);
      // the server signs every other session and device out with it
      setMsg({ text: signedOutOthers("Two-step sign-in is off") + smsPauseNote(qc, r)
                     + membersRemovedNote(r), bad: false });
      patchQuery<Me>(qc, ["me"], { totp_enabled: false,
        ...(r.recovery_codes?.length
          ? { recovery_codes_left: r.recovery_codes.length } : {}) });
      // turning the factor off removes the members who joined through the
      // owner's recent invites, and the settings banner records them; it
      // pauses this person's webhooks too
      for (const k of ["sessions", "devices", "tokens", "members",
                       "invites", "settings", "webhooks"])
        qc.invalidateQueries({ queryKey: [k] });
      // and ends the support-access grants this person made
      invalidateAfterRotation(qc);
    },
    onError: (e) => {
      if (e instanceof NextCodeNeeded) {
        // the sheet may have spent the step the typed code belongs to
        setCode("");
        setMsg({ text: "Confirmed. Enter the next code from your app to "
                       + "turn two-step sign-in off.", bad: false });
        return;
      }
      if (/code_used|already (been )?used/i.test(String(e))) setCode("");
      failSheet(e);
    },
  });
  const regen = useMutation({
    mutationFn: () => client!.recoveryRegenerate(),
    onSuccess: (r) => {
      setCodes(r.recovery_codes);
      setCode("");
      patchQuery<Me>(qc, ["me"],
                     { recovery_codes_left: r.recovery_codes.length });
      // the old sheet's holders are signed out with it; tokens, webhooks,
      // invites and the text number are left alone, so only the session
      // and device lists moved — said as the web's security card says it
      setMsg(r.other_sessions_signed_out
        ? { text: "Your other browsers and devices were signed out.",
            bad: false } : null);
      for (const k of ["sessions", "devices"])
        qc.invalidateQueries({ queryKey: [k] });
    },
    onError: failSheet,
  });
  return (
    <Card>
      <H>Two-step sign-in</H>
      {enroll && !(first && enabled) ? (
        <>
          <Text style={s.mut}>
            Scan this QR with your authenticator app (or type the secret
            in manually), then enter the 6-digit code it shows to
            confirm. Your existing sign-in keeps working until you
            confirm.
          </Text>
          <View style={{ backgroundColor: "#fff", padding: 8,
                         alignSelf: "flex-start", borderRadius: 8 }}>
            <SvgXml xml={svgFromDataUri(enroll.qr)}
                    width={180} height={180} />
          </View>
          <Text style={s.mut} selectable>
            Secret (base32):{" "}
            <Text style={{ color: C.text, fontFamily: "monospace" }}>
              {enroll.secret}
            </Text>
          </Text>
          <TextInput {...fieldA11y("6-digit code from your authenticator")} style={s.input}
                     placeholder="6-digit code from your authenticator"
                     placeholderTextColor={C.mut}
                     keyboardType="number-pad"
                     value={code}
                     onChangeText={(t) => setCode(oneTimeCodeDigits(t))} />
          <View style={{ flexDirection: "row", gap: 8, marginTop: 6 }}>
            <Pressable accessibilityRole="button" style={[s.btn, (!code || confirm.isPending)
                         && { opacity: 0.5 }]}
                       disabled={!code || confirm.isPending}
                       onPress={() => confirm.mutate()}>
              <Text style={s.btnText}>
                {confirm.isPending ? "confirming…"
                  : enabled ? "Confirm and replace" : "Confirm and enable"}
              </Text>
            </Pressable>
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                       onPress={() => { setEnroll(null); setCode("");
                                        setMsg(null); }}>
              <Text style={[s.btnText, { color: C.mut }]}>cancel</Text>
            </Pressable>
          </View>
        </>
      ) : enabled ? (
        <>
          <View style={{ flexDirection: "row", alignItems: "center",
                         gap: 6 }}>
            <Pill text="enabled" tone="good" />
            <Text style={s.mut}>
              Signing in requires your password and a 6-digit code.
            </Text>
          </View>
          <TextInput {...fieldA11y("Current 6-digit code (required to turn off)")} style={s.input}
                     placeholder="current 6-digit code (required to turn off)"
                     placeholderTextColor={C.mut}
                     keyboardType="number-pad"
                     value={code}
                     onChangeText={(t) => setCode(oneTimeCodeDigits(t))} />
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                       { alignSelf: "flex-start", marginTop: 6 },
                       (!code || disable.isPending) && { opacity: 0.5 }]}
                     disabled={!code || disable.isPending}
                     onPress={() => disable.mutate()}>
            <Text style={[s.btnText, { color: C.warn }]}>
              {disable.isPending ? "turning off…"
                                  : "Turn off two-step sign-in"}
            </Text>
          </Pressable>
          {/* Turning off needs a code from the authenticator, so someone
              who LOST it has no way out from here. Replacing goes through
              the confirm-it's-you sheet instead, where "Lost your
              authenticator?" takes the password and a recovery code. */}
          <Text style={[s.mut, { marginTop: 8 }]}>
            New phone or lost your authenticator?{" "}
            <Text style={{ color: C.accent,
                           opacity: start.isPending ? 0.5 : 1 }}
                  onPress={() => {
                    if (start.isPending) return;
                    setCode(""); start.mutate();
                  }}>
              {start.isPending ? "starting…" : "Replace authenticator"}
            </Text>
          </Text>
        </>
      ) : (
        <>
          <Text style={s.mut}>
            After your password, sign-in asks for a 6-digit code from an
            authenticator app. Turning it on signs you out everywhere
            else.
          </Text>
          <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start",
                       marginTop: 6 },
                       start.isPending && { opacity: 0.5 }]}
                     disabled={start.isPending}
                     onPress={() => start.mutate()}>
            <Text style={s.btnText}>
              {start.isPending ? "starting…"
                                : "Turn on two-step sign-in"}
            </Text>
          </Pressable>
        </>
      )}
      {left !== undefined && (
        <Text style={[s.mut, { marginTop: 8 }]}>
          Recovery codes:{" "}
          <Text style={{ color: C.text, fontWeight: "700" }}>{left}</Text>
          {" unused"}
          {left <= 2 ? (
            <Text style={{ color: C.warn }}> — running low</Text>
          ) : null}
          {" · "}
          <Text style={{ color: C.accent,
                         opacity: regen.isPending ? 0.5 : 1 }}
                onPress={() => { if (!regen.isPending) regen.mutate(); }}>
            {regen.isPending ? "generating…" : "regenerate"}
          </Text>
        </Text>
      )}
      {codes && (
        <View style={{ backgroundColor: C.bg, borderColor: C.warn,
                       borderWidth: 1, borderRadius: 8, padding: 10,
                       marginTop: 8, gap: 4 }}>
          <Text style={{ color: C.text, fontSize: 13, fontWeight: "700" }}>
            Recovery codes — save these somewhere safe.
          </Text>
          <Text style={s.mut}>
            Each works once to sign in if you lose your authenticator or
            passkey; they won&apos;t be shown again.
          </Text>
          <Text style={{ color: C.text, fontFamily: "monospace",
                         fontSize: 14, lineHeight: 24 }} selectable>
            {codes.join("\n")}
          </Text>
          <SecretCopyButtons text={codes.join("\n")} what="codes" plural
                             onDone={() => setCodes(null)} />
        </View>
      )}
      {msg && (
        <Note bad={msg.bad} style={{ color: msg.bad ? C.bad : C.good, fontSize: 12,
                       marginTop: 4 }}
              onPress={() => setMsg(null)}>{msg.text}</Note>
      )}
    </Card>
  );
}

// ---- where you're signed in: browsers and phones, one list ----
function SessionsCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions"],
    queryFn: () => client!.sessions(), enabled: !!client });
  const devices = useQuery({ queryKey: ["devices"],
    queryFn: () => client!.devices(), enabled: !!client });
  const [msg, setMsg] = useState<string | null>(null);
  // the server has already revoked when this runs; what the user waits
  // for is the row leaving — so drop it from the cached list and refetch
  // only the list the write touched
  const done = (key: "sessions" | "devices") => {
    setMsg(null);
    qc.invalidateQueries({ queryKey: [key] });
  };
  const onErr = (e: unknown) => setMsg(explain(e));
  type SessionRow = { id: string; current: boolean };
  const revokeSession = useMutation({
    mutationFn: (id: string) => client!.sessionRevoke({ id }),
    onSuccess: (_r, id) => {
      removeFromList(qc, ["sessions"], "sessions",
                     (r: SessionRow) => r.id === id);
      done("sessions");
    },
    onError: onErr,
  });
  const revokeAll = useMutation({
    mutationFn: () => client!.sessionRevoke({ all_others: true }),
    onSuccess: () => {
      // the server signs out every other phone as well, so the Devices
      // card empties with the Sessions card
      removeFromList(qc, ["sessions"], "sessions",
                     (r: SessionRow) => !r.current);
      removeFromList(qc, ["devices"], "devices",
                     (d: SessionRow) => !d.current);
      done("sessions");
      qc.invalidateQueries({ queryKey: ["devices"] });
    },
    onError: onErr,
  });
  const revokeDevice = useMutation({
    mutationFn: (id: string) => client!.deviceRevoke({ id }),
    onSuccess: (_r, id) => {
      removeFromList(qc, ["devices"], "devices",
                     (d: SessionRow) => d.id === id);
      done("devices");
    },
    onError: onErr,
  });
  const rows = sessions.data?.sessions ?? [];
  const devs = devices.data?.devices ?? [];
  const anyOther = rows.some((r) => !r.current)
    || devs.some((d) => !d.current);
  // a shared login's roster is other visitors' — the server withholds it,
  // and an empty "where you're signed in" card would be untrue
  if (sessions.data?.hidden) return null;
  // One list: a browser and a phone are both "somewhere I am signed in".
  // Each row carries a plain name, when it was last used, and its own
  // sign-out, which asks first. A browser's row also says where it
  // connects from and when it expires (settings-index browserFacts): two
  // sign-ins from the same kind of browser are told apart by nothing else.
  type Row = { key: string; name: string; current: boolean; when: string;
               busy: boolean; out: () => void };
  const list: Row[] = [
    ...devs.map((d) => ({
      key: `d${d.id}`, current: !!d.current,
      name: d.device_name || (d.platform === "ios" ? "iPhone"
        : d.platform === "android" ? "Android phone" : "Phone"),
      when: d.last_seen ? `last used ${mmddyy(localDayOf(d.last_seen))}`
                        : `added ${mmddyy(localDayOf(d.created_at))}`,
      busy: revokeDevice.isPending && revokeDevice.variables === d.id,
      out: () => revokeDevice.mutate(d.id) })),
    ...rows.map((r) => ({
      key: `s${r.id}`, current: !!r.current,
      name: browserLabel(r.user_agent),
      when: browserFacts(r, mmddyy).join(" · "),
      busy: revokeSession.isPending && revokeSession.variables === r.id,
      out: () => revokeSession.mutate(r.id) })),
  ].sort((a, b) => Number(b.current) - Number(a.current));
  const anyBusy = revokeSession.isPending || revokeDevice.isPending;
  return (
    <Card>
      <H>Where you&apos;re signed in</H>
      <Text style={s.mut}>
        Every browser and phone signed in as you. Sign out one you
        don&apos;t recognise or no longer have.
      </Text>
      {/* a failed read is not "signed in nowhere else": it says so here */}
      <StaleLine query={sessions} />
      <StaleLine query={devices} />
      {sessions.data === undefined && sessions.isError && (
        <FailedLine q={sessions} what="the browsers you are signed in on" />)}
      {devices.data === undefined && devices.isError && (
        <FailedLine q={devices} what="the phones you are signed in on" />)}
      {list.map((r) => (
        <View key={r.key} style={s.row}>
          <View style={{ flex: 1 }}>
            <Text style={{ color: C.text, fontSize: 13,
                           fontWeight: "600" }}>
              {r.name}
              {r.current ? <Text style={{ color: C.good }}>
                {"  this phone"}</Text> : null}
            </Text>
            <Text style={s.mut}>{r.when}</Text>
          </View>
          {!r.current && (
            <Text accessibilityRole="button"
                  style={[{ color: C.accent, fontSize: 12, padding: 4 },
                          anyBusy && { opacity: 0.5 }]}
                  onPress={() => (anyBusy ? undefined
                    : confirmThen("signOutOne", { name: r.name }, r.out))}>
              {r.busy ? "signing out…" : "sign out"}
            </Text>
          )}
        </View>
      ))}
      {anyOther && (
        <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                     { alignSelf: "flex-start", marginTop: 8 },
                     revokeAll.isPending && { opacity: 0.5 }]}
                   disabled={revokeAll.isPending}
                   onPress={() => confirmThen("signOutOthers", {},
                     () => revokeAll.mutate())}>
          <Text style={[s.btnText, { color: C.warn }]}>
            {revokeAll.isPending ? "signing out…"
                                 : "Sign out everywhere else"}
          </Text>
        </Pressable>
      )}
      {msg && (
        <Note bad style={{ color: C.bad, fontSize: 12, marginTop: 4 }}
              onPress={() => setMsg(null)}>{msg}</Note>
      )}
    </Card>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  mut: { color: C.mut, fontSize: 12, lineHeight: 17 },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14,
           paddingHorizontal: 10, paddingVertical: 8, marginTop: 6 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 16, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
  row: { flexDirection: "row", alignItems: "center", gap: 8,
         borderTopColor: C.border,
         borderTopWidth: StyleSheet.hairlineWidth,
         paddingVertical: 7 },
  signOut: { marginHorizontal: 12, marginTop: 14, borderRadius: 10,
             backgroundColor: C.card, borderColor: C.border, borderWidth: 1,
             paddingVertical: 12, alignItems: "center" },
  signOutText: { color: C.bad, fontSize: 15, fontWeight: "600" },
});
