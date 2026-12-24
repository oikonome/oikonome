// Notifications — what the household sends, and to whom. Every role has
// "My email and push" (their own copy). The owner also has three rows
// that open screens of their own — the household's schedule, who gets
// household email and push, text messages — plus a test push and "send
// today's email now". Saved to the same settings the web edits.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { router } from "expo-router";
import { useEffect, useRef, useState } from "react";
import { Linking, Pressable, StyleSheet, Switch, Text, TextInput,
         View } from "react-native";
import PullRefresh from "../components/pull-refresh";
import { At, confirmThen, DemoHold, NavRow, OwnerManages, RoleLoading,
         SettingsScreen }
  from "../components/settings-kit";
import { VerifyEmailCard } from "../components/verify-email-card";

import { FailedLine, StaleLine } from "../components/loaded";
import { Card, H, SharedLock, Skeleton, Note } from "../components/ui";
import { errText, Client, EmailSchedule, SettingsView,
         type MemberNotify } from "../lib/api";
import { patchList, patchQuery, saveSettings, seedSettings, SETTINGS_SAVES } from "../lib/cache";
import { registerNativePush } from "../lib/push";
import { useSession } from "../lib/session";
import { ext } from "../ext";
import { C, mmddyy } from "../lib/theme";
import { checkbox } from "../lib/a11y";
import { EMAIL_KIND_LABEL, EMAIL_KINDS, kindOffNote, localDayOf, looksLikeMailbox,
         NEED_BASE_URL, oneTimeCodeDigits, PLAIN_KIND, PLAIN_LABEL, plainOffered, plainOn, prefOn, recipientDuplicate, recipientEditBody, resendHeld,
         withPref }
  from "../lib/pure";
import { CADENCES, cadenceOf, rebaseSched, storedSched }
  from "../lib/schedule";
import { listedMember, mailList, mailListLine, TAKE_OFF_LIST,
         EMAIL_STYLE_LABEL, EMAIL_STYLES, hourLabel, MAIL_NAMES, zoneLine }
  from "../lib/settings-index";
import { useMe, useOwner, useSharedLock } from "../lib/viewer";
import { zoneLabel } from "../lib/zone";
import { fieldA11y } from "../components/field";
import { MyEmailCard, MyPushCard } from "./settings";

export default function Notifications() {
  const { client } = useSession();
  const qc = useQueryClient();
  const owner = useOwner();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  // the three rows' status lines ride reads the sub-screens share
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client && owner });
  const notify = useQuery({ queryKey: ["notify-status"],
    queryFn: () => client!.notifyStatus(), enabled: !!client && owner });
  // who signs in: the mail-list row counts the ones a fixed list leaves out
  const members = useQuery({ queryKey: ["members"],
    queryFn: () => client!.members(), enabled: !!client && owner });
  const reach = settings.data?.email_reach?.daily ?? null;
  const n = notify.data;
  const phones = n?.native_push_devices ?? 0;
  return (
    <SettingsScreen
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                        progressBackgroundColor={C.card}
                        onRefresh={() => Promise.all(
                          ["me", "settings", "notify-status"].map((k) =>
                            qc.invalidateQueries({ queryKey: [k] })))} />}>
      {/* hosted mail goes to confirmed addresses only — the way to a
          fresh link sits with the mail it holds up, for every role */}
      <VerifyEmailCard me={me.data}
        note="Household email reaches you once the address is confirmed." />
      {/* my own copy: every role's, the owner's included */}
      <At card="mine">
        <DemoHold><MyEmailCard /><MyPushCard /></DemoHold>
      </At>
      {!owner && !!me.data && (
        <Text style={[s.center, { fontSize: 13 }]}>
          The owner sets when household email goes out.
        </Text>
      )}
      {owner && (<>
        <NavRow label="Household schedule"
                sub={reach?.text ?? "when each email goes out, and how"}
                warn={!!reach?.warn} href="/notifications-schedule" />
        <NavRow label="Who gets household email and push"
                sub={settings.data
                  ? mailListLine(
                      (settings.data.email_recipients as string[] | null)
                        ?? [], members.data?.users)
                  : null}
                href="/notifications-recipients" />
        <NavRow label="Text messages"
                sub={!n ? null
                  : !n.sms_available ? "not available on this server"
                  : n.phone_verified ? `${n.phone} · confirmed`
                  : n.phone ? "paused — confirm the number again"
                  : "no number yet"}
                warn={!!n?.sms_available && !!n?.phone && !n?.phone_verified}
                href="/notifications-sms" />
        <At card="testpush"><TestPushCard phones={phones} /></At>
        <At card="sendnow"><SendNowCard /></At>
      </>)}
    </SettingsScreen>
  );
}

/** The owner's test: it reaches every phone and browser registered in
 *  the household, not this phone alone. Never on the shared login. */
function TestPushCard({ phones }: { phones: number }) {
  const { client } = useSession();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  // the test reaches every member's devices: not the shared login's to send
  const lock = useSharedLock("grant");
  const test = useMutation({
    // a token the relay marked dead is revived by registering again, and
    // the launch-time registration runs once per sign-in: re-check it
    // here, or the test answers "no live push subscription" to a phone
    // that is signed in and allowed notifications
    mutationFn: async () => {
      await registerNativePush(client!, { recheck: true });
      return client!.notifyTest("push");
    },
    onSuccess: (d) => setMsg({ bad: false, text:
      d.delivered ? `Sent — delivered to ${d.delivered} device${
        d.delivered === 1 ? "" : "s"}.` : "Sent." }),
    onError: (e) => setMsg({ bad: true, text: errText(e) }),
  });
  if (me.data?.demo) return null;
  return (
    <Card>
      <H>Send a test push</H>
      <Text style={[s.gateHint, { textAlign: "left" }]}>
        Goes to every phone and browser registered in the household.
        {phones > 0 ? ` ${phones} phone${phones === 1 ? "" : "s"} `
                      + "registered through the app." : ""}
      </Text>
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   (test.isPending || !!lock) && { opacity: 0.5 }]}
                 disabled={test.isPending || !!lock}
                 onPress={() => { setMsg(null); test.mutate(); }}>
        <Text style={s.btnText}>
          {test.isPending ? "sending…" : "Send a test push"}
        </Text>
      </Pressable>
      {msg ? (
        <Note bad={msg.bad} style={{ color: msg.bad ? C.bad : C.good,
                                     fontSize: 12, marginTop: 6 }}
              onPress={() => setMsg(null)}>{msg.text}</Note>
      ) : null}
    </Card>
  );
}

