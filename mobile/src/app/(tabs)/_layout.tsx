import { Ionicons } from "@expo/vector-icons";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Tabs, useRouter } from "expo-router";
import { SvgXml } from "react-native-svg";
import { useEffect, useRef, useState } from "react";
import { Alert, ColorValue, Image, Modal, Pressable, ScrollView, Text,
         View } from "react-native";

import { AccountExit, SupportAccessExit } from "../../components/account-exits";
import LensSwitch from "../../components/lens-switch";
import { Lockout } from "../../components/lockout";
import { ext } from "../../ext";
import { seedSettings } from "../../lib/cache";
import { RESTART_EXPECTED_S, RESTART_TEASER, RESTART_WARN_S, backInLabel, mePollMs, restartFailing, restartPhase, splitBroadcast,
         warnPopupText, warnProgress } from "../../lib/restart-page";
import { pickRestartFact } from "../../lib/restart-facts";
import { useHouseholdThemeSave } from "../../lib/theme-save";
import { useSession } from "../../lib/session";
import { deviceZone } from "../../lib/zone";
import { accountTheme, retriesZoneAdopt, SIGN_IN_AGAIN, twoFactorRecheck,
         failLine, verifyNagDue, zoneToAdopt } from "../../lib/pure";
import { C, getThemeMode, mmddyy, setThemeMode,
         settlePendingTheme, themeOwnChoice, themePendingPick }
  from "../../lib/theme";
import { themePick, themeRule } from "../../lib/settings-index";
import { ApiError, errText, type Me } from "../../lib/api";

// the brand row the web header carries — mark + wordmark
function Brand() {
  return (
    <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
      <Image source={require("../../../assets/images/splash-icon.png")}
             style={{ width: 22, height: 22 }} />
      <Text style={{ color: C.text, fontSize: 19, fontWeight: "700" }}>
        Oikonome
      </Text>
    </View>
  );
}

// The web header's alerts bell, on every tab: a tap opens /alerts, the
// badge is the active-alert count in the worst active severity's colour.
// The More tab keeps its badge too — the bell is where the web puts it,
// the tab badge is what the phone already had.
function AlertsBell({ count, tone }: { count: number; tone: string }) {
  const router = useRouter();
  return (
    <Pressable accessibilityRole="button" onPress={() => router.push("/alerts" as never)}
               hitSlop={10}
               accessibilityLabel={count > 0
                 ? `Alerts, ${count} active` : "Alerts"}
               style={{ marginRight: 14, padding: 2 }}>
      <Ionicons name="notifications-outline" size={22} color={C.text} />
      {count > 0 && (
        <View style={{ position: "absolute", top: -3, right: -6,
                       minWidth: 16, minHeight: 16, borderRadius: 8,
                       paddingHorizontal: 3, alignItems: "center",
                       justifyContent: "center",
                       backgroundColor: tone === "bad" ? C.bad
                         : tone === "warn" ? C.warn : C.accent }}>
          {/* the badge rides the icon's corner and cannot move out of
              the way, so its count grows only so far */}
          <Text style={{ color: C.bg, fontSize: 10, fontWeight: "700" }}
                maxFontSizeMultiplier={1.6}>
            {count > 99 ? "99+" : count}
          </Text>
        </View>
      )}
    </Pressable>
  );
}

type IconName = keyof typeof Ionicons.glyphMap;
// the tab glyphs stay brand-blue in both states, like the More list and
// the web rail — focus reads from the fill (solid vs outline) and label
const icon = (name: IconName) =>
  ({ focused }: { color: ColorValue; focused: boolean }) =>
    <Ionicons name={focused ? name : `${name}-outline` as IconName}
              size={22} color={C.accent} />;

// reboot choreography for a signed-in phone (the web's RebootCountdown):
// the pop-up while the countdown runs, then a full-screen restarting page
// while the server is away (restartPhase; the layout refreshes the reads
// when it answers) — the reader always sees SOMETHING, and gets back in
// without lifting a finger.
function RebootCountdown({ deadline, message, failing, seen }: {
  deadline: string; message: string; failing: boolean; seen: "out" | "back" | null;
}) {
  const [now, setNow] = useState(Date.now());
  const left = Math.max(0,
    Math.round((new Date(deadline).getTime() - now) / 1000));
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const { head, body } = splitBroadcast(message);
  const phase = restartPhase(deadline, now, failing, seen);
  if (phase === "none") return null;
  if (phase === "warn")
    return <RestartWarning left={left} head={head} body={body} />;
  return <RestartPage deadline={deadline} head={head} body={body} now={now} />;
}

