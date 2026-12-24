// Household — who shares the books: the people who can sign in, the
// names money belongs to, and the clock the household's days are cut by.
// The web's Settings → Household, card for card.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Alert, Pressable, ScrollView, StyleSheet, Text, TextInput, View }
  from "react-native";

import { explain } from "../components/account-exits";
import { fieldA11y } from "../components/field";
import { FailedLine, StaleLine } from "../components/loaded";
import PullRefresh from "../components/pull-refresh";
import { SecretCopyButtons } from "../components/secret-copy";
import { At, confirmThen, DemoHold, OwnerManages, RoleLoading,
         SettingsScreen }
  from "../components/settings-kit";
import { Card, H, Note, SharedLock } from "../components/ui";
import { ext } from "../ext";
import { Me } from "../lib/api";
import { patchList, patchQuery, removeFromList, seedSettings }
  from "../lib/cache";
import { inviteOutcome, type InviteOutcome } from "../lib/pure";
import { ROLE_WORDS, zoneLine } from "../lib/settings-index";
import { useSession } from "../lib/session";
import { useSingleFlight } from "../lib/single-flight";
import { C, mmddyy } from "../lib/theme";
import { useMe, useOwner, useSharedLock, useViewer } from "../lib/viewer";
import { deviceZone, knownZones, zoneLabel } from "../lib/zone";
import { PeopleCard } from "./settings";

export default function Household() {
  const qc = useQueryClient();
  const owner = useOwner();
  const viewer = useViewer();
  const lockGrant = useSharedLock("grant");
  const known = !!useMe().data;
  // nobody's role is known until the account read answers
  if (!known) return <RoleLoading />;
  // the roster is the owner's to read, and a member's; a view-only login
  // that follows a link here is told whose it is
  if (viewer) return <SettingsScreen><OwnerManages /></SettingsScreen>;
  return (
    <SettingsScreen
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                        progressBackgroundColor={C.card}
                        onRefresh={() => Promise.all(
                          ["members", "invites", "people", "me"].map((k) =>
                            qc.invalidateQueries({ queryKey: [k] })))} />}>
      <DemoHold>
        <At card="family">
          <SharedLock note={lockGrant}>
            <FamilyCard owner={owner} />
          </SharedLock>
        </At>
        <At card="people">
          <SharedLock note={lockGrant}><PeopleCard /></SharedLock>
        </At>
        {owner ? <At card="timezone"><TimeZoneCard /></At> : (
          <Text style={[s.mut, { marginHorizontal: 14, marginTop: 14 }]}>
            The owner sets the household&apos;s time zone and invites
            people.
          </Text>
        )}
        {/* cards an add-on mounts here belong to the owner: the server
            refuses anyone else */}
        {owner && ext.settingsCards.map((Extra, i) => <Extra key={i} />)}
      </DemoHold>
    </SettingsScreen>
  );
}