export function HouseholdSchedule() {
  const { client } = useSession();
  const qc = useQueryClient();
  // This screen writes the HOUSEHOLD's schedule — owner config. Nobody
  // else is shown it (Notifications hands them their own switches
  // instead), members included: the server drops these fields from anyone
  // else's save. A deep link lands the same way.
  const viewer = !useOwner();
  const known = !!useMe().data;
  const query = useQuery({
    queryKey: ["settings"],
    queryFn: () => client!.settingsFull(),
    select: (v) => (v.email_schedule as EmailSchedule | null) ?? null,
    enabled: !!client,
  });
  // who each saved cadence actually reaches (the server's notify/reach):
  // "nobody receiving it" in amber, as on the web
  const reachQ = useQuery({
    queryKey: ["settings"],
    queryFn: () => client!.settingsFull(),
    select: (v) => v.email_reach ?? null,
    enabled: !!client,
  });
  // a channel toggle that saves but can never deliver is a lie — gate
  // SMS/push exactly like the web Settings page does
  const notify = useQuery({
    queryKey: ["notify-status"],
    queryFn: () => client!.notifyStatus(),
    enabled: !!client,
  });
  // The shared demonstration login cannot switch a scheduled text ON (the
  // server refuses it); one already on can still be turned off.
  const smsLock = useSharedLock("grant");
  const smsOk = !smsLock && !!notify.data?.sms_available
    && !!notify.data?.phone_verified;
  // any channel that can deliver: web push (VAPID), a relay for the mobile
  // app (this phone can register itself), or a phone already registered
  // The shared demonstration login cannot register this phone (the server
  // refuses it a new outbound destination) and cannot switch a scheduled
  // push on; one already on can still be turned off.
  const pushLock = useSharedLock("grant");
  const pushOk = !pushLock && (!!notify.data?.push_available
                                || !!notify.data?.native_push_available
                                || (notify.data?.native_push_devices ?? 0) > 0);
  const [sched, setSched] = useState<EmailSchedule | null>(null);
  const [openCad, setOpenCad] = useState<string | null>(null);
  // the zone the hours are kept in — household's own, else the server's
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  const household = me.data?.timezone_source === "household"
    ? (me.data.timezone ?? "") : "";
  const instanceZone = me.data?.instance_timezone ?? "";
  // auto-save like the web: every change posts immediately; an error
  // refetches back to server truth instead of leaving a lying switch
  // The schedule saves whole and `sched` is a copy from when the screen
  // opened, so each edit is laid over the schedule stored NOW: only the
  // fields it changed move, and a change saved on another device
  // meanwhile is kept. One save at a time, so each edit's read sees the
  // one before it.
  const save = useMutation({
    mutationFn: async (v: { mine: EmailSchedule; base: EmailSchedule;
                            cad: (typeof CADENCES)[number] }) => {
      // the full view, not the schedule alone: its list_versions are what
      // the save is checked against (saveSettings)
      const cur = await client!.settingsFull();
      const live = (cur.email_schedule as EmailSchedule | null) ?? {};
      const sent = rebaseSched(v.mine, v.base, live, v.cad);
      const r = await saveSettings(qc, client!, { email_schedule: sent }, cur);
      return { r, stored: storedSched(r, sent) };
    },
    scope: SETTINGS_SAVES,
    onSuccess: ({ r, stored }, v) => {
      seedSettings(qc, { ...r, email_schedule: stored });
      // show what was stored, keeping any edit made since this one went out
      setSched((cur) => cur && rebaseSched(cur, v.mine, stored));
    },
    onError: () => { setSched(null); void query.refetch(); },
  });
  // The copy on screen follows the stored schedule whenever no edit is on
  // its way: the first answer may be the disk cache from days ago, and the
  // refetch behind it is what is stored now.
  useEffect(() => {
    if (query.data !== undefined && !save.isPending)
      setSched(query.data ?? {});
  }, [query.data, save.isPending]);
  // a state updater must stay pure (React may run it twice); the POST
  // goes out beside the setState, from the same computed value
  const upd = (cad: (typeof CADENCES)[number],
               patch: Record<string, unknown>) => {
    const was = cadenceOf(sched, cad);
    const next: EmailSchedule = { ...sched, [cad]: { ...was, ...patch } };
    setSched(next);
    // the base carries the same filled-in cadence, so only `patch` counts
    // as this edit's change
    save.mutate({ mine: next, base: { ...sched, [cad]: was }, cad });
  };

  if (!known) return <RoleLoading />;
  if (viewer) return <SettingsScreen><OwnerManages /></SettingsScreen>;

  return (
    <SettingsScreen
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                                      progressBackgroundColor={C.card}
                                      onRefresh={() => query.refetch()} />}>
      {query.isPending && <Skeleton />}
      {/* the schedule is one read: a failed one says so where it sits, and
          kept answers carry the stale line */}
      <StaleLine query={query} />
      {query.data === undefined && query.isError && (
        <FailedLine q={query} what="the email schedule" />)}
      {sched && (
        <Text style={[s.center, { fontSize: 12, paddingBottom: 0 }]}>
          Times are in {zoneLine(household ? zoneLabel(household) : "",
                                 instanceZone ? zoneLabel(instanceZone) : "")}
          {" — "}
          <Text style={{ color: C.accent }} accessibilityRole="link"
                onPress={() => router.push(
                  "/settings-household?card=timezone" as never)}>
            change under Household</Text>.
        </Text>
      )}
      {sched && CADENCES.map((cad) => {
        const c = cadenceOf(sched, cad);
        // the web's resting-state sentence: when · how it goes out, or
        // "off"
        const when = cad === "daily"
          ? `every day at ${hourLabel(c.hour)}`
          : cad === "monthly"
            ? `on the 1st at ${hourLabel(c.hour)}`
            : `on Jan 1 at ${hourLabel(c.hour)}`;
        const chans = [
          c.on ? (cad === "daily"
            ? `email (${EMAIL_STYLES[c.summary ? "summary" : "detail"]})`
            : "email") : null,
          c.sms ? "text message" : null,
          c.push ? "push" : null,
        ].filter(Boolean).join(", ");
        const open = openCad === cad;
        return (
          <Card key={cad}>
            <View style={s.row}>
              <H>{MAIL_NAMES[cad]}</H>
              <Text style={{ color: C.accent, fontSize: 13 }}
                    onPress={() => setOpenCad(open ? null : cad)}>
                {open ? "Done" : chans ? "Change" : "Turn on"}
              </Text>
            </View>
            <Text style={{ color: C.mut, fontSize: 12 }}>
              {chans ? `${when} · ${chans}` : "Off"}
              {/* and what keeps the list's addresses off it, in the
                  server's words, as on the web (absent from an older
                  server) */}
              {reachQ.data?.[cad].warn ? (
                <Text style={{ color: C.warn }}> · nobody receiving it{
                  reachQ.data[cad].why ? ` — ${reachQ.data[cad].why}` : ""}</Text>
              ) : null}
            </Text>
            {open && (
              <>
                {/* the web's am/pm hour picker, as chips — never a raw
                    0-23 number box */}
                <Text style={[s.lbl, { marginTop: 4 }]}>Time</Text>
                <View style={{ flexDirection: "row", flexWrap: "wrap",
                               gap: 6, paddingVertical: 4 }}>
                  {Array.from({ length: 24 }, (_, h) => h).map((h) => (
                    <Pressable accessibilityRole="button" key={h}
                      style={[s.day, c.hour === h && s.dayOn]}
                      onPress={() => upd(cad, { hour: h })}>
                      <Text style={{ color: c.hour === h
                                       ? C.text : C.mut, fontSize: 11 }}>
                        {hourLabel(h)}
                      </Text>
                    </Pressable>
                  ))}
                </View>
                <View style={s.row}>
                  <Text style={s.lbl}>Email</Text>
                  <Switch value={!!c.on}
                          accessibilityLabel={`${MAIL_NAMES[cad]} by email`}
                          onValueChange={(on) => upd(cad, { on })}
                          trackColor={{ true: C.accent, false: C.hover }}
                          thumbColor={C.text} />
                </View>
                {/* only an OFF switch is locked: one already on can always
                    be turned off, as on the web */}
                <SharedLock note={pushOk || c.push ? null : pushLock}>
                <View style={s.row}>
                  <Text style={s.lbl}>Push</Text>
                  <Switch value={!!c.push} disabled={!pushOk && !c.push}
                          accessibilityLabel={`${MAIL_NAMES[cad]} as a push`}
                          onValueChange={(push) => upd(cad, { push })}
                          trackColor={{ true: C.accent, false: C.hover }}
                          thumbColor={C.text} />
                </View>
                </SharedLock>
                {!pushOk && !pushLock && notify.data !== undefined && (
                  <Text style={s.gateHint}>
                    Push needs a signed-in phone with notifications
                    allowed.
                  </Text>
                )}
                {/* the email's own summary/detail choice — summary = the
                    verdict card alone, detail = the full report.
                    Deliberately NOT linked to the Today page's
                    toggle. */}
                {cad === "daily" && (
                  <>
                    {/* the choice only applies to a sent email — with
                        the email off the control is inert, so it must
                        LOOK inert (the web uses a disabled <select>;
                        here that's the same dim + hint the gated
                        Switches get) */}
                    <View style={[s.row, !c.on && { opacity: 0.5 }]}>
                      <Text style={s.lbl}>{EMAIL_STYLE_LABEL}</Text>
                      <View style={{ flexDirection: "row",
                                     borderColor: C.border, borderWidth: 1,
                                     borderRadius: 999,
                                     overflow: "hidden" }}>
                        {(["summary", "detail"] as const).map((f) => {
                          const on =
                            (c.summary ? "summary" : "detail") === f;
                          return (
                            <Text key={f}
                                  onPress={c.on ? () =>
                                    upd(cad, { summary: f === "summary" })
                                    : undefined}
                                  style={{ paddingHorizontal: 12,
                                           paddingVertical: 4,
                                           fontSize: 12,
                                           backgroundColor: on ? C.hover
                                                               : undefined,
                                           color: on ? C.text : C.mut,
                                           fontWeight: on ? "600"
                                                          : "400" }}>
                              {EMAIL_STYLES[f]}
                            </Text>
                          );
                        })}
                      </View>
                    </View>
                    {!c.on && (
                      <Text style={s.gateHint}>
                        Turn the email on to choose its style.
                      </Text>
                    )}
                  </>
                )}
                <SharedLock note={smsOk || c.sms ? null : smsLock}>
                <View style={s.row}>
                  <Text style={s.lbl}>Text message</Text>
                  <Switch value={!!c.sms} disabled={!smsOk && !c.sms}
                          accessibilityLabel={`${MAIL_NAMES[cad]} by text message`}
                          onValueChange={(sms) => upd(cad, { sms })}
                          trackColor={{ true: C.accent, false: C.hover }}
                          thumbColor={C.text} />
                </View>
                </SharedLock>
                {/* why SMS is off, only from a read that answered: an
                    unread setup is not "isn't configured" */}
                {!smsOk && !smsLock && notify.data !== undefined && (
                  <Text style={s.gateHint}>
                    {!notify.data?.sms_available
                      ? "Text messages aren't set up on this server."
                      : notify.data.phone
                        ? "Texts are paused until you confirm the number "
                          + "under Text messages."
                        : "Add a phone number under Text messages first."}
                  </Text>
                )}
              </>
            )}
          </Card>
        );
      })}
      {/* changes save themselves (the web idiom) — the only thing left
          to say is when one didn't */}
      {save.isError ? (
        <Text style={[s.center, { color: C.bad }]}>
          Couldn&apos;t save — reloaded the server&apos;s settings.
        </Text>
      ) : null}
    </SettingsScreen>
  );
}