// The minute before a restart: a pop-up in the middle of whatever screen
// is open (the web's RestartWarning), because a thin line at the top went
// unnoticed. "OK" folds it into a red pill that keeps counting.
function RestartWarning({ left, head, body }: {
  left: number; head: string; body: string[];
}) {
  const [folded, setFolded] = useState(false);
  const [total] = useState(() => Math.max(RESTART_WARN_S, left));
  const { title, message } = warnPopupText(head, body);
  if (folded)
    return (
      <View style={{ alignItems: "center", paddingTop: 6 }}>
        <View accessibilityLiveRegion="polite"
              style={{ backgroundColor: C.danger, borderRadius: 999,
                       paddingHorizontal: 14, paddingVertical: 6 }}>
          <Text style={{ color: C.onDanger, fontSize: 13, fontWeight: "600",
                         fontVariant: ["tabular-nums"] }}>
            ⚠ {title} · {left}s</Text>
        </View>
      </View>
    );
  return (
    <Modal transparent animationType="fade" visible
           onRequestClose={() => setFolded(true)}>
      <View style={{ flex: 1, backgroundColor: "rgba(0,0,0,0.6)",
                     alignItems: "center", justifyContent: "center", padding: 24 }}>
        <View accessibilityRole="alert"
              style={{ width: "100%", maxWidth: 380, backgroundColor: C.card,
                       borderRadius: 18, borderWidth: 1, borderColor: C.bad,
                       padding: 22, alignItems: "center" }}>
          <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
            <SvgXml xml={LOGO_XML} width={22} height={22} />
            <Text style={{ color: C.text, fontSize: 17, fontWeight: "600" }}>Oikonome</Text>
          </View>
          <Text style={{ color: C.bad, fontSize: 64, fontWeight: "800", marginTop: 8,
                         fontVariant: ["tabular-nums"] }}>{left}</Text>
          <Text style={{ color: C.mut, fontSize: 12, marginTop: -6 }}>seconds</Text>
          <View style={{ height: 5, borderRadius: 3, overflow: "hidden", alignSelf: "stretch",
                         flexDirection: "row", backgroundColor: C.border, marginTop: 12 }}>
            <View style={{ flex: warnProgress(left, total), backgroundColor: C.bad }} />
            <View style={{ flex: 100 - warnProgress(left, total) }} />
          </View>
          <Text style={{ color: C.text, fontSize: 18, fontWeight: "700", textAlign: "center",
                         marginTop: 12 }}>{title}</Text>
          <Text style={{ color: C.mut, fontSize: 14, lineHeight: 21, textAlign: "center",
                         marginTop: 8 }}>{message}</Text>
          <Text style={{ color: C.text, fontSize: 14, textAlign: "center", marginTop: 8 }}>
            The app pauses for about a minute and comes back by itself. You'll stay signed in.</Text>
          <Text style={{ color: C.accent, fontSize: 13, fontStyle: "italic", textAlign: "center",
                         marginTop: 12 }}>✨ {RESTART_TEASER}</Text>
          <Pressable accessibilityRole="button" onPress={() => setFolded(true)}
                     style={{ marginTop: 18, backgroundColor: C.danger, borderRadius: 10,
                              paddingVertical: 11, alignSelf: "stretch", alignItems: "center" }}>
            <Text style={{ color: C.onDanger, fontSize: 16, fontWeight: "600" }}>OK</Text>
          </Pressable>
        </View>
      </View>
    </Modal>
  );
}

const LOGO_XML = `<svg viewBox="0 0 100 100"><path d="M39.7 78.2 A30 30 0 1 1 60.3 78.2" fill="none" stroke="${C.accent}" stroke-width="11" stroke-linecap="round"/></svg>`;