// ---- the household's time zone: the clock its days, its email hours and
// its calendar are cut by. Blank means the server's own zone, right for a
// box in the household's closet; a hosted household west of the server
// would be mailed at 2am unless it can say where it is. Each pick is its
// own save. ----
function TimeZoneCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  const household = me.data?.timezone_source === "household"
    ? (me.data.timezone ?? "") : "";
  const instanceZone = me.data?.instance_timezone ?? "";
  const effective = household || instanceZone;
  const device = deviceZone();
  const [zonesOpen, setZonesOpen] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const saveZone = useMutation({
    mutationFn: (z: string) => client!.settingsSaveTimezone(z),
    // the zone label reads ["me"]; patch it on the tap so the list closes
    // onto the chosen zone instead of the old one, and put the old value
    // back if the server refuses the name
    onMutate: async (z) => {
      setZonesOpen(false); setErr(null);
      await qc.cancelQueries({ queryKey: ["me"] });
      const prev = qc.getQueryData<Me>(["me"]);
      patchQuery<Me>(qc, ["me"], z
        ? { timezone: z, timezone_source: "household" }
        : { timezone: prev?.instance_timezone, timezone_source: "instance" });
      return { prev };
    },
    // re-assert the accepted zone on success: with two saves in flight,
    // the first one's rollback must not strand the label on the old zone
    onSuccess: (v, z) => {
      seedSettings(qc, v);
      patchQuery<Me>(qc, ["me"], z
        ? { timezone: z, timezone_source: "household" }
        : { timezone: qc.getQueryData<Me>(["me"])?.instance_timezone,
            timezone_source: "instance" });
      // which day "today" is, and where the calendar's days fall, moved
      qc.invalidateQueries({ queryKey: ["today"] });
      qc.invalidateQueries({ queryKey: ["calendar"] });
    },
    onError: (e, _z, ctx) => {
      setErr(explain(e));
      if (ctx?.prev) qc.setQueryData(["me"], ctx.prev);
      // …and if a later save did land, the refetch puts its zone back
      qc.invalidateQueries({ queryKey: ["me"] });
    },
  });
  return (
    <Card>
      <H>Household time zone</H>
      <Text style={{ color: C.text, fontSize: 14 }}>
        {zoneLine(household ? zoneLabel(household) : "",
                  instanceZone ? zoneLabel(instanceZone) : "")}
      </Text>
      <Text style={s.mut}>
        When a day starts and ends, and the hours household email goes
        out.
      </Text>
      <View style={{ flexDirection: "row", gap: 8, flexWrap: "wrap",
                     marginTop: 6 }}>
        {device && device !== effective && (
          <Pressable accessibilityRole="button" style={s.btn}
                     disabled={saveZone.isPending}
                     onPress={() => saveZone.mutate(device)}>
            <Text style={s.btnText}>
              Use this phone&apos;s ({zoneLabel(device)})</Text>
          </Pressable>
        )}
        <Pressable accessibilityRole="button"
                   style={s.btn} onPress={() => setZonesOpen((o) => !o)}>
          <Text style={s.btnText}>{zonesOpen ? "Close" : "Change…"}</Text>
        </Pressable>
        {household ? (
          <Pressable accessibilityRole="button" style={s.btn}
                     disabled={saveZone.isPending}
                     onPress={() => saveZone.mutate("")}>
            <Text style={s.btnText}>Use the default</Text>
          </Pressable>
        ) : null}
      </View>
      {zonesOpen && (
        <ScrollView style={{ maxHeight: 260, marginTop: 8 }}
                    nestedScrollEnabled>
          {knownZones([household, instanceZone, device]).map((z) => (
            <Pressable accessibilityRole="button" key={z}
                       onPress={() => saveZone.mutate(z)}
                       style={{ paddingVertical: 6 }}>
              <Text style={{ color: z === effective ? C.text : C.mut,
                             fontSize: 13,
                             fontWeight: z === effective ? "700" : "400" }}>
                {zoneLabel(z)}
              </Text>
            </Pressable>
          ))}
        </ScrollView>
      )}
      {err ? (
        <Note bad style={{ color: C.bad, fontSize: 12, marginTop: 4 }}
              onPress={() => setErr(null)}>{err}</Note>
      ) : null}
    </Card>
  );
}