// ---- who gets household email and push — ONE list, one row per person.
// The people who can sign in come first (their email and push switches are
// the ones their own "My email and push" flips), then the outside
// addresses the owner added. The owner's own row is not here: it lives in
// "My email and push". Every add/remove/mute IS the save (the web's
// auto-save idiom), and each tap posts only the field it changed
// (pure.recipientEditBody): the schedule and the mute list ride from a
// copy loaded earlier, and sent along with an unrelated edit they would
// put back a cadence changed on another device or a member's own "turn
// off for me". ----
type RecipStatus = {
  email: string; owner: boolean; muted?: boolean;
  delivery: "bouncing" | "complained" | null;
  delivery_reason: string | null;
  invite?: "invited" | "accepted" | "declined" | "expired" | null;
  via?: string;
  prefs?: Partial<Record<string, boolean>>;
};

/** What one person who can sign in receives (the web's MemberNotifyRow):
 *  email — on the household's mail, receiving, which kinds — and push,
 *  with the devices the switch governs. Every switch is the one their own
 *  "My email and push" flips, so the two views agree. */
function MemberNotifyRow({ n, busy, sending, onChange, onAdd, listed,
                           resending, onResend, onUnlist }: {
  // puts their address on the household's list (an invitation goes out)
  onAdd?: () => void;
  // their address is on the list (settings-index listedMember): it can be
  // taken off, and the invitation sent again while that would help
  listed?: ReturnType<typeof listedMember>;
  resending?: boolean;
  onResend?: () => void;
  onUnlist?: () => void;
  n: MemberNotify; busy: boolean;
  // which kinds the household sends at all; one it does not send reads
  // as off here, whatever this person chose for it
  sending?: Partial<Record<string, boolean>>;
  onChange: (body: { push_muted?: boolean; email_muted?: boolean;
                     email_pref?: { kind: string; on: boolean } }) => void;
}) {
  const devices = [
    n.push_browsers
      ? `${n.push_browsers} browser${n.push_browsers === 1 ? "" : "s"}` : null,
    n.push_phones
      ? `${n.push_phones} phone${n.push_phones === 1 ? "" : "s"}` : null,
  ].filter(Boolean).join(", ") || "no device registered";
  return (
    <View style={{ paddingLeft: 8, paddingBottom: 8, gap: 6,
                   opacity: busy ? 0.6 : 1 }}>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
        <Text style={[s.sub, { width: 40 }]}>email</Text>
        {!n.on_mail && !n.mail_listed ? (
          <Text style={[s.gateHint, { textAlign: "left", flex: 1 }]}>
            not on the list
            {onAdd ? (<>{" · "}
              <Text style={{ color: C.accent }} accessibilityRole="button"
                    onPress={busy ? undefined : onAdd}>add them</Text></>)
              : null}
          </Text>
        ) : (<>
          {!n.on_mail && (
            <Text style={s.sub}>listed, not receiving yet</Text>
          )}
          <Switch value={!n.email_muted} disabled={busy}
                  accessibilityLabel="household email to this person"
                  onValueChange={(on) => onChange({ email_muted: !on })} />
          {!n.email_muted && (
            <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6,
                           flex: 1 }}>
              {EMAIL_KINDS.map((k) => {
                const off = sending ? kindOffNote(k, sending) : null;
                const on = !off && prefOn(n.email_prefs, k);
                return (
                  <Pressable key={k} disabled={busy || !!off}
                    accessibilityRole="checkbox"
                    accessibilityLabel={EMAIL_KIND_LABEL[k]}
                    accessibilityState={{ checked: on, disabled: !!off }}
                    onPress={() => onChange({ email_pref: { kind: k, on: !on } })}>
                    <Text style={{ color: on ? C.text : C.mut, fontSize: 12 }}>
                      {on ? "☑" : "☐"} {EMAIL_KIND_LABEL[k]}
                      {off ? " (off)" : ""}
                    </Text>
                  </Pressable>
                );
              })}
              {plainOffered(n.email_prefs) && (
                <Pressable disabled={busy}
                  accessibilityRole="checkbox"
                  accessibilityLabel={PLAIN_LABEL}
                  accessibilityState={{ checked: plainOn(n.email_prefs) }}
                  onPress={() => onChange({ email_pref: {
                    kind: PLAIN_KIND, on: !plainOn(n.email_prefs) } })}>
                  <Text style={{ color: plainOn(n.email_prefs) ? C.text : C.mut,
                                 fontSize: 12 }}>
                    {plainOn(n.email_prefs) ? "☑" : "☐"} {PLAIN_LABEL}
                  </Text>
                </Pressable>
              )}
            </View>
          )}
        </>)}
      </View>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
        <Text style={[s.sub, { width: 40 }]}>push</Text>
        <Switch value={!n.push_muted} disabled={busy}
                accessibilityLabel="household push to this person's devices"
                onValueChange={(on) => onChange({ push_muted: !on })} />
        <Text style={s.sub}>{devices}</Text>
      </View>
      {listed?.listed && (
        <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
          {listed.resend && onResend ? (
            <Text style={{ color: C.accent, fontSize: 12, padding: 4 }}
                  accessibilityRole="button"
                  onPress={busy || resending ? undefined : onResend}>
              {resending ? "sending…" : listed.resend}
            </Text>
          ) : null}
          {onUnlist ? (
            <Text style={{ color: C.mut, fontSize: 12, padding: 4 }}
                  accessibilityRole="button"
                  onPress={busy ? undefined : onUnlist}>
              {TAKE_OFF_LIST}
            </Text>
          ) : null}
        </View>
      )}
    </View>
  );
}