// The full-screen page while the server is away (the web's RestartPage):
// the time it should be back, the operator's words, and a short read for
// the minute it takes.
function RestartPage({ deadline, head, body, now }: {
  deadline: string; head: string; body: string[]; now: number;
}) {
  const [fact] = useState(() => pickRestartFact());
  const gone = (now - new Date(deadline).getTime()) / 1000;
  const left = RESTART_EXPECTED_S - gone;
  const waiting = left <= 0;
  const pct = Math.min(100, Math.max(0, 100 * gone / RESTART_EXPECTED_S));
  const paras = body.length ? body : ["Routine maintenance. It should take about a minute."];
  return (
    <View accessibilityRole="summary" accessibilityLiveRegion="polite"
          style={{ position: "absolute", left: 0, right: 0, top: 0, bottom: 0,
                   zIndex: 999, backgroundColor: C.bg }}>
      <View style={{ flexDirection: "row", alignItems: "center",
                     justifyContent: "space-between", paddingHorizontal: 16,
                     paddingTop: 52, paddingBottom: 12 }}>
        <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
          <SvgXml xml={LOGO_XML} width={22} height={22} />
          <Text style={{ color: C.text, fontSize: 18, fontWeight: "600" }}>Oikonome</Text>
        </View>
        <View style={{ flexDirection: "row", alignItems: "center", gap: 6,
                       borderWidth: 1, borderColor: C.border, borderRadius: 999,
                       paddingHorizontal: 10, paddingVertical: 4 }}>
          <View style={{ width: 7, height: 7, borderRadius: 4, backgroundColor: C.accent }} />
          <Text style={{ color: C.text, fontSize: 12, fontVariant: ["tabular-nums"] }}>
            {backInLabel(left)}</Text>
        </View>
      </View>
      {/* two flex parts rather than a percentage width, so the bar fills
          the same way on every phone */}
      <View style={{ height: 5, flexDirection: "row", backgroundColor: C.border }}>
        <View style={{ flex: waiting ? 1 : pct, backgroundColor: C.accent,
                       opacity: waiting ? 0.5 : 1 }} />
        <View style={{ flex: waiting ? 0 : 100 - pct }} />
      </View>
      <Text style={{ color: C.mut, fontSize: 12, textAlign: "center", marginTop: 8 }}>
        This page refreshes by itself. No need to reload.</Text>
      <ScrollView contentContainerStyle={{ padding: 18, paddingBottom: 40 }}>
        {!!head && <Text style={{ color: C.accent, fontSize: 13, marginBottom: 4 }}>{head}</Text>}
        <Text style={{ color: C.text, fontSize: 26, fontWeight: "700", marginBottom: 12 }}>
          We'll be right back.</Text>
        {paras.map((t, i) => (
          <Text key={i} style={{ color: C.mut, fontSize: 14.5, lineHeight: 22, marginBottom: 10 }}>{t}</Text>
        ))}
        <View style={{ height: 1, backgroundColor: C.border, marginVertical: 18 }} />
        <Text style={{ color: C.accent, fontSize: 12 }}>While you wait · {fact.tag}</Text>
        <Text style={{ color: C.text, fontSize: 20, fontWeight: "600", marginTop: 4, marginBottom: 8 }}>
          {fact.title}</Text>
        <Text style={{ color: C.text, fontSize: 14.5, lineHeight: 24 }}>{fact.body}</Text>
      </ScrollView>
    </View>
  );
}