// ---- the people who can sign in, and the invitations waiting ----
function FamilyCard({ owner }: { owner: boolean }) {
  const { client } = useSession();
  const qc = useQueryClient();
  const members = useQuery({ queryKey: ["members"],
    queryFn: () => client!.members(), enabled: !!client });
  const invites = useQuery({ queryKey: ["invites"],
    queryFn: () => client!.invites(), enabled: !!client && owner });
  // Hosted mints must NAME an address — the link is mailed there and
  // nowhere else. Say so on the field instead of letting the owner find
  // out by typing a first name and being refused.
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
                        enabled: !!client });
  const hosted = !!me.data?.hosted;
  const [label, setLabel] = useState("");
  // What the invite creates. View-only is the default: an owner who does
  // not read the choice hands out the smaller grant.
  const [invRole, setInvRole] = useState("viewer");
  const [minted, setMinted] = useState<InviteOutcome | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const stepFail = (e: unknown) => setMsg(explain(e));
  const mint = useMutation({
    mutationFn: () => client!.inviteCreate(label.trim(), invRole),
    onSuccess: (r) => {
      setMinted(inviteOutcome(r)); setLabel(""); setMsg(null);
      // the reply has no token_hash, so the new row can't be seeded —
      // but only the invite list changed
      qc.invalidateQueries({ queryKey: ["invites"] });
    },
    onError: stepFail,
  });
  const mintOnce = useSingleFlight(mint);
  const revoke = useMutation({
    mutationFn: (hash: string) => client!.inviteRevoke(hash),
    onSuccess: (_r, hash) => {
      removeFromList(qc, ["invites"], "invites",
                     (iv: { token_hash: string }) => iv.token_hash === hash);
      qc.invalidateQueries({ queryKey: ["invites"] });
    },
    onError: (e) => setMsg(explain(e)),
  });
  type MemberRow = { id: string; role: string };
  const roleChange = useMutation({
    mutationFn: (v: { id: string; role: string }) =>
      client!.memberSetRole(v.id, v.role),
    onSuccess: (r, v) => {
      patchList(qc, ["members"], "users",
                (u: MemberRow) => u.id === v.id, { role: r.role });
      qc.invalidateQueries({ queryKey: ["members"] });
    },
    onError: stepFail,
  });
  const memberDrop = useMutation({
    mutationFn: (id: string) => client!.memberRemove(id),
    onSuccess: (_r, id) => {
      removeFromList(qc, ["members"], "users",
                     (u: MemberRow) => u.id === id);
      qc.invalidateQueries({ queryKey: ["members"] });
      // the server also took them off the mail lists; a cached list
      // saved from Notifications would otherwise carry them back
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: stepFail,
  });
  // Changing what somebody may do asks for the same proof removing them
  // does — it is the same kind of durable grant, in the other direction.
  const setRole = (id: string, email: string, role: string) => {
    Alert.alert(
      role === "member" ? `Let ${email} make changes?`
                        : `Make ${email} view only?`,
      role === "member"
        ? "They can edit transactions, bills and budgets. Connections, "
          + "exports and the household stay yours."
        : "They keep seeing everything and stop being able to change it.",
      [{ text: role === "member" ? "Let them edit" : "Make view only",
         onPress: () => roleChange.mutate({ id, role }) },
       { text: "Cancel", style: "cancel" }]);
  };
  const removeMember = (id: string, email: string) => {
    Alert.alert(`Remove ${email}?`,
      "They lose access immediately.",
      [{ text: "Remove", style: "destructive",
         onPress: () => memberDrop.mutate(id) },
       { text: "Cancel", style: "cancel" }]);
  };
  return (
    <Card>
      <H>People who can sign in</H>
      <Text style={s.mut}>
        Everyone here sees everything; what differs is what they can
        change.
        {owner ? " “Can edit” changes the money — transactions, bills, "
          + "budgets, rules. Connections, exports, who is in the "
          + "household and deleting the account stay yours. Invitations "
          + "are one-time and expire in 7 days"
          + (hosted ? " — we email the link to the address you enter, "
                    + "and only that address can use it." : ".")
          : ""}
      </Text>
      {/* a failed roster is not "nobody": it says so where the list sits */}
      <StaleLine query={members} />
      {members.data === undefined && members.isError && (
        <FailedLine q={members} what="the household's people" />)}
      {(members.data?.users ?? []).map((u) => (<View key={u.id}>
        <View style={s.row}>
          <View style={{ flex: 1 }}>
            <Text style={{ color: C.text, fontSize: 13,
                           fontWeight: "600" }}>
              {u.email}
              {u.me ? <Text style={{ color: C.good }}>  you</Text> : null}
            </Text>
            <Text style={s.mut}>
              {ROLE_WORDS[u.role] ?? u.role} · joined{" "}
              {mmddyy(u.created_at)}
            </Text>
          </View>
          {owner && !u.me && (
            <Text style={[{ color: C.accent, fontSize: 12, padding: 4 },
                          roleChange.isPending && { opacity: 0.5 }]}
                  onPress={() => roleChange.isPending ? undefined
                    : setRole(u.id, u.email,
                      u.role === "member" ? "viewer" : "member")}>
              {roleChange.isPending && roleChange.variables?.id === u.id
                ? "saving…"
                : u.role === "member" ? "make view only" : "let them edit"}
            </Text>
          )}
          {owner && !u.me && (
            <Text style={[{ color: C.bad, fontSize: 12, padding: 4 },
                          memberDrop.isPending && { opacity: 0.5 }]}
                  onPress={() => memberDrop.isPending ? undefined
                    : removeMember(u.id, u.email)}>
              {memberDrop.isPending && memberDrop.variables === u.id
                ? "removing…" : "remove"}
            </Text>
          )}
        </View>
      </View>))}
      {owner && invites.data === undefined && invites.isError && (
        <FailedLine q={invites} what="the invitations" />)}
      {owner && (invites.data?.invites ?? []).map((iv) => (
        <View key={iv.token_hash} style={s.row}>
          <View style={{ flex: 1 }}>
            <Text style={{ color: C.text, fontSize: 13 }}>
              {iv.label || "pending invite"}
            </Text>
            <Text style={s.mut}>
              invited · {ROLE_WORDS[iv.role] ?? iv.role} · expires{" "}
              {mmddyy(iv.expires_at)}
            </Text>
          </View>
          <Text style={[{ color: C.mut, fontSize: 12, padding: 4 },
                        revoke.isPending && { opacity: 0.5 }]}
                onPress={() => revoke.isPending ? undefined
                  : confirmThen("revokeInvite", { name: iv.label || "" },
                      () => revoke.mutate(iv.token_hash))}>
            {revoke.isPending && revoke.variables === iv.token_hash
              ? "cancelling…" : "cancel invitation"}
          </Text>
        </View>
      ))}
      {minted && (
        <View style={{ backgroundColor: C.bg, borderColor: C.good,
                       borderWidth: 1, borderRadius: 8, padding: 10,
                       marginTop: 8, gap: 4 }}>
          {minted.kind === "link" ? (<>
            <Text style={s.mut}>
              Share this one-time link (shown once)
              {minted.emailed ? `. We also emailed it to ${minted.label}.`
                              : ":"}
            </Text>
            <Text style={{ color: C.text, fontSize: 12 }} selectable>
              {minted.url}
            </Text>
            <SecretCopyButtons text={minted.url} what="link"
                               onDone={() => setMinted(null)} />
          </>) : (<>
            <Text style={s.mut}>
              Invitation emailed to{" "}
              <Text style={{ color: C.text }}>{minted.label}</Text>. The
              link works once, expires in 7 days, and only that address
              can use it.
            </Text>
            <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start" }]}
                       onPress={() => setMinted(null)}>
              <Text style={s.btnText}>Done</Text>
            </Pressable>
          </>)}
        </View>
      )}
      {owner && (
        <>
          <TextInput {...fieldA11y("Their email address")} style={[s.input, { marginTop: 8 }]}
                     placeholder={hosted ? "their email address"
                                         : "who's it for? (name or email)"}
                     placeholderTextColor={C.mut}
                     autoCapitalize="none" autoCorrect={false}
                     keyboardType={hosted ? "email-address" : "default"}
                     value={label} onChangeText={setLabel} />
          {/* two words, one tap — a phone has no select, and the choice
              is binary */}
          <View style={{ flexDirection: "row", gap: 8, marginTop: 4 }}>
            {["viewer", "member"].map((r) => (
              <Pressable accessibilityRole="button" key={r}
                         style={[s.btn, invRole === r
                           ? { borderColor: C.good } : { opacity: 0.6 }]}
                         onPress={() => setInvRole(r)}>
                <Text style={s.btnText}>{ROLE_WORDS[r]}</Text>
              </Pressable>
            ))}
          </View>
          {msg && (
            <Note bad style={{ color: C.bad, fontSize: 12 }}
                  onPress={() => setMsg(null)}>{msg}</Note>
          )}
          <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start",
                       marginTop: 6 },
                       mint.isPending && { opacity: 0.5 }]}
                     disabled={mint.isPending}
                     onPress={() => mintOnce()}>
            <Text style={s.btnText}>
              {mint.isPending ? (hosted ? "sending…" : "creating…")
                : hosted ? "Invite someone" : "Create invite link"}
            </Text>
          </Pressable>
        </>
      )}
    </Card>
  );
}


const s = StyleSheet.create({
  mut: { color: C.mut, fontSize: 12, lineHeight: 17 },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14,
           paddingHorizontal: 10, paddingVertical: 8, marginTop: 6 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 16, paddingVertical: 8 },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
  row: { flexDirection: "row", alignItems: "center", gap: 8,
         borderTopColor: C.border,
         borderTopWidth: StyleSheet.hairlineWidth,
         paddingVertical: 7 },
});