export function HouseholdMail() {
  const owner = useOwner();
  const known = !!useMe().data;
  if (!known) return <RoleLoading />;
  if (!owner) return <SettingsScreen><OwnerManages /></SettingsScreen>;
  return (
    <SettingsScreen>
      <DemoHold><HouseholdMailCard /></DemoHold>
    </SettingsScreen>
  );
}

function HouseholdMailCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const members = useQuery({ queryKey: ["members"],
    queryFn: () => client!.members(), enabled: !!client });
  const d = settings.data as (Record<string, unknown> | undefined);
  const recipients = (d?.email_recipients as string[] | null) ?? [];
  const muted = ((d?.email_muted as string[] | null) ?? [])
    .map((x) => x.toLowerCase());
  const status = (d?.email_recipient_status as RecipStatus[] | null)
    ?? [];
  // which kinds the household sends at all (the schedule), so a report
  // that is off reads as off on every row
  const schedule = settings.data?.email_schedule as EmailSchedule | null
    | undefined;
  const sending = Object.fromEntries(CADENCES.map(
    (c) => [c, !!cadenceOf(schedule, c).on]));
  // a new recipient is a new destination for the household's mail, which
  // the shared demonstration login may not add; mute and remove stay live
  const lockAdd = useSharedLock("grant");
  // an added address is mailed only after it accepts an invitation, and a
  // server with no public address cannot send one — adding would save an
  // address that never receives anything
  const notify = useQuery({ queryKey: ["notify"],
    queryFn: () => client!.notifyStatus(), enabled: !!client });
  const needBaseUrl = !!notify.data?.invites_need_base_url;
  const [draft, setDraft] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [resending, setResending] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      client!.settingsSave(body),
    // one at a time, with every other settings save: each reply is the
    // whole stored view, and the last one to land must be the last sent
    scope: SETTINGS_SAVES,
    // the list, the mute marks and the new row all read ["settings"]:
    // patch it on the tap so they move at once, and let the reply (the
    // full view, with the server's recipient status) settle it
    onMutate: async (body) => {
      await qc.cancelQueries({ queryKey: ["settings"] });
      const prev = qc.getQueryData<SettingsView>(["settings"]);
      const patch: Partial<SettingsView> = {};
      // a recipient edit names one address; apply it to the cached list
      // so the row moves on the tap, before the reply brings the stored one
      const plus = body.email_recipients_added as string[] | undefined;
      const minus = new Set(((body.email_recipients_removed as
        string[] | undefined) ?? []).map((x) => x.toLowerCase()));
      if (plus || minus.size) {
        const cur = (prev?.email_recipients as string[] | null) ?? [];
        const kept = cur.filter((x) => !minus.has(x.toLowerCase()));
        const have = new Set(kept.map((x) => x.toLowerCase()));
        patch.email_recipients = [...kept, ...(plus ?? []).filter(
          (x) => !have.has(x.toLowerCase()))];
      }
      if ("email_muted" in body)
        patch.email_muted = body.email_muted as string[];
      patchQuery<SettingsView>(qc, ["settings"], patch);
      return { prev };
    },
    onSuccess: (v) => {
      seedSettings(qc, v);
      // the roster's rows say who is on the list
      qc.invalidateQueries({ queryKey: ["members"] });
    },
    onError: (e, _b, ctx) => {
      setErr(errText(e));
      // a rejected save must snap back to server truth
      if (ctx?.prev) qc.setQueryData(["settings"], ctx.prev);
      else qc.invalidateQueries({ queryKey: ["settings"] });
    },
  });
  // Taps on a kind not yet answered, oldest first. The saves go out one at
  // a time (the scope), and each reply is the whole stored view, which
  // cannot hold a tap still waiting its turn; drawing these over whatever
  // the cache holds keeps a later switch from flicking back when an
  // earlier reply lands, and a refused tap simply drops out.
  const [pending, setPending] = useState<
    { id: number; email: string; kind: string; on: boolean }[]>([]);
  const nextId = useRef(0);
  const prefSave = useMutation({
    mutationFn: (v: { email: string; kind: string; on: boolean }) =>
      client!.settingsSave({ email_prefs_set:
        { address: v.email, kind: v.kind, on: v.on } }),
    scope: SETTINGS_SAVES,
    onMutate: (v) => {
      const id = ++nextId.current;
      setPending((p) => [...p, { id, ...v }]);
      return { id };
    },
    onSuccess: (v) => { setErr(null); seedSettings(qc, v); },
    onError: (e) => {
      setErr(errText(e));
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    onSettled: (_r, _e, _v, ctx) =>
      setPending((p) => p.filter((x) => x.id !== ctx?.id)),
  });
  // one person's switches, written where their own doors write; the reply
  // is the row as the roster now shows it
  const memberNotify = useMutation({
    mutationFn: (v: { id: string } & Parameters<
      NonNullable<typeof client>["memberNotify"]>[1]) =>
      client!.memberNotify(v.id, v),
    onSuccess: (r, v) => {
      patchList(qc, ["members"], "users",
                (u: { id: string }) => u.id === v.id,
                (u) => ({ ...u, notify: r.notify }));
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (e) => setErr(errText(e)),
  });
  const setMuted = (email: string, on: boolean) =>
    save.mutate(recipientEditBody({ kind: "mute", email, on, muted }));
  const remove = (email: string) =>
    save.mutate(recipientEditBody({ kind: "remove", email, recipients }));
  // "Take off the list", asked in words read from a FRESH copy of the
  // list: the cached one may be from before another device took the
  // other addresses off, and then the question would say others stay on
  // it while the removal empties it (an empty list mails everyone who
  // signs in). When it said others stay, the save asks the server to
  // change nothing if that is no longer so (only_if_recipients_remain).
  // A read that fails falls back to the cached copy; the server still
  // holds the rule. (web: Settings.tsx unlistFresh)
  const unlist = async (email: string) => {
    let list = recipients, st = status;
    try {
      const v = await qc.fetchQuery({ queryKey: ["settings"],
        queryFn: () => client!.settingsFull(), staleTime: 0 });
      const fresh = v as unknown as Record<string, unknown>;
      list = (fresh.email_recipients as string[] | null) ?? [];
      st = (fresh.email_recipient_status as RecipStatus[] | null) ?? status;
    } catch { /* the cached copy; the server holds the rule */ }
    const on = listedMember(list, email, st);
    if (!on.listed) return;      // already off, from somewhere else
    confirmThen("unlistMember", { name: email, last: on.last }, () =>
      save.mutate({
        ...recipientEditBody({ kind: "remove", email, recipients: list }),
        ...(on.last ? {} : { only_if_recipients_remain: true }) }));
  };
  const addAddress = (v: string) =>
    save.mutate(recipientEditBody({ kind: "add", email: v, recipients }));
  // "they never got it" is the owner's to fix, for an outside address and
  // for a person who signs in alike
  const resend = (email: string) => {
    setResending(email);
    client!.recipientInviteResend(email)
      .then((r) => {
        // a held-back resend says why; nothing moved
        const held = resendHeld(r, email);
        if (held) { setErr(held); return; }
        setErr(null);
        // the badge flips to "invitation sent" now; the refetch brings
        // the server's full status
        patchList<SettingsView, RecipStatus>(qc,
          ["settings"], "email_recipient_status",
          (x) => x.email.toLowerCase() === email.toLowerCase(),
          { invite: "invited" });
        qc.invalidateQueries({ queryKey: ["settings"] });
      })
      .catch((e) => setErr(errText(e)))
      .finally(() => setResending(null));
  };
  const add = () => {
    const v = draft.trim();
    if (needBaseUrl) { setErr(NEED_BASE_URL); return; }
    if (!looksLikeMailbox(v)) {
      setErr("That doesn't look like an email address."); return;
    }
    // same words as the web add box, the owner's own address included:
    // the owner is mailed by construction
    const dupe = recipientDuplicate(v, recipients,
      status.find((x) => x.owner)?.email);
    if (dupe) { setErr(dupe); setDraft(""); return; }
    setErr(null); setDraft("");
    addAddress(v);
  };
  const badge = (st: RecipStatus | undefined): [string, string] => {
    if (!st) return ["not saved yet", C.mut];
    if (st.delivery)
      return [st.delivery === "complained"
        ? "marked as spam" : "not arriving", C.bad];
    if (st.invite === "accepted") return ["invitation accepted", C.good];
    if (st.invite === "invited") return ["invitation sent", C.warn];
    if (st.invite === "expired") return ["invitation expired", C.warn];
    if (st.invite === "declined") return ["declined", C.mut];
    return ["not invited", C.warn];
  };
  // the people who can sign in, the owner aside — and the addresses on
  // the list that belong to none of them
  const people = (members.data?.users ?? []).filter((u) => !u.me);
  const list = mailList(recipients, members.data?.users);
  const outside = list.outside;
  const rows = pending.reduce(
    (acc, x) => withPref(acc, x.email, x.kind, x.on), status);
  return (
    <Card>
      <H>Who gets household email and push</H>
      <Text style={[s.gateHint, { textAlign: "left" }]}>
        Your own copy is under My email and push.
      </Text>
      <StaleLine query={members} />
      {members.data === undefined && members.isError && (
        <FailedLine q={members} what="the people who can sign in" />)}
      {settings.data === undefined && settings.isError && (
        <FailedLine q={settings} what="the mail list" />)}
      {people.map((u) => {
        const on = listedMember(recipients, u.email, status);
        return (
        <View key={u.id} style={{ paddingVertical: 6 }}>
          <Text style={{ color: C.text, fontSize: 13, fontWeight: "600" }}
                numberOfLines={1}>{u.email}</Text>
          {u.notify ? (
            <MemberNotifyRow n={u.notify} sending={sending}
              busy={(memberNotify.isPending
                     && memberNotify.variables?.id === u.id)
                    || save.isPending}
              onAdd={lockAdd || needBaseUrl ? undefined
                : () => addAddress(u.email)}
              listed={on} resending={resending === u.email}
              onResend={() => resend(u.email)}
              onUnlist={() => void unlist(u.email)}
              onChange={(body) => memberNotify.mutate({ id: u.id, ...body })} />
          ) : null}
          <Text style={[s.gateHint, { textAlign: "left" }]}>
            Can sign in — remove them under Household.
          </Text>
        </View>);
      })}
      {outside.map((email) => {
        const st = rows.find(
          (x) => x.email.toLowerCase() === email.toLowerCase());
        const isMuted = muted.includes(email.toLowerCase());
        const [label, color] = badge(st);
        // a bouncing-but-accepted recipient keeps Resend — accepting
        // clears the bounce, so re-inviting is the recovery path
        const canResend = st
          && (st.delivery
              || (st.invite !== "accepted" && st.invite !== "declined"));
        return (
          <View key={email} style={{ paddingVertical: 6,
                                     opacity: isMuted ? 0.6 : 1 }}>
            <View style={[s.row, { gap: 8, justifyContent: "flex-start" }]}>
              <Text style={{ fontSize: 16,
                             color: isMuted ? C.mut : C.accent }}
                    accessibilityRole="checkbox"
                    accessibilityLabel={`Send to ${email}`}
                    accessibilityState={{ checked: !isMuted }}
                    onPress={() => setMuted(email, !isMuted)}>
                {isMuted ? "☐" : "☑"}
              </Text>
              <View style={{ flex: 1 }}>
                <Text style={{ color: C.text, fontSize: 13 }}
                      numberOfLines={1}>{email}</Text>
                <Text style={{ color, fontSize: 11 }}>
                  {isMuted ? "not receiving" : label}
                </Text>
              </View>
              {canResend ? (
                <Text style={{ color: C.accent, fontSize: 12, padding: 4 }}
                      accessibilityRole="button"
                      onPress={() => resend(email)}>
                  {resending === email ? "sending…"
                    : st?.invite ? "Resend" : "Invite"}
                </Text>
              ) : null}
              <Text style={{ color: C.mut, fontSize: 12, padding: 4 }}
                    accessibilityRole="button"
                    onPress={() => confirmThen("removeRecipient",
                      { name: email }, () => remove(email))}>
                Remove
              </Text>
            </View>
            {st && !isMuted && (
              <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6,
                             marginTop: 4 }}>
                {EMAIL_KINDS.map((k) => {
                  // a kind the household does not send reads as off for
                  // everyone; each person's choice returns when it is on
                  const off = kindOffNote(k, sending);
                  const on = !off && prefOn(st.prefs, k);
                  return (
                    <Pressable key={k} disabled={!!off}
                      accessibilityRole="checkbox"
                      accessibilityLabel={`${email} gets ${
                        EMAIL_KIND_LABEL[k]}`}
                      accessibilityState={{ checked: on, disabled: !!off }}
                      style={[s.day, on && s.dayOn,
                              off ? { opacity: 0.5 } : null]}
                      onPress={() => prefSave.mutate({ email, kind: k,
                                                       on: !on })}>
                      <Text style={{ color: on ? C.text : C.mut,
                                     fontSize: 12 }}>
                        {on ? "☑" : "☐"} {EMAIL_KIND_LABEL[k]}
                        {off ? " · off" : ""}
                      </Text>
                    </Pressable>
                  );
                })}
                {plainOffered(st.prefs) && (
                  <Pressable
                    accessibilityRole="checkbox"
                    accessibilityLabel={`${email} gets plain-text email`}
                    accessibilityState={{ checked: plainOn(st.prefs) }}
                    style={[s.day, plainOn(st.prefs) && s.dayOn]}
                    onPress={() => prefSave.mutate({ email, kind: PLAIN_KIND,
                      on: !plainOn(st.prefs) })}>
                    <Text style={{ color: plainOn(st.prefs) ? C.text : C.mut,
                                   fontSize: 12 }}>
                      {plainOn(st.prefs) ? "☑" : "☐"} {PLAIN_LABEL}
                    </Text>
                  </Pressable>
                )}
              </View>
            )}
          </View>
        );
      })}
      {lockAdd ? (
        <Text style={[s.gateHint, { textAlign: "left" }]}>{lockAdd}</Text>
      ) : (<>
      <View style={{ flexDirection: "row", gap: 8, marginTop: 6 }}>
        <TextInput {...fieldA11y("Add an email address")}
                   style={[s.hour, { flex: 1, textAlign: "left" }]}
                   placeholder="partner@example.com"
                   placeholderTextColor={C.mut} autoCapitalize="none"
                   keyboardType="email-address"
                   value={draft} onChangeText={setDraft}
                   onSubmitEditing={add} />
        <Pressable accessibilityRole="button" style={[s.btn, !draft.trim() && { opacity: 0.5 }]}
                   disabled={!draft.trim()} onPress={add}>
          <Text style={s.btnText}>Add</Text>
        </Pressable>
      </View>
      {needBaseUrl && !err ? (
        <Text style={[s.gateHint, { textAlign: "left", color: C.warn }]}>
          {NEED_BASE_URL}
        </Text>
      ) : null}
      {draft.trim() && !err && !needBaseUrl ? (
        <Text style={s.gateHint}>
          Not added yet — press Add to save and invite.
        </Text>
      ) : null}
      {err ? (
        <Note bad style={{ color: C.bad, fontSize: 12 }}
              onPress={() => setErr(null)}>{err}</Note>
      ) : null}
      <Text style={[s.gateHint, { textAlign: "left" }]}>
        Adding someone emails them an invitation right away — they start
        getting household email once they accept.
      </Text>
      {/* with no list, everyone who can sign in is mailed; the first
          address saved makes it a fixed list, and they are no longer on
          it until each is added */}
      {list.warnFixed ? (
        <Text style={[s.gateHint, { textAlign: "left", color: C.warn }]}>
          Right now everyone who can sign in gets household email. Adding
          the first address here makes this a fixed list: the people above
          stop getting email until you add each of them too.
        </Text>
      ) : null}
      </>)}
    </Card>
  );
}