export default function TabsLayout() {
  const { client, serverUrl, signOut } = useSession();
  const router = useRouter();
  const qc = useQueryClient();
  // dismissal is keyed to the broadcast's message (the web keys its
  // sessionStorage entry the same way) — a NEW broadcast must reappear
  // after an old one was waved away
  const [bcDismissed, setBcDismissed] = useState<string | null>(null);
  // the last /api/me the NETWORK answered for this client — me.data may be
  // the snapshot restored from disk, which the zone adoption must not trust
  const freshMe = useRef<{ client: unknown; me: Me } | null>(null);
  const me = useQuery({
    queryKey: ["me"],
    queryFn: async () => {
      const c = client!;
      const r = await c.me();
      freshMe.current = { client: c, me: r };
      return r;
    },
    enabled: !!client,
    staleTime: 5 * 60_000,
    // A restart notice is set 30 seconds before the server goes down;
    // read only when stale, a phone left open never saw the countdown.
    // On a timer while the app is in front (focusManager pauses it behind):
    // every 15 s, and every 3 s around a restart (mePollMs), to see the
    // server return.
    refetchInterval: (q) => mePollMs(q.state.data?.broadcast?.deadline),
  });
  // The restart is over when /me answers again after failing past the
  // deadline, or answers without the notice while the page was up: every
  // read is marked stale, the open screen's first (the others catch up
  // when shown — all at once would meet a server that has just started).
  const [backFrom, setBackFrom] = useState<string | null>(null);
  const [outage, setOutage] = useState<string | null>(null);
  const covered = useRef(false);
  const bcDeadline = me.data?.broadcast?.deadline ?? null;
  const restartSeen = !bcDeadline ? null : outage === bcDeadline ? "out"
    : backFrom === bcDeadline ? "back" : null;
  // failed asks in a row: the errors counted since /me last answered, or
  // the tries of the ask under way (the web counts the same way)
  const [errsAtAnswer, setErrsAtAnswer] = useState(0);
  useEffect(() => { setErrsAtAnswer(me.errorUpdateCount); },
            // eslint-disable-next-line react-hooks/exhaustive-deps
            [me.dataUpdatedAt]);
  const meFailing = restartFailing(
    Math.max(me.failureCount, me.isError ? 1 : 0,
             me.isError ? me.errorUpdateCount - errsAtAnswer : 0), restartSeen);
  useEffect(() => {
    if (bcDeadline) {
      const page = restartPhase(bcDeadline, Date.now(), meFailing, restartSeen) === "page";
      // only a notice this session read from the network: a phone started
      // offline with a saved one has not watched the server go away
      if (page && meFailing && freshMe.current?.me.broadcast?.deadline === bcDeadline)
        setOutage(bcDeadline);
      covered.current = page;
      if (meFailing || restartSeen !== "out") return;
      setBackFrom(bcDeadline);
    } else if (!(covered.current || outage) || meFailing) return;
    setOutage(null); covered.current = false;
    void qc.invalidateQueries({ refetchType: "none" });
  }, [bcDeadline, restartSeen, outage, meFailing, me.dataUpdatedAt, me.errorUpdatedAt, qc]);
  const meErr = me.isError ? String(me.error) : "";
  // A household with no zone of its own keeps its hours on the instance's
  // clock — 2am mail for a hosted household west of the operator. The
  // first load on a hosted OWNER's phone while the household is still on
  // the instance default and the phone is somewhere else adopts the
  // phone's zone, once; More → Notifications names it and can change it.
  // adoptsDeviceZone holds the rest of the rule (self-hosted instances
  // keep following their configured zone). (web: App.tsx, same rule)
  // It runs on a network answer only (zoneToAdopt says why); a failed
  // attempt is retried on a later fresh answer unless the server refused.
  // An account still enrolling its second factor is not asked at all (the
  // server would refuse the write): the fresh answer after enrolment is.
  const zoneOffered = useRef(false);
  const zoneTries = useRef(0);
  useEffect(() => {
    if (!client || zoneOffered.current) return;
    const fresh = freshMe.current?.client === client
      ? freshMe.current.me : null;
    const zone = zoneToAdopt(fresh, deviceZone());
    if (!zone) return;
    zoneOffered.current = true;
    client.settingsSaveTimezone(zone, true)
      .then((v) => { seedSettings(qc, v);
                     qc.invalidateQueries({ queryKey: ["me"] }); })
      .catch((e) => {
        zoneTries.current += 1;
        if (retriesZoneAdopt(e instanceof ApiError ? e.status : 0,
                             zoneTries.current))
          zoneOffered.current = false;
      });
  }, [me.dataUpdatedAt, client, qc]);
  // This phone's push registration and its widget credential are sent
  // once per sign-in (session.tsx). An account still enrolling its second
  // factor is refused both, so the lockout clearing sends them again. That
  // happens when the factor is set up on THIS phone (More → Security): the
  // server keeps the enrolling device signed in. A factor set up on the
  // web signs this phone out instead, and the next sign-in sends them.
  const awaited2fa = useRef(false);
  useEffect(() => {
    if (!client || !me.data) return;
    if (me.data.needs_2fa) { awaited2fa.current = true; return; }
    if (!awaited2fa.current) return;
    awaited2fa.current = false;
    import("../../lib/push").then(({ registerNativePush }) =>
      registerNativePush(client, { recheck: true })).catch(() => {});
    if (serverUrl)
      import("../../lib/glance").then(({ ensureWidgetToken }) =>
        ensureWidgetToken(client, serverUrl)).catch(() => {});
  }, [me.data, client, serverUrl]);
  // the verify banner's resend: one mail per tap, not one per tap while
  // the first is still in flight
  const [resending, setResending] = useState(false);
  // demo resets on the hour — the web counts down mm:ss; a ticking
  // clock is the honest version of "soon". Demo instances only pay
  // for the ticker.
  const [demoCountdown, setDemoCountdown] = useState("");
  const isDemo = !!me.data?.demo;
  useEffect(() => {
    if (!isDemo) return;
    const tick = () => {
      const now = new Date();
      const secs = (59 - now.getMinutes()) * 60 + (60 - now.getSeconds());
      const m = Math.floor(secs / 60);
      const s0 = secs % 60;
      setDemoCountdown(`${m}:${String(s0).padStart(2, "0")}`);
    };
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [isDemo]);
  // The household's theme is the owner's pick (lib/settings-index.ts
  // themeRule): the owner's phone always follows it, and so does a
  // member's or a view-only person's until they pick one for this phone.
  // With nothing pinned the default is Auto, which follows the phone.
  // The palette resolves at bundle load, so an adopted change applies at
  // the next launch — the Theme card says so.
  const themePeek = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(),
    select: (v) => ({ theme: v.theme as string | undefined }),
    enabled: !!client, staleTime: 5 * 60_000 });
  const saveTheme = useHouseholdThemeSave(qc, client);
  useEffect(() => {
    // a pick made before the role was known comes first: the owner's is
    // saved the way the Theme card saves one (and waits again if the save
    // fails and nothing newer was picked), anyone else's makes this
    // phone's theme its own. The household's theme must not replace it
    // while it waits.
    const settled = settlePendingTheme(themePick(me.data),
      (m) => saveTheme(m, { waited: true }));
    if (settled !== null || themePendingPick() !== null) return;
    if (!themeRule(me.data, themeOwnChoice()).followsHousehold
        || !themePeek.data)
      return;
    const server = accountTheme(themePeek.data.theme);
    if (server && server !== getThemeMode())
      setThemeMode(server);
  }, [themePeek.data, me.data]);
  // the alerts bell count the web header carries — a badge on More
  const alerts = useQuery({
    queryKey: ["alerts"],
    queryFn: () => client!.alertsHistory(),
    enabled: !!client,
    staleTime: 60_000,
  });
  const unread = (alerts.data?.alerts ?? [])
    .filter((a) => a.active && !a.dismissed).length;
  // hosted instances can require 2FA. The web shell blocks the same way
  // (TwoFactorGate). An authenticator can be set up on this phone, under
  // Security, and the server keeps the enrolling device signed in — so that
  // is the way offered. Setting it up on the web instead signs every other
  // device out, this phone included: the button asks the server first, so
  // that case is said in words rather than a silent drop to the login
  // screen (the api layer has already cleared the dead token by then).
  if (me.data?.needs_2fa) {
    // Nor is the gate a toll: the server lets a factorless session erase
    // the household (owner) or leave it (anyone else), so the way out is
    // offered beside it, keyed on the role /api/me already answered (web:
    // TwoFactorGate). No export from here — that door wants the factor.
    return (
      <ScrollView style={{ flex: 1, backgroundColor: C.bg }}
                  contentContainerStyle={{ flexGrow: 1 }}
                  keyboardShouldPersistTaps="handled">
      <Lockout title="Secure your account"
        body={"Oikonome protects your financial data — before you "
              + "continue, add a second factor so a stolen password alone "
              + "can't reach your account. Set up an authenticator app "
              + "here, under Security. Set it up on the web app instead? "
              + "That signs this phone out — sign in again here after."}
        action={{ label: me.isFetching ? "Checking…"
                                       : "Set up an authenticator app",
                  onPress: () => {
          if (me.isFetching) return;
          me.refetch().then((r) => {
            const next = twoFactorRecheck({
              me: r.data && !r.isError ? r.data : null,
              errorStatus: r.isError
                ? (r.error instanceof ApiError ? r.error.status : 0)
                : null });
            if (next === "sign-in-again")
              Alert.alert(SIGN_IN_AGAIN, "This phone was signed out — "
                + "setting up a second factor on the web signs every "
                + "other device out.");
            else if (next === "set-up-here")
              router.push("/security" as never);
            else if (next === "unreachable")
              Alert.alert("Couldn't check your account",
                          r.error ? failLine(r.error, "your account", "phone").text
                                  : "Try again.");
          });
        } }}
        onOut={signOut} />
      <View style={{ paddingHorizontal: 24, paddingBottom: 24 }}>
        <AccountExit role={me.data?.role}
          exportHint={"Want a copy first? Secure the account, then "
                      + "download it under Settings → Banks & data."}
          onDone={signOut} />
      </View>
      </ScrollView>
    );
  }
  // an installed add-on's own frozen states — each brings the screen that
  // is its way out
  for (const l of ext.lockouts)
    if (l.matches(meErr))
      return <l.Screen onOut={signOut} />;
  if (meErr.includes("suspended")) {
    return (
      <Lockout title="Your account has been suspended"
        body={"Sign-in works but the account is on hold, usually while "
              + "something is sorted out with the operator. Your data is "
              + "intact — nothing has been deleted. If you think this is "
              + "a mistake, contact support and mention the email "
              + "address you sign in with."}
        exit={<SupportAccessExit />}
        onOut={signOut} />
    );
  }
  if (meErr.includes("scheduled for deletion")) {
    return (
      <Lockout title="This account is scheduled for deletion"
        body={"The grace window is still open, so nothing has been "
              + "erased yet and everything is recoverable — but the "
              + "account is frozen until someone cancels the deletion. "
              + "Contact support to cancel it, and mention the email "
              + "address you sign in with."}
        exit={<SupportAccessExit />}
        onOut={signOut} />
    );
  }
  // a signup nobody ever confirmed, frozen by the nightly sweep: the way
  // out is the emailed link, so this screen can ask for it again
  if (meErr.includes("never confirmed")) {
    return (
      <Lockout title="Confirm your email to keep this account"
        body={"The email address on this account was never confirmed, so "
              + "the account is frozen and will be deleted when the grace "
              + "period ends — with everything in it. We emailed a fresh "
              + "confirmation link to the address you sign in with. Open "
              + "it and press “Reopen this account” on the page it takes "
              + "you to — confirming the address alone does not bring the "
              + "account back. No email? Check spam, or resend it."}
        action={{ label: "Resend link", onPress: () => {
          if (resending) return;
          setResending(true);
          client!.verifyResend()
            .then((r) => Alert.alert(r.verified
              ? "This account is already reopened — pull to refresh."
              : "Confirmation email sent."))
            .catch((e) => Alert.alert("Resend failed", errText(e)))
            .finally(() => setResending(false));
        } }}
        exit={<SupportAccessExit />}
        onOut={signOut} />
    );
  }
  const bounce = me.data?.email_delivery;
  const broadcast = me.data?.broadcast;
  // badge color follows the worst ACTIVE severity, like the web bell
  const worst = (alerts.data?.alerts ?? [])
    .filter((a) => a.active && !a.dismissed)
    .reduce((w, a) => (a.severity === "bad" || a.severity === "error"
      ? "bad" : w === "bad" ? w
      : a.severity === "warn" ? "warn" : w), "info" as string);
  // the verify nudge waits 3 days and yields to the bounce banner —
  // two banners about the same address contradict each other
  const verifyDue = me.data?.hosted && me.data.verified === false
    && !bounce
    && verifyNagDue(me.data.created_at, me.data.verify_deadline);
  return (
    <View style={{ flex: 1, backgroundColor: C.bg }}>
      {/* a deadline broadcast is a RESTART: the web counts down, then
          overlays and reconnects itself — never a dismissible note */}
      {broadcast?.deadline ? (
        <RebootCountdown deadline={broadcast.deadline} failing={meFailing}
                         seen={restartSeen}
                         message={broadcast.message} />
      ) : broadcast && bcDismissed !== broadcast.message ? (
        <Text style={{ color: broadcast.severity === "warn"
                         ? C.warn : C.accent,
                       fontSize: 12, textAlign: "center",
                       paddingHorizontal: 12, paddingTop: 6 }}
              onPress={() => setBcDismissed(broadcast.message)}>
          {broadcast.message}
          {"  ✕"}
        </Text>
      ) : null}
      {verifyDue && (
        <Text style={{ color: C.warn, fontSize: 12,
                       textAlign: "center", paddingHorizontal: 12,
                       paddingTop: 6 }}
              onPress={() => {
                if (resending) return;
                setResending(true);
                client!.verifyResend()
                  .then((r) => Alert.alert(r.verified
                    ? "Already verified — pull to refresh."
                    : "Verification email sent."))
                  .catch((e) =>
                    Alert.alert("Resend failed", errText(e)))
                  .finally(() => setResending(false));
              }}>
          Verify your email — we sent a link to {me.data!.email}. No
          email? Tap to resend.
          {me.data!.verify_deadline
            ? ` Unconfirmed accounts are frozen on ${
                mmddyy(me.data!.verify_deadline)} and deleted a week later.`
            : ""}
        </Text>
      )}
      {bounce && (
        <Text style={{ color: C.bad, fontSize: 12, textAlign: "center",
                       paddingHorizontal: 12, paddingTop: 6 }}
              onPress={() => router.push("/security" as never)}>
          Your email isn&apos;t arriving —{" "}
          {bounce.state === "complained"
            ? "it was marked as spam, so we've stopped sending it."
            : bounce.bounce_type === "HardBounce"
              ? "the mail server says the address doesn't exist."
              : "we couldn't deliver to it."}
          {bounce.did_you_mean
            ? ` Did you mean ${bounce.did_you_mean}?` : ""}
          {" Scheduled emails are paused — tap to fix the address."}
        </Text>
      )}
      {me.data?.demo && (
        <Text style={{ color: C.warn, fontSize: 12,
                       textAlign: "center", paddingHorizontal: 12,
                       paddingTop: 6 }}>
          Demo instance — synthetic data; resets in {demoCountdown}.
        </Text>
      )}
      {/* no "view-only" label, the same as the web header: the role
          shows in what a viewer can and cannot do */}
      {renderTabs(unread, worst)}
    </View>
  );
}