// Text messages: verify + test + remove. The consent block is compliance
// surface — one checkbox per message program, gating the send-code
// button; deliberately not persisted, ticked in the same interaction
// that submits the number.
export function TextMessages() {
  const owner = useOwner();
  const known = !!useMe().data;
  if (!known) return <RoleLoading />;
  if (!owner) return <SettingsScreen><OwnerManages /></SettingsScreen>;
  return (
    <SettingsScreen>
      <DemoHold><PhoneCard /></DemoHold>
    </SettingsScreen>
  );
}

function PhoneCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  // a test text reaches the household's phone: not the shared login's to send
  const pushLock = useSharedLock("grant");
  const notify = useQuery({
    queryKey: ["notify-status"],
    queryFn: () => client!.notifyStatus(),
    enabled: !!client,
  });
  // setting, verifying or clearing the number is refused the shared
  // demonstration login: a number a visitor verified would keep receiving
  // the household's summaries after the visit
  const phoneLock = useSharedLock("grant");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [consent, setConsent] = useState(false);
  // a test SMS is a real (paid) text — one tap, one message; the web
  // button disables the same way while its request is in flight
  const [testing, setTesting] = useState(false);
  // send-code and verify are paid/real actions too — one tap, one request
  const [busy, setBusy] = useState<"send" | "verify" | "remove" | null>(null);
  const [msg, setMsgRaw] = useState<{ text: string; bad: boolean } | null>(
    null);
  const setMsg = (text: string, bad = true) => setMsgRaw({ text, bad });
  const n = notify.data;
  type NotifyStatus = Awaited<ReturnType<Client["notifyStatus"]>>;
  const done = (patch: Partial<NotifyStatus>) => {
    patchQuery<NotifyStatus>(qc, ["notify-status"], patch);
    qc.invalidateQueries({ queryKey: ["notify-status"] });
  };
  // the same clear door for a verified number and a paused one: a paused
  // number may be a phone the owner doesn't recognise, and it must not stay
  // on the card until some other number is verified
  const removeBtn = (
    <Pressable accessibilityRole="button" style={[s.btn, { backgroundColor: C.hover },
                       busy === "remove" && { opacity: 0.5 }]}
               disabled={busy !== null}
               onPress={() => { setBusy("remove");
                 client!.notifyPhone("")
                   .then(() => done({ phone: null, phone_verified: false,
                                      phone_pending: null,
                                      phone_paused_at: null }))
                   .catch((e) => setMsg(errText(e)))
                   .finally(() => setBusy(null)); }}>
      <Text style={[s.btnText, { color: C.mut }]}>
        {busy === "remove" ? "removing…" : "Remove"}
      </Text>
    </Pressable>
  );
  if (!n || !n.sms_available) {
    if (n && n.sms_entitled === false)
      return (
        <Text style={[s.center, { fontSize: 12 }]}>
          Text messages aren&apos;t available on this account — your
          daily email and alerts arrive by email and push.
        </Text>
      );
    if (n)
      // say why the section is empty, like the web — a silently missing
      // channel reads as a broken app
      return (
        <Text style={[s.center, { fontSize: 12 }]}>
          Text messages are not set up on this server (it needs Twilio
          credentials in its environment).
        </Text>
      );
    // a failed read is not "not configured": it says so where the card sits
    if (notify.isLoadingError)
      return <FailedLine q={notify} what="the text and push setup" />;
    return null;
  }
  return (
    <Card>
      <H>Text messages</H>
      {n.phone_verified ? (
        <>
          <Text style={{ color: C.text, fontSize: 14 }}>
            {n.phone}{" "}
            <Text style={{ color: C.good, fontSize: 12 }}>confirmed</Text>
          </Text>
          <View style={{ flexDirection: "row", gap: 8, marginTop: 6 }}>
            <Pressable accessibilityRole="button" style={[s.btn, (testing || !!pushLock)
                                         && { opacity: 0.5 }]}
                       disabled={testing || !!pushLock}
                       onPress={() => { setTesting(true);
                         client!.notifyTest("sms")
                           .then(() => setMsg("Test sent.", false))
                           .catch((e) => setMsg(errText(e)))
                           .finally(() => setTesting(false)); }}>
              <Text style={s.btnText}>
                {testing ? "sending…" : "Send a test text"}
              </Text>
            </Pressable>
            <SharedLock note={phoneLock}>{removeBtn}</SharedLock>
          </View>
        </>
      ) : (
        <SharedLock note={phoneLock}>
          {n.phone ? (
            // A password, login-address or two-factor change pauses the
            // number until a fresh code sent to it is typed back, so a
            // phone someone else verified stops receiving the summaries.
            // No code goes out by itself: the owner retypes the number (it
            // is only shown masked), or removes one they don't recognise.
            <View style={{ marginBottom: 6 }}>
              <Text style={{ color: C.warn, fontSize: 13 }}>
                Texts to {n.phone} are paused
                {/* a UTC timestamp: the local day it fell on */}
                {n.phone_paused_at
                  ? ` since ${mmddyy(localDayOf(n.phone_paused_at))}` : ""} until you
                confirm the number again — type it below and tap Send code.
              </Text>
              <View style={{ flexDirection: "row", marginTop: 6 }}>
                {removeBtn}
              </View>
            </View>
          ) : null}
          <Pressable style={{ flexDirection: "row", gap: 8,
                              alignItems: "flex-start" }}
                     {...checkbox(consent, "Yes, text me my budget verdict. I agree "
                       + "to receive recurring automated texts from Oikonome "
                       + "telling me whether I am on budget, on the schedule I set "
                       + "above — about one message a day, up to ~30/month. Msg & "
                       + "data rates may apply. Reply STOP to cancel or HELP for "
                       + "help.")}
                     onPress={() => setConsent((x) => !x)}>
            <Text style={{ color: consent ? C.accent : C.mut,
                           fontSize: 16 }}>
              {consent ? "☑" : "☐"}
            </Text>
            <Text style={{ color: C.text, fontSize: 12, flex: 1,
                           lineHeight: 17 }}>
              <Text style={{ fontWeight: "700" }}>
                Yes, text me my budget verdict.{" "}
              </Text>
              I agree to receive recurring automated texts from Oikonome
              telling me whether I am on budget, on the schedule I set
              above — about one message a day, up to ~30/month. Msg &amp;
              data rates may apply. Reply STOP to cancel or HELP for
              help.
            </Text>
          </Pressable>
          <Text style={[s.gateHint, { textAlign: "left" }]}>
            Consent is not a condition of purchase and is not required
            to use Oikonome.
          </Text>
          <Text style={[s.gateHint, { textAlign: "left" }]}>
            {ext.legal.terms && ext.legal.privacy ? (
              <>
                Separately, our{" "}
                <Text style={{ color: C.accent }}
                      onPress={() => Linking.openURL(ext.legal.terms!)}>
                  Terms
                </Text>
                {" and "}
                <Text style={{ color: C.accent }}
                      onPress={() => Linking.openURL(ext.legal.privacy!)}>
                  Privacy Policy
                </Text>
                {" apply to your use of Oikonome. "}
              </>
            ) : null}
            We never sell or share your phone number.
          </Text>
          <View style={{ flexDirection: "row", gap: 8, marginTop: 6 }}>
            <TextInput {...fieldA11y("Phone number")}
                       style={[s.hour, { flex: 1, textAlign: "left" }]}
                       placeholder="+12175551234"
                       placeholderTextColor={C.mut}
                       keyboardType="phone-pad"
                       value={phone} onChangeText={setPhone} />
            <Pressable accessibilityRole="button" style={[s.btn,
                         (!phone.trim() || !consent || busy !== null)
                           && { opacity: 0.5 }]}
                       disabled={!phone.trim() || !consent || busy !== null}
                       onPress={() => { setBusy("send");
                         client!.notifyPhone(phone.trim(),
                                             ["summary"])
                           .then(() => { setMsg("Code sent — enter it "
                                                + "below.", false);
                                         done({ phone_pending:
                                                  phone.trim() }); })
                           .catch((e) => setMsg(errText(e)))
                           .finally(() => setBusy(null)); }}>
              <Text style={s.btnText}>
                {busy === "send" ? "sending…"
                  : n.phone_pending ? "Send the code again" : "Send code"}
              </Text>
            </Pressable>
          </View>
          {n.phone_pending && (
            <View style={{ flexDirection: "row", gap: 8, marginTop: 6 }}>
              <TextInput {...fieldA11y("6-digit code")}
                         style={[s.hour, { flex: 1, textAlign: "left" }]}
                         placeholder="6-digit code"
                         placeholderTextColor={C.mut}
                         keyboardType="number-pad"
                         value={code}
                         onChangeText={(t) => setCode(oneTimeCodeDigits(t))} />
              <Pressable accessibilityRole="button" style={[s.btn,
                           (!code || busy !== null) && { opacity: 0.5 }]}
                         disabled={!code || busy !== null}
                         onPress={() => { setBusy("verify");
                           client!.notifyPhoneVerify(code)
                             .then(() => { setMsg("Number confirmed.", false);
                                           setCode("");
                                           done({ phone: n.phone_pending,
                                                  phone_verified: true,
                                                  phone_pending: null }); })
                             .catch((e) => setMsg(errText(e)))
                             .finally(() => setBusy(null)); }}>
                <Text style={s.btnText}>
                  {busy === "verify" ? "confirming…" : "Confirm"}
                </Text>
              </Pressable>
            </View>
          )}
        </SharedLock>
      )}
      {msg ? (
        <Note bad={msg.bad}
              style={{ color: msg.bad ? C.bad : C.good, fontSize: 12,
                       marginTop: 6 }}
              onPress={() => setMsgRaw(null)}>{msg.text}</Note>
      ) : null}
    </Card>
  );
}