function renderTabs(unread: number, worst = "warn") {
  const bell = () => <AlertsBell count={unread} tone={worst} />;
  return (
    <Tabs screenOptions={{
      headerStyle: { backgroundColor: C.bg },
      headerTintColor: C.text,
      headerShadowVisible: false,
      tabBarStyle: { backgroundColor: C.card, borderTopColor: C.border },
      tabBarActiveTintColor: C.accent,
      tabBarInactiveTintColor: C.mut,
      tabBarLabelStyle: { fontSize: 11, fontWeight: "600" },
      sceneStyle: { backgroundColor: C.bg },
      // background tabs stop rendering entirely (react-freeze) — tab
      // switches spend their frame budget on the tab being shown
      freezeOnBlur: true,
      headerRight: bell,
    }}>
      <Tabs.Screen name="index"
                   options={{ // the tab says where it goes, in the lens
                              // switch's own word; the header keeps the
                              // brand (headerTitle below)
                              title: "Today",
                              // the logo, like the web header's home link —
                              // full-color when focused, dimmed otherwise
                              tabBarIcon: ({ focused }) => (
                                <Image
                                  source={require("../../../assets/images/splash-icon.png")}
                                  style={{ width: 22, height: 22,
                                           opacity: focused ? 1 : 0.45 }} />
                              ),
                              headerTitle: () => <Brand />,
                              // the lens triad rides the header, in
                              // line with the logo — it names the view
                              // of the whole screen, not one card; the
                              // bell keeps its place at the far right
                              headerRight: () => (
                                <View style={{ flexDirection: "row",
                                               alignItems: "center" }}>
                                  <LensSwitch active="today" inHeader />
                                  {bell()}
                                </View>
                              ),
                            }} />
      <Tabs.Screen name="transactions"
                   options={{ title: "Transactions", tabBarIcon: icon("list") }} />
      <Tabs.Screen name="bills"
                   options={{ // the page is the web's "Bills & Income";
                              // five tabs leave the bar room for the
                              // short word only
                              title: "Bills & Income", tabBarLabel: "Bills",
                              tabBarIcon: icon("repeat") }} />
      <Tabs.Screen name="accounts"
                   options={{ title: "Accounts",
                              tabBarIcon: icon("wallet") }} />
      <Tabs.Screen name="more"
                   options={{ title: "More",
                              tabBarIcon: icon("ellipsis-horizontal"),
                              // active-alert count, the web bell's badge
                              tabBarBadge: unread > 0 ? unread : undefined,
                              tabBarBadgeStyle: {
                                backgroundColor: worst === "bad"
                                  ? C.bad : worst === "warn"
                                    ? C.warn : C.accent,
                                color: C.bg, fontSize: 10 } }} />
    </Tabs>
  );
}