function SendNowCard() {
  const { client } = useSession();
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // a shared demonstration login cannot mail the household's members
  const sendLock = useSharedLock("grant");
  return (
    <Card>
      <H>Send today&apos;s email now</H>
      <Text style={s.gateHint}>
        Goes to everyone who gets household email, even with the daily
        email off. No text or push is sent, and the scheduled email
        still goes out.
      </Text>
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   busy && { opacity: 0.5 }]}
                 disabled={busy || !!sendLock}
                 onPress={() => confirmThen("sendNow", {}, () => {
                   setBusy(true);
                   client!.jobsEmail()
                     .then((r) =>
                       setMsg(`Sent to your recipients: ${r.subject}`))
                     .catch((e) => setMsg(errText(e)))
                     .finally(() => setBusy(false)); })}>
        <Text style={s.btnText}>
          {busy ? "sending…" : "Send today's email now"}
        </Text>
      </Pressable>
      {msg ? (
        <Note bad={!(msg.startsWith("Sent"))}
              style={{ color: msg.startsWith("Sent") ? C.good : C.bad,
                       fontSize: 12, marginTop: 6 }}
              onPress={() => setMsg(null)}>{msg}</Note>
      ) : null}
    </Card>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  center: { color: C.mut, textAlign: "center", padding: 20 },
  row: { flexDirection: "row", alignItems: "center",
         justifyContent: "space-between", paddingVertical: 4 },
  lbl: { color: C.mut, fontSize: 14 },
  sub: { color: C.mut, fontSize: 12, lineHeight: 17 },
  hour: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
          borderRadius: 8, color: C.text, fontSize: 14, minWidth: 56,
          paddingHorizontal: 10, paddingVertical: 6, textAlign: "center" },
  save: { backgroundColor: C.btn, borderRadius: 10, marginHorizontal: 12,
          marginTop: 8, paddingVertical: 12, alignItems: "center" },
  day: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
         borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  dayOn: { borderColor: C.accent, backgroundColor: C.hover },
  gateHint: { color: C.mut, fontSize: 11, textAlign: "right",
              marginTop: -2 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 14, paddingVertical: 8 },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
});
