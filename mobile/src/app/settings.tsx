// Settings — who you are, this device, the add-on's account section,
// support access, script tokens (self-host), sign out.
// Deeper posture changes live on the Security & household screen.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Constants from "expo-constants";
import { useEffect, useRef, useState } from "react";
import { Alert, Pressable, ScrollView, StyleSheet, Switch, Text, TextInput,
         View } from "react-native";
import PullRefresh from "../components/pull-refresh";
import { SecretCopyButtons } from "../components/secret-copy";

import { FailedLine, StaleLine } from "../components/loaded";
import { OfflineNote, offlineGrey, useOffline } from "../components/offline";
import { Card, H, HelpLink, KV, SharedLock, Note } from "../components/ui";
import { ext } from "../ext";

// the add-on's account card, fixed for the life of the bundle
const AccountCard = ext.account?.Card;
import * as DocumentPicker from "expo-document-picker";
import { router, useLocalSearchParams, useRouter } from "expo-router";

import { ApiError, Continuity, errText, Me, People, PeopleAccount, PeopleAmazonAccount, PeopleCardUser, Person, PickedFile, RoleChange, RolePeriod, SettingsView, TokenScope, Webhook,
         WebhookEvent } from "../lib/api";
import { invalidateAiRoute, patchQuery, removeFromList, saveSettings,
         SETTINGS_SAVES, useQueuedSettingsSave } from "../lib/cache";
import { amazonOpenLine, amazonStartWords, amazonWords, cardUserWords, droppedCredentialsNote, EMAIL_KIND_LABEL, EMAIL_KINDS, kindOffNote,
         localDayOf, myDailyLine,
         peopleOpenLine, prefOn, saveWaits, SettingsMovedError, signOutAction,
         themeFollowsHousehold }
  from "../lib/pure";
import { useSingleFlight } from "../lib/single-flight";
import { INVEST_STALE_STATUS, investChanges, investFormOf, investSeenOf,
         llmBackendsSeed, storedEnrichCap,
         type BasisRow, type FeeRow, type InvestForm, type InvestSeen }
  from "../lib/settings-pure";
import { wizardRestartMarks } from "../components/wizard-logic";
import { registerNativePush } from "../lib/push";
import { useSession } from "../lib/session";
import { useOwner, useSharedLock, useViewer } from "../lib/viewer";
import { C, ThemeMode, getThemeMode, mmddyy, setThemeMode,
         themeRestartPending } from "../lib/theme";
import { fieldA11y } from "../components/field";
import { byPersonChanged } from "../lib/people";
import { HouseholdRules } from "../components/person-rules";
import DatePicker, { DateField } from "../components/date-picker";

// the web Settings' section headers — same names, same order
function SectionHead({ children }: { children: React.ReactNode }) {
  return (
    <Text style={{ color: C.mut, fontSize: 11,
                   textTransform: "uppercase", letterSpacing: 1,
                   marginHorizontal: 12, marginTop: 16 }}>
      {children}
    </Text>
  );
}
function NavRow({ label, sub, href, warn }: {
  label: string; sub: string; href: string; warn?: boolean;
}) {
  const router = useRouter();
  return (
    <Pressable accessibilityRole="button" onPress={() => router.push(href as never)}
               style={({ pressed }) => [{
                 backgroundColor: pressed ? C.hover : C.card,
                 borderColor: C.border, borderWidth: 1,
                 borderRadius: C.r, marginHorizontal: 12, marginTop: 8,
                 paddingHorizontal: 14, paddingVertical: 11,
                 flexDirection: "row", alignItems: "center", gap: 8 }]}>
      <View style={{ flex: 1 }}>
        <Text style={{ color: C.text, fontSize: 14,
                       fontWeight: "600" }}>{label}</Text>
        <Text style={{ color: warn ? C.warn : C.mut, fontSize: 12 }}>
          {sub}
        </Text>
      </View>
      <Text style={{ color: C.mut, fontSize: 18 }}>›</Text>
    </Pressable>
  );
}

const cents = (c?: number) =>
  c == null ? "—" : `$${(c / 100).toFixed(c % 100 === 0 ? 0 : 2)}`;

// the guarded cards share one error shape: translate the raw error into
// the card's own message (first matching phrase wins). Identity itself is
// no longer this screen's job — a refused call raises the app-wide
// "confirm it's you" sheet and retries (lib/api.ts, session elevation).
function stepUpMsg(e: unknown, phrases: [string, string][] = []): string {
  // errText strips the "Error: NNN:" wrapper, so the phrase match and the
  // fallback message both read the server's own words
  const t = errText(e);
  for (const [needle, friendly] of phrases)
    if (t.includes(needle)) return friendly;
  return t;
}

// The export is the household's whole ledger, so the ticket door wants
// FRESH elevation (the sheet shows even inside a live window) behind a
// native confirm; a session alone can never fetch it.
function ExportDownloads({ dump }: { dump: boolean }) {
  const { client } = useSession();
  const [busy, setBusy] = useState<"zip" | "dump" | null>(null);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(
    null);
  const go = async (kind: "zip" | "dump") => {
    setBusy(kind); setMsg(null);
    try {
      const t = await client!.exportTicket(kind);
      const { warnings } = await client!.download(t.url, kind === "zip"
        ? "oikonome-export.zip" : "oikonome-dump.sql.gz");
      setMsg(warnings.length
        ? { text: "Downloaded, but a restore would refuse this file: "
                  + warnings.join(" "), bad: true }
        : { text: "Downloaded." });
    } catch (e) {
      setMsg({ text: stepUpMsg(e), bad: true });
    }
    setBusy(null);
  };
  const ask = (kind: "zip" | "dump") => Alert.alert(
    kind === "zip" ? "Download the full export?"
                   : "Download the database dump?",
    "This is everything in the household, in one file. You'll confirm "
    + "it's you first, and the file goes to the share sheet.",
    [{ text: "Download", onPress: () => go(kind) },
     { text: "Cancel", style: "cancel" }]);
  return (
    <View>
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                         !!busy && { opacity: 0.5 }]}
                 disabled={!!busy} onPress={() => ask("zip")}>
        <Text style={s.btnText}>
          {busy === "zip" ? "downloading…" : "Download export ZIP"}</Text>
      </Pressable>
      {dump && (
        <Pressable accessibilityRole="button"
                   style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                           !!busy && { opacity: 0.5 }]}
                   disabled={!!busy} onPress={() => ask("dump")}>
          <Text style={s.btnText}>
            {busy === "dump" ? "downloading…"
              : "Download database dump (.sql.gz)"}</Text>
        </Pressable>
      )}
      {msg && <Note bad={!!msg.bad} style={[s.hint, msg.bad && { color: C.warn }]}>
        {msg.text}</Note>}
    </View>
  );
}

// The continuity packet (web: Settings.tsx ContinuityCard): the
// household's money on paper for whoever is left to run it. Two fields
// the owner writes, the PDF through the export ticket + share sheet, and
// an emailed copy that steps up like the download.
// The household's two tax roles as dated timelines (web: components/RoleRows.tsx,
// specs/person-attribution.md "The two tax roles"): one row per role, a line
// per period, the same words as the web. Each change is checked first (a
// dry run), then saved with the same version. Every value posted is copied
// from the role_timeline lines shown or picked as a date. The person
// picker is chips, never Alert: no one + two people + Cancel is four
// buttons and Android's Alert keeps three.
type RoleKey = "primary" | "spouse";
const ROLE_KEYS: RoleKey[] = ["primary", "spouse"];
const ROLE_LABEL: Record<RoleKey, string> = { primary: "Primary earner", spouse: "Spouse" };

/** An ISO day as the role lines print it: MM/DD/YYYY. */
function roleDay(iso: string): string {
  const [y, m, d] = iso.split("-");
  return `${m}/${d}/${y}`;
}

type RoleOpen =
  | { kind: "pick"; role: RoleKey; from: string | null }
  | { kind: "move"; role: RoleKey }
  | { kind: "date"; role: RoleKey; from: string }
  | { kind: "swap" };

function RoleRows({ data, edit, offline, onSaved }: {
  data: People; edit: boolean; offline: boolean; onSaved: (r: People) => void }) {
  const { client } = useSession();
  const [open, setOpen] = useState<RoleOpen | null>(null);
  const [member, setMember] = useState("");
  const [date, setDate] = useState("");
  const [picking, setPicking] = useState(false);
  const [swapFrom, setSwapFrom] = useState<"start" | "date">("start");
  // the change being confirmed, with the dry run's words for the pay it
  // would move (an older server sends none)
  const [pending, setPending] = useState<{ body: RoleChange; what: string;
                                           moves?: string | null } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const names = new Map(data.people.map((p) => [p.id, p.name]));
  const live = data.people.filter((p) => !p.archived);
  const archivedIds = new Set(data.people.filter((p) => p.archived).map((p) => p.id));
  const seen = (role: RoleKey) => data.role_version?.[role] ?? "none";
  const linesOf = (role: RoleKey): RolePeriod[] => {
    const got = data.role_timeline?.[role];
    if (got) return got;
    const m = data.roles[role] ?? null;
    return m ? [{ from: "start", member: m, archived: false }] : [];
  };
  const who = (ln: RolePeriod, first: boolean) =>
    ln.member === null ? (first && ln.from === "start" ? "Not set" : "No one")
      : `${names.get(ln.member) ?? "Someone"}${ln.archived ? " (archived)" : ""}`;
  const since = (from: string) =>
    from === "start" ? "from the start" : `from ${roleDay(from)}`;
  const memberName = (id: string) => (id ? names.get(id) ?? "someone" : "no one");

  const check = useMutation({
    mutationFn: (v: { body: RoleChange; what: string }) =>
      client!.peopleRoleChange({ ...v.body, dry_run: true })
        .then((r) => ({ ...v, moves: r.would_move_text })),
    onSuccess: (v) => { setErr(null); setPending(v); },
    onError: (e) => { setPending(null); setErr(errText(e)); } });
  const save = useMutation({
    mutationFn: (body: RoleChange) => client!.peopleRoleChange(body),
    onSuccess: (r) => { setErr(null); setPending(null); setOpen(null); onSaved(r); },
    onError: (e) => { setPending(null); setErr(errText(e)); } });
  const busy = check.isPending || save.isPending || offline;
  const ask = (body: RoleChange, what: string) => check.mutate({ body, what });
  const close = () => { setOpen(null); setPending(null); };
  const begin = (o: RoleOpen, m = "") => {
    setOpen(o); setMember(m); setDate(""); setPending(null); setErr(null);
  };
  const link = (label: string, onPress: () => void, off = false) => (
    <Pressable accessibilityRole="button" accessibilityLabel={label}
               disabled={busy || off} onPress={onPress}
               style={(busy || off) && { opacity: 0.4 }}>
      <Text style={{ color: C.accent, fontSize: 13 }}>{label}</Text>
    </Pressable>);
  const chips = (label: string) => (
    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
      {[{ id: "", name: "— no one —" }, ...live].map((p) => {
        const on = member === p.id;
        return (
          <Pressable accessibilityRole="button" key={p.id || "none"}
                     accessibilityLabel={`${label}: ${p.name}`}
                     accessibilityState={{ selected: on }} disabled={busy}
                     style={[s.chip, on && s.chipOn]} onPress={() => setMember(p.id)}>
            <Text style={{ color: C.text, fontSize: 12 }}>{p.name}</Text>
          </Pressable>);
      })}
    </View>);
  const dateField = (label: string) => (
    <View style={{ marginTop: 6 }}>
      <DateField value={date} placeholder={label}
                 onPress={() => setPicking(true)} onClear={() => setDate("")} />
    </View>);
  const actions = (onCheck: () => void, ready = true) => (
    <View style={{ flexDirection: "row", gap: 12, marginTop: 6 }}>
      {link("Check", onCheck, !ready)}
      {link("Cancel", close)}
    </View>);
  const canSwap = ROLE_KEYS.every((r) => {
    const t = data.roles[r] ?? null;
    return t !== null && !archivedIds.has(t);
  });

  return (
    <View style={{ marginTop: 12 }}>
      {ROLE_KEYS.map((role) => {
        const lines = linesOf(role);
        return (
          <View key={role} style={{ marginTop: 10 }}>
            <Text style={s.hintL2}>{ROLE_LABEL[role]}</Text>
            {lines.length === 0 && (
              <View style={{ flexDirection: "row", gap: 12, marginTop: 4 }}>
                <Text style={{ color: C.text, fontSize: 13 }}>— no one —</Text>
                {edit && link(`Set the ${ROLE_LABEL[role].toLowerCase()}…`,
                              () => begin({ kind: "pick", role, from: null }))}
              </View>)}
            {lines.map((ln, i) => {
              const first = i === 0;
              const next = lines[i + 1];
              const giveBack = first && ln.from === "start" && ln.member === null
                && !!next?.member && next.archived;
              return (
                <View key={ln.from} style={{ marginTop: 4 }}>
                  <Text style={{ color: C.text, fontSize: 13 }}>
                    {who(ln, first)} — {since(ln.from)}</Text>
                  {edit && (
                    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 12,
                                   marginTop: 2 }}>
                      {giveBack
                        ? link(`Give ${names.get(next!.member!) ?? "them"} every day from the start`,
                               () => ask({ role, from: "start", member: next!.member,
                                           seen: seen(role) },
                                         `${ROLE_LABEL[role]}: ${memberName(next!.member!)} from the start`))
                        : link("Change…", () => begin({ kind: "pick", role, from: ln.from },
                                                      ln.member && !ln.archived ? ln.member : ""))}
                      {ln.from !== "start" && link("Remove this move", () => ask(
                        { role, from: ln.from, member: lines[i - 1]?.member ?? null,
                          seen: seen(role) },
                        `${ROLE_LABEL[role]}: the move on ${roleDay(ln.from)} removed`))}
                      {ln.from !== "start" && link("Change date…",
                        () => begin({ kind: "date", role, from: ln.from }))}
                    </View>)}
                  {open?.kind === "pick" && open.role === role && open.from === ln.from && (<>
                    {chips(`${ROLE_LABEL[role]} ${since(ln.from)}`)}
                    {actions(() => ask(
                      { role, from: ln.from, member: member || null, seen: seen(role) },
                      `${ROLE_LABEL[role]}: ${memberName(member)} ${since(ln.from)}`))}
                  </>)}
                  {open?.kind === "date" && open.role === role && open.from === ln.from && (<>
                    {dateField("new date")}
                    {actions(() => ask(
                      { role, from: ln.from, to: date, seen: seen(role) },
                      `${ROLE_LABEL[role]}: the move on ${roleDay(ln.from)} starts on ${date ? roleDay(date) : ""}`),
                      !!date)}
                  </>)}
                </View>);
            })}
            {open?.kind === "pick" && open.role === role && open.from === null && (<>
              {chips(ROLE_LABEL[role])}
              {actions(() => ask({ role, member: member || null, seen: seen(role) },
                                 `${ROLE_LABEL[role]}: ${memberName(member)}`))}
            </>)}
            {edit && (open?.kind === "move" && open.role === role ? (<>
              {dateField("from")}
              {chips(`${ROLE_LABEL[role]} from that date`)}
              {actions(() => ask(
                { role, from: date, member: member || null, seen: seen(role) },
                `${ROLE_LABEL[role]}: ${memberName(member)} from ${date ? roleDay(date) : ""}`),
                !!date)}
            </>) : (
              <View style={{ marginTop: 4 }}>
                {link("Move from a date…", () => begin({ kind: "move", role }))}
              </View>))}
          </View>);
      })}
      {edit && canSwap && (open?.kind === "swap" ? (
        <View style={{ marginTop: 10 }}>
          <View style={{ flexDirection: "row", gap: 6 }}>
            {(["start", "date"] as const).map((v) => (
              <Pressable accessibilityRole="button" key={v}
                         accessibilityState={{ selected: swapFrom === v }}
                         style={[s.chip, swapFrom === v && s.chipOn]}
                         onPress={() => setSwapFrom(v)}>
                <Text style={{ color: C.text, fontSize: 12 }}>
                  {v === "start" ? "From the start" : "From a date"}</Text>
              </Pressable>))}
          </View>
          {swapFrom === "date" && dateField("swap from")}
          {actions(() => ask(
            { swap_from: swapFrom === "start" ? "start" : date,
              seen_primary: seen("primary"), seen_spouse: seen("spouse") },
            swapFrom === "start" ? "Primary and spouse swapped from the start"
              : `Primary and spouse swapped from ${date ? roleDay(date) : ""}`),
            swapFrom === "start" || !!date)}
        </View>
      ) : (
        <View style={{ marginTop: 10 }}>
          {link("Swap primary and spouse…", () => begin({ kind: "swap" }))}
        </View>))}
      {pending && (
        <View style={{ marginTop: 8 }}>
          <Note style={{ color: C.text, fontSize: 13 }}>
            {pending.what}.{pending.moves ? ` ${pending.moves}` : ""}</Note>
          <View style={{ flexDirection: "row", gap: 12, marginTop: 4 }}>
            {link("Save", () => save.mutate(pending.body))}
            {link("Cancel", () => setPending(null))}
          </View>
        </View>)}
      {err && <Note bad style={{ color: C.bad, fontSize: 12, marginTop: 6 }}>{err}</Note>}
      <DatePicker visible={picking} title="Pick a date" value={date}
                  onPick={(v) => { setDate(v); setPicking(false); }}
                  onClose={() => setPicking(false)} />
    </View>);
}

// The people the household's money is for (web: Settings → Household →
// People). Not the roster: a login is who may sign in, a person is whom a
// charge belongs to. Every rule is the server's; the card shows its words.
// The palette's colours as a person hears them: a screen reader reads a
// name, never a hex value. A colour the server adds later reads by its
// place in the palette.
const COLOUR_NAMES: Record<string, string> = {
  "#5b8def": "Blue", "#e0794a": "Orange", "#4caf7d": "Green",
  "#b36bd6": "Purple", "#d6a93a": "Gold", "#3fb6c4": "Teal",
  "#d65b7a": "Pink", "#7a8a99": "Grey" };
const colourName = (c: string, n: number) =>
  COLOUR_NAMES[c.toLowerCase()] ?? `Colour ${n + 1}`;

function PeopleCard() {
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  const viewer = useViewer();
  const key = ["people"];
  const q = useQuery({
    queryKey: key, enabled: !!client,
    queryFn: async (): Promise<People | null> => {
      try { return await client!.people(); } catch (e) {
        // older-server path: stands in for GET /api/people — a server
        // without the people list answers 404, and the card is hidden
        if (e instanceof ApiError && e.status === 404) return null;
        throw e;
      }
    } });
  const [err, setErr] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const [showArchived, setShowArchived] = useState(false);
  // whose palette is open: a tap on a person's colour opens it under them
  const [palette, setPalette] = useState<string | null>(null);
  // the short setup, opened by the add that made the second person (the
  // server says so) or by the "no person yet" line
  const [setup, setSetup] = useState(false);
  // the setup ends when by person stops being shown (archived down to one)
  useEffect(() => {
    if (q.data && !q.data.shown) setSetup(false);
  }, [q.data]);
  // a reply carrying one person patches that row, one carrying the list
  // replaces it; the refetch confirms either
  const patchOne = (p: Person) => {
    qc.setQueryData<People | null>(key, (o) => o && {
      ...o, people: o.people.some((x) => x.id === p.id)
        ? o.people.map((x) => (x.id === p.id ? p : x)) : [...o.people, p] });
    // whether by person is shown, and who is listed, can move with it:
    // the live day is read again once the list says which
    void qc.invalidateQueries({ queryKey: key }).then(() => byPersonChanged(qc));
  };
  const patchAll = (r: People) => {
    qc.setQueryData<People | null>(key, (o) => o && {
      ...o, people: r.people, roles: r.roles, shown: r.shown,
      // a second role change before the refetch lands sends this version
      role_timeline: r.role_timeline, role_version: r.role_version,
      roles_set: r.roles_set });
    // whether by person is shown, and who is listed, can move with it:
    // the live day is read again once the list says which
    void qc.invalidateQueries({ queryKey: key }).then(() => byPersonChanged(qc));
  };
  const onError = (e: unknown) => setErr(errText(e));
  const add = useMutation({
    mutationFn: () => client!.personAdd(newName),
    onSuccess: (r) => {
      setErr(null); setNewName(""); patchOne(r.person);
      if (r.setup) setSetup(true);
    },
    onError });
  const save = useMutation({
    mutationFn: (v: { id: string; name?: string; colour?: string }) =>
      client!.personEdit(v.id, { name: v.name, colour: v.colour }),
    onSuccess: (r) => { setErr(null); setRenaming(null); patchOne(r.person); },
    onError });
  const order = useMutation({
    mutationFn: (ids: string[]) => client!.peopleOrder(ids),
    onSuccess: (r) => { setErr(null); patchAll(r); }, onError });
  const archive = useMutation({
    mutationFn: (v: { id: string; archived: boolean }) =>
      client!.personArchive(v.id, v.archived),
    // bringing back the second active person opens the setup, as an add
    onSuccess: (r) => {
      setErr(null); patchOne(r.person); if (r.setup) setSetup(true);
    }, onError });
  const remove = useMutation({
    mutationFn: (id: string) => client!.personRemove(id),
    onSuccess: (_r, id) => {
      setErr(null);
      qc.setQueryData<People | null>(key, (o) => o && {
        ...o, people: o.people.filter((p) => p.id !== id) });
      void qc.invalidateQueries({ queryKey: key })
        .then(() => byPersonChanged(qc));
    }, onError });
  if (q.isPending || q.data === null) return null;
  if (q.data === undefined)
    return <Card><FailedLine q={q} what="the household's people" /></Card>;
  const d = q.data;
  const edit = !viewer;
  const live = d.people.filter((p) => !p.archived);
  const archived = d.people.filter((p) => p.archived);
  const busy = add.isPending || save.isPending || order.isPending
    || archive.isPending || remove.isPending || offline;
  const move = (i: number, by: number) => {
    const ids = live.map((p) => p.id);
    const j = i + by;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    order.mutate(ids);
  };
  // `shown` is the text when it is shorter than what a screen reader says
  const link = (label: string, onPress: () => void, off = false,
                shown?: string) => (
    <Pressable accessibilityRole="button" accessibilityLabel={label}
               disabled={busy || off} onPress={onPress}
               style={(busy || off) && { opacity: 0.4 }}>
      <Text style={{ color: C.accent, fontSize: 13 }}>{shown ?? label}</Text>
    </Pressable>);
  return (
    <Card>
      <H>People</H>
      <Text style={s.hintL}>Who the household's money is for. Anything not
        given to a person is Shared.</Text>
      {live.length === 0 && (
        <Text style={[s.hintL2, { marginTop: 8 }]}>
          No one yet — everything is Shared.</Text>)}
      {live.map((p, i) => (
        <View key={p.id} style={{ marginTop: 10 }}>
          <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
            {/* the person's colour: a tap opens the palette under them
                (the web card's colour input carries the same words) */}
            <Pressable accessibilityRole="button"
                       accessibilityLabel={`Colour for ${p.name}`}
                       accessibilityState={{ expanded: palette === p.id }}
                       disabled={!edit || busy}
                       hitSlop={12}
                       onPress={() => setPalette(palette === p.id ? null : p.id)}
                       style={{ width: 18, height: 18, borderRadius: 9,
                                backgroundColor: p.colour,
                                borderWidth: palette === p.id ? 2 : 0,
                                borderColor: C.text }} />
            {renaming?.id === p.id ? (
              <TextInput {...fieldA11y(`New name for ${p.name}`)} autoFocus
                         style={[s.input, { flex: 1, marginTop: 0 }]}
                         maxLength={d.bounds.name_max} value={renaming.name}
                         onChangeText={(t) => setRenaming({ id: p.id, name: t })}
                         onSubmitEditing={() => save.mutate(
                           { id: p.id, name: renaming.name })} />
            ) : (
              <Text style={{ color: C.text, flex: 1 }}>{p.name}
                {d.roles.primary === p.id ? "  · primary earner" : ""}
                {d.roles.spouse === p.id ? "  · spouse" : ""}</Text>)}
            {edit && renaming?.id !== p.id && (<>
              {link(`Move ${p.name} up`, () => move(i, -1), i === 0, "▲")}
              {link(`Move ${p.name} down`, () => move(i, 1),
                    i === live.length - 1, "▼")}
            </>)}
          </View>
          {edit && (
            <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 12,
                           marginTop: 6, marginLeft: 20 }}>
              {renaming?.id === p.id ? (<>
                {link("Save", () => save.mutate({ id: p.id, name: renaming.name }))}
                {link("Cancel", () => setRenaming(null))}
              </>) : (<>
                {link("Rename", () => setRenaming({ id: p.id, name: p.name }))}
                {link("Archive", () => archive.mutate({ id: p.id, archived: true }))}
              </>)}
            </View>)}
          {/* the palette the server gives new people, opened from the
              person's colour: a tap recolours and closes it */}
          {edit && palette === p.id && renaming?.id !== p.id && (
            <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 12,
                           marginTop: 8, marginLeft: 20 }}>
              {d.palette.map((c, n) => (
                <Pressable accessibilityRole="button" key={c}
                           accessibilityLabel={`${colourName(c, n)} for ${p.name}`}
                           accessibilityState={{ selected: c === p.colour }}
                           disabled={busy}
                           onPress={() => {
                             setPalette(null);
                             save.mutate({ id: p.id, colour: c });
                           }}
                           style={{ width: 24, height: 24, borderRadius: 12,
                                    backgroundColor: c,
                                    borderWidth: c === p.colour ? 2 : 0,
                                    borderColor: C.text }} />))}
            </View>)}
        </View>))}
      {/* one person shows nothing by person yet; say what turns it on
          (the same words as the web card) */}
      {live.length === 1 && !d.shown && (
        <Text style={[s.hintL2, { marginTop: 8 }]}>Add a second person to see spending, budgets and bills by person.</Text>)}
      {edit && (
        <View style={{ flexDirection: "row", gap: 8, marginTop: 12 }}>
          <TextInput {...fieldA11y("Add a person")} placeholder="Name"
                     placeholderTextColor={C.mut}
                     style={[s.input, { flex: 1, marginTop: 0 }]}
                     maxLength={d.bounds.name_max} value={newName}
                     onChangeText={setNewName} />
          <Pressable accessibilityRole="button"
                     style={[s.btn, (busy || !newName.trim()) && { opacity: 0.5 },
                             offlineGrey(offline)]}
                     disabled={busy || !newName.trim()} onPress={() => add.mutate()}>
            <Text style={s.btnText}>Add a person</Text>
          </Pressable>
        </View>)}
      <RoleRows data={d} edit={edit} offline={offline} onSaved={patchAll} />
      {d.shown && (
        <HouseholdAccounts people={d.people} open={d.open?.accounts ?? 0}
          openCards={d.open?.card_users ?? 0}
          edit={edit} setup={setup} onSetup={setSetup} />)}
      {d.shown && <HouseholdAmazon people={d.people} edit={edit} />}
      {d.shown && <HouseholdRules people={d.people} edit={edit} />}
      {archived.length > 0 && (
        <View style={{ marginTop: 12 }}>
          {link(showArchived ? "Hide archived" : `Archived (${archived.length})`,
                () => setShowArchived(!showArchived))}
          {showArchived && archived.map((p) => (
            <View key={p.id} style={{ flexDirection: "row", alignItems: "center",
                                      gap: 12, marginTop: 8 }}>
              <View style={{ width: 12, height: 12, borderRadius: 6,
                             backgroundColor: p.colour }} />
              <Text style={{ color: C.mut, flex: 1 }}>{p.name}</Text>
              {edit && link("Unarchive", () =>
                archive.mutate({ id: p.id, archived: false }))}
              {edit && link("Remove", () => Alert.alert(
                "Remove this person for good?", undefined,
                [{ text: "Remove", style: "destructive",
                   onPress: () => remove.mutate(p.id) },
                 { text: "Cancel", style: "cancel" }]))}
            </View>))}
        </View>)}
      <OfflineNote />
      {err && <Note bad style={[s.hintL, { marginTop: 8, color: C.warn }]}>{err}</Note>}
    </Card>);
}

// The setup's steps, in order; each is a filtered view of a list the
// Household card always shows, and writes through that list's own door.
// Same words as the web card.
const PEOPLE_SETUP_STEPS = [
  { key: "accounts", title: "Whose is each account?",
    done: "Every account has its person." },
  { key: "cards", title: "Who uses each card?",
    done: "Every card user has its person." },
] as const;

const cardKey = (u: PeopleCardUser) => `${u.account_id}|${u.token}`;

// Whose each account's charges are: one list of every account the
// household counts, each in one state (a person, Shared on purpose, or not
// answered yet), changed through one door at any time. The setup's first
// step is this list's unanswered rows as they were when it opened: a row
// answered there stays with its new state, so a wrong pick is picked
// again at once.
function HouseholdAccounts({ people, open, openCards, edit, setup, onSetup }: {
  people: Person[]; open: number; openCards: number; edit: boolean;
  setup: boolean; onSetup: (on: boolean) => void }) {
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  // under ["accounts"]: a hide, an exclusion, a link or a relink that
  // invalidates the account lists refreshes this one too
  const key = ["accounts", "people"];
  const q = useQuery({ queryKey: key, enabled: !!client,
                       queryFn: () => client!.peopleAccounts() });
  const [err, setErr] = useState<string | null>(null);
  const [moved, setMoved] = useState<string | null>(null);
  const [showList, setShowList] = useState(false);
  const [rows, setRows] = useState<string[] | null>(null);
  const [step, setStep] = useState(0);
  const accounts = q.data?.accounts ?? [];
  // who uses each card: one list of every card user the bank named, named
  // or not; the setup's second step is its unnamed rows as they were when
  // the setup opened, kept on screen as they are answered
  const ckey = ["accounts", "people", "card-users"];
  const cq = useQuery({ queryKey: ckey, enabled: !!client,
                        queryFn: () => client!.peopleCardUsers() });
  const cards = cq.data?.card_users ?? [];
  const [cardRows, setCardRows] = useState<string[] | null>(null);
  const [showCards, setShowCards] = useState(false);
  const cardOpening = useRef(false);
  const cardRefetch = cq.refetch;
  useEffect(() => {
    if (setup && cardRows === null && !cardOpening.current) {
      cardOpening.current = true;
      void cardRefetch().then((res) => {
        cardOpening.current = false;
        setCardRows((res.data?.card_users ?? [])
          .filter((u) => u.state === "unnamed").map(cardKey));
      });
    }
    if (!setup && cardRows !== null) setCardRows(null);
  }, [setup, cardRows, cardRefetch]);
  // the rows the step keeps while it is open: those unanswered when it
  // opened (read once the list is here)
  // opened from a fresh read, never a cached one; once per opening
  const opening = useRef(false);
  const { refetch } = q;
  useEffect(() => {
    if (setup && rows === null && !opening.current) {
      opening.current = true;
      void refetch().then((res) => {
        opening.current = false;
        setRows((res.data?.accounts ?? [])
          .filter((a) => a.state === "unanswered").map((a) => a.id));
      });
    }
    if (!setup && rows !== null) { setRows(null); setStep(0); }
  }, [setup, rows, refetch]);
  const live = people.filter((p) => !p.archived);
  const nameOf = (id: string | null | undefined) =>
    people.find((p) => p.id === id)?.name ?? "someone";
  const pick = useMutation({
    mutationFn: (v: { id: string; member: string | null; count: boolean }) =>
      client!.accountPersonSet(v.id, v.member, v.count),
    onSuccess: (r, v) => {
      setErr(null);
      setMoved(v.count && r.would_move
        ? `${r.would_move} charge${r.would_move === 1 ? "" : "s"} changed person.`
        : null);
      qc.setQueryData<typeof q.data>(key, (o) => o && {
        ...o, accounts: (o.accounts ?? []).map((a) => a.id === v.id
          ? { ...a, member: r.member ?? null,
              state: r.member ? "person" : "shared" } : a) });
      qc.invalidateQueries({ queryKey: key });
      qc.invalidateQueries({ queryKey: ["people"] });
      byPersonChanged(qc);
    },
    onError: (e) => setErr(errText(e)) });
  const pickCard = useMutation({
    mutationFn: (v: { u: PeopleCardUser; member: string | null }) =>
      client!.cardUserSet(v.u.account_id, v.u.token, v.member),
    onSuccess: (r, v) => {
      setErr(null);
      qc.setQueryData<typeof cq.data>(ckey, (o) => o && {
        ...o, card_users: (o.card_users ?? []).map((u) =>
          cardKey(u) === cardKey(v.u)
            ? { ...u, member: r.member ?? null,
                state: r.member ? "person" : "shared" } : u) });
      qc.invalidateQueries({ queryKey: ckey });
      qc.invalidateQueries({ queryKey: ["people"] });
      byPersonChanged(qc);
    },
    onError: (e) => setErr(errText(e)) });
  if (q.isPending) return null;
  if (q.data === undefined)
    return <FailedLine q={q} what="the household's accounts" />;
  const busy = pick.isPending || pickCard.isPending || offline;
  const cardAnswer = (u: PeopleCardUser) =>
    u.state === "person"
      ? `${nameOf(u.member)}${people.find((p) => p.id === u.member)?.archived
          ? " (archived)" : ""}`
      : u.state === "shared" ? "Shared" : "not named yet";
  // the charge editor's chips: Shared first, then each live person
  const cardChips = (u: PeopleCardUser) => (
    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
      {[{ id: "shared", name: "Shared" }, ...live].map((p) => {
        const on = p.id === "shared" ? u.state === "shared"
          : u.state === "person" && u.member === p.id;
        return (
          <Pressable accessibilityRole="button" key={p.id}
                     accessibilityLabel={`${u.label}: ${p.name}`}
                     accessibilityState={{ selected: on }}
                     disabled={!edit || busy}
                     style={[s.chip, on && s.chipOn, offlineGrey(offline)]}
                     onPress={() => pickCard.mutate({ u,
                       member: p.id === "shared" ? null : p.id })}>
            <Text style={{ color: C.text, fontSize: 12 }}>{p.name}</Text>
          </Pressable>);
      })}
    </View>);
  const keptCards = (cardRows ?? []).map((k) => cards.find((u) => cardKey(u) === k))
    .filter((u): u is PeopleCardUser => !!u);
  const knownFrom = cq.data?.known_from;
  const noCards = "None of your cards has said who used it yet"
    + (knownFrom ? ` — card users are known from ${mmddyy(knownFrom)}.` : ".");
  const openLine = peopleOpenLine(open, openCards);
  const answer = (a: PeopleAccount) =>
    a.state === "person"
      ? `${nameOf(a.member)}${people.find((p) => p.id === a.member)?.archived
          ? " (archived)" : ""}'s`
      : a.state === "shared" ? "Shared" : "not answered yet";
  // the charge editor's chips: Shared first, then each live person
  const chips = (a: PeopleAccount, count: boolean) => (
    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
      {[{ id: "shared", name: "Shared" }, ...live].map((p) => {
        const on = p.id === "shared" ? a.state === "shared"
          : a.state === "person" && a.member === p.id;
        return (
          <Pressable accessibilityRole="button" key={p.id}
                     accessibilityLabel={`${a.name}: ${p.name}`}
                     accessibilityState={{ selected: on }}
                     disabled={!edit || busy}
                     style={[s.chip, on && s.chipOn, offlineGrey(offline)]}
                     onPress={() => pick.mutate({ id: a.id, count,
                       member: p.id === "shared" ? null : p.id })}>
            <Text style={{ color: C.text, fontSize: 12 }}>{p.name}</Text>
          </Pressable>);
      })}
    </View>);
  const label = (a: PeopleAccount) =>
    `${a.name}${a.mask ? ` ··${a.mask}` : ""}`;
  const st = PEOPLE_SETUP_STEPS[step];
  const kept = (rows ?? []).map((id) => accounts.find((a) => a.id === id))
    .filter((a): a is PeopleAccount => !!a);
  const last = step === PEOPLE_SETUP_STEPS.length - 1;
  const next = () => (last ? onSetup(false) : setStep(step + 1));
  return (
    <View style={{ marginTop: 12 }}>
      {setup && edit ? (
        <View style={{ borderWidth: 1, borderColor: C.border, borderRadius: 8,
                       padding: 10, marginBottom: 8 }}>
          <Text style={s.hintL2}>
            Step {step + 1} of {PEOPLE_SETUP_STEPS.length}</Text>
          <Text style={{ color: C.text, fontWeight: "600", marginTop: 6 }}>
            {st.title}</Text>
          {st.key === "cards" && cardRows !== null && keptCards.length === 0 && (
            <Text style={[s.hintL2, { marginTop: 6 }]}>
              {cards.length === 0 ? noCards : st.done}</Text>)}
          {st.key === "cards" && keptCards.map((u) => (
            <View key={cardKey(u)} style={{ marginTop: 10 }}>
              <Text style={{ color: C.text }}>{cardUserWords(u)}
                {u.state !== "unnamed" ? `  — Saved — ${cardAnswer(u)}` : ""}</Text>
              {cardChips(u)}
            </View>))}
          {st.key === "accounts" && rows !== null && kept.length === 0 && (
            <Text style={[s.hintL2, { marginTop: 6 }]}>{st.done}</Text>)}
          {st.key === "accounts" && kept.map((a) => (
            <View key={a.id} style={{ marginTop: 10 }}>
              <Text style={{ color: C.text }}>{label(a)}
                {a.state !== "unanswered" ? `  — Saved — ${answer(a)}` : ""}</Text>
              {chips(a, false)}
            </View>))}
          <View style={{ flexDirection: "row", alignItems: "center", gap: 8,
                         marginTop: 12 }}>
            <Pressable accessibilityRole="button" style={s.btn} onPress={next}>
              <Text style={s.btnText}>{last ? "Done" : "Next"}</Text>
            </Pressable>
            <Text style={{ color: C.mut, fontSize: 13, padding: 6 }}
                  accessibilityRole="button" onPress={next}>
              Skip for now</Text>
          </View>
        </View>
      ) : (edit && openLine !== "" && (
        <Pressable accessibilityRole="button" onPress={() => onSetup(true)}
                   style={{ marginBottom: 6 }}>
          <Text style={{ color: C.text, fontSize: 13 }}>
            {openLine} —{" "}
            <Text style={{ color: C.accent }}>answer them</Text></Text>
        </Pressable>))}
      <Pressable accessibilityRole="button" onPress={() => { if (!showList) void refetch(); setShowList(!showList); }}>
        <Text style={{ color: C.accent, fontSize: 13 }}>
          {showList ? "Hide accounts" : `Accounts (${accounts.length})`}</Text>
      </Pressable>
      {showList && accounts.map((a) => (
        <View key={a.id} style={{ marginTop: 10 }}>
          <Text style={{ color: C.text }}>{label(a)}
            {!edit ? `  · ${answer(a)}` : ""}</Text>
          {edit && chips(a, true)}
        </View>))}
      {cards.length > 0 && (
        <Pressable accessibilityRole="button" style={{ marginTop: 8 }}
                   onPress={() => { if (!showCards) void cardRefetch(); setShowCards(!showCards); }}>
          <Text style={{ color: C.accent, fontSize: 13 }}>
            {showCards ? "Hide card users" : `Card users (${cards.length})`}</Text>
        </Pressable>)}
      {showCards && cards.map((u) => (
        <View key={cardKey(u)} style={{ marginTop: 10 }}>
          <Text style={{ color: C.text }}>{cardUserWords(u)}
            {!edit ? `  · ${cardAnswer(u)}` : ""}</Text>
          {edit && cardChips(u)}
        </View>))}
      {moved && <Text style={[s.hintL2, { marginTop: 6 }]}>{moved}</Text>}
      {err && <Note bad style={[s.hintL, { marginTop: 8, color: C.warn }]}>{err}</Note>}
    </View>);
}

// Whose each Amazon account is: every charge matched to one of its
// orders is that person's, above the card user and the store rules. One
// list of every account, named or not, the ones not named yet first and
// prompted. Same words as the web card.
function HouseholdAmazon({ people, edit }: { people: Person[]; edit: boolean }) {
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  const key = ["people", "amazon-accounts"];
  const q = useQuery({ queryKey: key, enabled: !!client,
                       queryFn: () => client!.peopleAmazonAccounts() });
  const [err, setErr] = useState<string | null>(null);
  const [moved, setMoved] = useState<string | null>(null);
  const [show, setShow] = useState(false);
  // the login whose start day is being picked
  const [dating, setDating] = useState<PeopleAmazonAccount | null>(null);
  const live = people.filter((p) => !p.archived);
  const nameOf = (id: string | null | undefined) =>
    people.find((p) => p.id === id)?.name ?? "someone";
  const pick = useMutation({
    mutationFn: (v: { a: PeopleAmazonAccount; member: string | null;
                      starts: string | null }) =>
      // the version the row showed (the list may be a days-old cache): an
      // answer changed since elsewhere is refused, never half overwritten
      client!.amazonAccountSet(v.a.account, v.member, v.starts, v.a.version),
    onSuccess: (r, v) => {
      setErr(null);
      setMoved(r.would_move
        ? `${r.would_move} charge${r.would_move === 1 ? "" : "s"} changed person.`
        : null);
      qc.setQueryData<typeof q.data>(key, (o) => o && {
        ...o, amazon_accounts: (o.amazon_accounts ?? []).map((a) =>
          a.account === v.a.account
            ? { ...a, member: r.member ?? null, starts: r.starts ?? null,
                state: r.member ? "person" : "shared",
                version: r.version ?? a.version } : a) });
      qc.invalidateQueries({ queryKey: key });
      byPersonChanged(qc);
    },
    onError: (e) => {
      setErr(errText(e));
      // changed elsewhere (or busy): reload the list as it is now
      if (e instanceof ApiError && e.status === 409)
        qc.invalidateQueries({ queryKey: key });
    } });
  const accounts = q.data?.amazon_accounts ?? [];
  if (accounts.length === 0) return null;
  const busy = pick.isPending || offline;
  // the person a save of the day alone sends: the row's answer as it is
  // (undefined: no single answer to date)
  const current = (a: PeopleAmazonAccount) =>
    a.state === "shared" ? null : a.state === "person" && a.member
      ? a.member : undefined;
  const unnamed = accounts.filter((a) => a.state === "unnamed" && a.orders > 0)
    .length;
  const answer = (a: PeopleAmazonAccount) =>
    a.state === "person"
      ? `${nameOf(a.member)}${people.find((p) => p.id === a.member)?.archived
          ? " (archived)" : ""}`
      : a.state === "shared" ? "Shared" : "not named yet";
  // the charge editor's chips: Shared first, then each live person
  const chips = (a: PeopleAmazonAccount) => (
    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
      {[{ id: "shared", name: "Shared" }, ...live].map((p) => {
        const on = p.id === "shared" ? a.state === "shared"
          : a.state === "person" && a.member === p.id;
        return (
          <Pressable accessibilityRole="button" key={p.id}
                     accessibilityLabel={`Amazon ${a.account}: ${p.name}`}
                     accessibilityState={{ selected: on }}
                     disabled={!edit || busy}
                     style={[s.chip, on && s.chipOn, offlineGrey(offline)]}
                     onPress={() => pick.mutate({ a,
                       member: p.id === "shared" ? null : p.id,
                       starts: a.starts ?? null })}>
            <Text style={{ color: C.text, fontSize: 12 }}>{p.name}</Text>
          </Pressable>);
      })}
    </View>);
  return (
    <View style={{ marginTop: 8 }}>
      {edit && unnamed > 0 && !show && (
        <Pressable accessibilityRole="button" onPress={() => setShow(true)}
                   style={{ marginBottom: 6 }}>
          <Text style={{ color: C.text, fontSize: 13 }}>
            {amazonOpenLine(unnamed)} —{" "}
            <Text style={{ color: C.accent }}>answer them</Text></Text>
        </Pressable>)}
      <Pressable accessibilityRole="button"
                 onPress={() => { if (!show) void q.refetch(); setShow(!show); }}>
        <Text style={{ color: C.accent, fontSize: 13 }}>
          {show ? "Hide Amazon accounts" : `Amazon accounts (${accounts.length})`}</Text>
      </Pressable>
      {show && accounts.map((a) => (
        <View key={a.account} style={{ marginTop: 10 }}>
          <Text style={{ color: C.text }}>{amazonWords(a)}
            {!edit ? `  · ${amazonStartWords(answer(a), a.starts)}`
              : a.starts && a.state !== "unnamed"
                ? `  · ${amazonStartWords(answer(a), a.starts)}` : ""}</Text>
          {edit && chips(a)}
          {edit && current(a) !== undefined && (
            <View style={{ flexDirection: "row", alignItems: "center",
                           gap: 6, marginTop: 6 }}>
              <Text style={s.hintL2}>From</Text>
              <View style={[{ flex: 1 }, offlineGrey(offline)]}
                    pointerEvents={busy ? "none" : "auto"}>
                <DateField value={a.starts ?? ""}
                           placeholder={`Amazon ${a.account} from`}
                           onPress={() => setDating(a)}
                           onClear={() => pick.mutate({ a,
                             member: current(a) ?? null, starts: null })} />
              </View>
            </View>)}
        </View>))}
      {dating && (
        <DatePicker key={dating.account} visible
                    title={`Amazon ${dating.account} from`}
                    value={dating.starts ?? ""}
                    onPick={(d) => {
                      const who = current(dating);
                      if (who !== undefined)
                        pick.mutate({ a: dating, member: who,
                                      starts: d || null });
                    }}
                    onClose={() => setDating(null)} />)}
      {moved && <Text style={[s.hintL2, { marginTop: 6 }]}>{moved}</Text>}
      {err && <Note bad style={[s.hintL, { marginTop: 8, color: C.warn }]}>{err}</Note>}
    </View>);
}

function ContinuityCard() {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  // mailing the packet sends to a member: not the shared login's to do
  const sendLock = useSharedLock("grant");
  const q = useQuery({ queryKey: ["continuity"],
                       queryFn: () => client!.continuity(), enabled: !!client,
    staleTime: 5 * 60_000 });
  const [note, setNote] = useState<string | null>(null);
  const [who, setWho] = useState<string | null>(null);
  const [to, setTo] = useState("");
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const d = q.data;
  const noteNow = note ?? d?.note ?? "";
  const whoNow = who ?? d?.prepared_for ?? "";
  const dirty = !!d && (noteNow !== d.note || whoNow !== d.prepared_for);
  // The PDF and the email are printed from the SAVED note, so an edit
  // still in the box is saved first — otherwise the packet handed to
  // someone would carry the old words while the screen shows the new ones.
  const persist = async () => {
    const r = await client!.continuitySave({ note: noteNow,
                                             prepared_for: whoNow });
    qc.setQueryData<Continuity>(["continuity"], (o) => o && { ...o, ...r });
    setNote(null); setWho(null);
  };
  const save = useMutation({
    mutationFn: persist,
    onSuccess: () => setMsg({ text: "Saved." }),
    onError: (e) => setMsg({ text: stepUpMsg(e), bad: true }),
  });
  const get = useMutation({
    mutationFn: async () => {
      if (dirty) await persist();
      const t = await client!.exportTicket("continuity");
      await client!.download(t.url, "oikonome-continuity.pdf");
    },
    onSuccess: () => setMsg({ text: "Downloaded." }),
    onError: (e) => setMsg({ text: stepUpMsg(e), bad: true }),
  });
  const mail = useMutation({
    mutationFn: async () => {
      if (dirty) await persist();
      return client!.continuityEmail(to.trim());
    },
    onSuccess: (r) => setMsg({ text: `Sent to ${r.to}.` }),
    onError: (e) => setMsg({ text: stepUpMsg(e), bad: true }),
  });
  const busy = save.isPending || get.isPending || mail.isPending;
  const askMail = () => Alert.alert(
    "Email the continuity packet?",
    `It goes to ${to.trim()} — the whole shape of the household's money. `
    + "You'll confirm it's you first.",
    [{ text: "Send", onPress: () => mail.mutate() },
     { text: "Cancel", style: "cancel" }]);
  return (
    <Card>
      <H>Continuity packet</H>
      <Text style={s.hintL}>
        One PDF, printed from what Oikonome already knows, for the person
        left running the household if something happens to you. It holds
        no passwords.{" "}
        <Text style={{ color: C.accent }}
              onPress={() => router.push(
                "/help?topic=continuity-packet" as never)}>
          How this works</Text>
      </Text>
      {/* the note says where the will and the passwords are: the server
          sends its text to the owner alone, and anyone else is told only
          that one is written — so they get no box to type over it in */}
      {d?.note_readable === false ? (
        <Text style={[s.hintL2, { marginTop: 10 }]}>
          Only the household owner can read this note.</Text>
      ) : (<>
      <Text style={[s.hintL2, { marginTop: 10 }]}>Prepared for (optional)</Text>
      <TextInput {...fieldA11y("Prepared for (optional)")}
                 style={s.input} placeholder="a name, e.g. Sam"
                 placeholderTextColor={C.mut} maxLength={120}
                 value={whoNow} onChangeText={setWho} />
      <Text style={[s.hintL2, { marginTop: 10 }]}>
        Where the rest is — printed as the first section</Text>
      <TextInput {...fieldA11y("Where the rest is — printed as the first section")}
                 style={[s.input, { minHeight: 110, textAlignVertical: "top" }]}
                 multiline maxLength={d?.note_max ?? 4000}
                 placeholder={"Passwords: in the family password manager; "
                   + "the recovery kit is in the safe.\nWill and life "
                   + "insurance: top drawer of the desk; the lawyer is…\n"
                   + "Call…"}
                 placeholderTextColor={C.mut}
                 value={noteNow} onChangeText={setNote} />
      </>)}
      <View style={{ flexDirection: "row", gap: 8, marginTop: 8,
                     flexWrap: "wrap" }}>
        {d?.note_readable !== false && (<>
        <Pressable accessibilityRole="button"
                   style={[s.btn, s.btnQuiet, (!dirty || busy) && { opacity: 0.5 }, offlineGrey(offline)]}
                   disabled={!dirty || busy || offline} onPress={() => save.mutate()}>
          <Text style={s.btnText}>{save.isPending ? "saving…" : "Save"}</Text>
        </Pressable>
        <OfflineNote />
        </>)}
        <Pressable accessibilityRole="button" style={[s.btn, (busy || !d) && { opacity: 0.5 }]}
                   disabled={busy || !d} onPress={() => get.mutate()}>
          <Text style={s.btnText}>
            {get.isPending ? "preparing…" : "Download PDF"}</Text>
        </Pressable>
      </View>
      {dirty && (
        <Text style={[s.hintL2, { marginTop: 6 }]}>
          Your edits are saved before the PDF or email goes out.</Text>
      )}
      {d && (
        <View style={{ marginTop: 12 }}>
          <Text style={s.hintL2}>
            Email a copy{d.members_only ? " to someone in the household" : ""}
          </Text>
          {d.members_only ? (
            <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6,
                           marginTop: 6 }}>
              {d.members.map((m) => (
                <Pressable accessibilityRole="button" key={m} style={[s.chip, to === m && s.chipOn]}
                           onPress={() => setTo(m)}>
                  <Text style={{ color: C.text, fontSize: 12 }}>{m}</Text>
                </Pressable>
              ))}
            </View>
          ) : (
            <TextInput {...fieldA11y("Their email address")}
                       style={s.input} placeholder="their email address"
                       placeholderTextColor={C.mut} autoCapitalize="none"
                       keyboardType="email-address" value={to}
                       onChangeText={setTo} />
          )}
          <Pressable accessibilityRole="button"
                     style={[s.btn, s.btnQuiet, { alignSelf: "flex-start",
                              marginTop: 8 },
                             (busy || !to.trim() || !d.mail_configured
                              || !!sendLock) && { opacity: 0.5 }]}
                     disabled={busy || !to.trim() || !d.mail_configured
                               || !!sendLock}
                     onPress={askMail}>
            <Text style={s.btnText}>
              {mail.isPending ? "sending…" : "Email the packet"}</Text>
          </Pressable>
          {!d.mail_configured && (
            <Text style={[s.hintL2, { marginTop: 6 }]}>
              Email isn't configured on this instance — download the PDF and
              hand it over instead.</Text>
          )}
          {d.members_only && (
            <Text style={[s.hintL2, { marginTop: 6 }]}>
              Hosted mails the household's finances only to an address with
              an account here. Invite them under Household first, or download
              the PDF and hand it over.</Text>
          )}
        </View>
      )}
      {msg && <Note bad={!!msg.bad} style={[s.hintL, { marginTop: 8,
                                       color: msg.bad ? C.warn : C.good }]}>
        {msg.text}</Note>}
    </Card>
  );
}

export default function Settings() {
  const { client, serverUrl, signOut } = useSession();
  const [testMsg, setTestMsg] = useState<string | null>(null);
  // the test reaches every member's devices: not the shared login's to send
  const pushTestLock = useSharedLock("grant");
  const testPush = useMutation({
    // a token the relay marked dead is revived by registering again, and
    // the launch-time registration runs once per sign-in: re-check it
    // here, or the test answers "no live push subscription" to a phone
    // that is signed in and allowed notifications
    mutationFn: async () => {
      await registerNativePush(client!, { recheck: true });
      return client!.notifyTest("push");
    },
    onSuccess: (d) => setTestMsg(
      d.delivered ? `Sent — delivered to ${d.delivered} target${
        d.delivered === 1 ? "" : "s"}.` : "Sent."),
    onError: (e) => setTestMsg(errText(e)),
  });
  const qc = useQueryClient();
  const me = useQuery({
    queryKey: ["me"],
    queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000,
  });
  const devices = useQuery({
    queryKey: ["devices"],
    queryFn: () => client!.devices(),
    enabled: !!client, staleTime: 5 * 60_000,
  });
  // the sign-out dialog promised a revoked token; when that can't be
  // delivered, the broken promise is said out loud instead of papered over
  const offerLocalSignOut = () => {
    Alert.alert("Couldn't revoke this device's token",
      "The server couldn't confirm the revocation. Signing out locally "
      + "leaves this device's token active until it expires or is "
      + "revoked from another device (Security & household → Sessions).",
      [{ text: "Cancel", style: "cancel" },
       { text: "Sign out locally anyway", style: "destructive",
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

  // the web's settings search + status subtitles — computed from
  // queries the app already keeps warm, never extra fetches per row
  // a door elsewhere may open Settings on one section (?find=…, e.g. the
  // Assistant's "set one up" → the AI section)
  const { find } = useLocalSearchParams<{ find?: string }>();
  const [filter, setFilter] = useState(typeof find === "string" ? find : "");
  // reads are demo-safe — the sections render (untouchable) on demo too
  const owner = me.data?.role === "owner";
  // the shared demonstration login may not mint a token, a hook or a
  // support window, nor point mail, the AI endpoint or a restored bundle
  // anywhere new; those cards stay visible, switched off, saying why
  const lockGrant = useSharedLock("grant");
  const connsQ = useQuery({ queryKey: ["connections"],
    queryFn: () => client!.connections(), enabled: !!client && owner });
  // who the daily email actually reaches is the server's line
  // (notify/reach) — the web's Settings list prints the same one
  const schedQ = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(),
    select: (v) => v.email_reach ?? null,
    enabled: !!client && owner });
  const q2 = filter.trim().toLowerCase();
  const hit = (words: string) =>
    q2 === "" || words.toLowerCase().includes(q2);
  const hits = {
    conn: hit("connections providers plaid mx simplefin bank keys "
      + "scripts manage accounts rename hide remove add link reconnect"),
    tokens: hit("script tokens api bearer collectors community push import"),
    invest: hit("investment fees basis advisory fee robo advisor net worth "
      + "money in cost basis self-directed exempt brokerage"),
    webhooks: hit("webhooks webhook events post url signature home assistant "
      + "automation matrix integrations outbound"),
    readtokens: hit("integration tokens read token api bearer prometheus "
      + "metrics grafana home assistant sensor mcp assistant scrape "
      + "endpoints summary"),
    move: hit("move fresh environment bundle passphrase connections "
      + "backup import"),
    continuity: hit("continuity packet if i die spouse partner survivor "
      + "estate emergency pdf where things are will print"),
    smtp: hit("email delivery smtp host port password sender test"),
    daily: hit("daily email verdict recipients schedule cadence monthly "
      + "monthly report send email now sms push"),
    family: hit("users family household members invite viewer role"),
    people: hit("people person shared whose money primary earner spouse "
      + "children colour archive"),
    billing: !!ext.account && hit(ext.account.keywords),
    support: hit("support access grant operator help data consent"),
    feedback: hit("feedback bug report reports"),
    system: hit("system health doctor checks diagnostics collectors "
      + "scripts bundle"),
    rules: hit("rules categorization learn model seed correct disable rename "
      + "custom category"),
    merchants: hit("merchant merchants payee rename merge logos icons "
      + "minimal location map where details"),
    llm: hit("ai assistant smart categorization llm ollama openai model "
      + "endpoint api key extra body vision receipts"),
    setup: hit("setup wizard walkthrough guided onboarding welcome tour "
      + "re-run rerun restart redo first run retirement retire business "
      + "birthdate"),
    // the two on-device switches (biometric gate, capture block) live on
    // the Security & household screen with everything else security, so
    // their words point there too
    security: hit("security password two-factor totp 2fa passkeys "
      + "sessions devices signed in sign out delete account erase "
      + "biometric face id fingerprint lock screenshot screen recording "
      + "capture this device"),
    prefs: hit("preferences theme dark light appearance home page default "
      + "landing screen opens"),
  };
  // the web's status board, on the rows the app can answer cheaply
  // a removed link linked again since is history, not a connection; the
  // count that needs a hand is the server's (the web's header and list)
  const nConns = (connsQ.data?.connections ?? [])
    .filter((c) => !c.replaced).length;
  const nBad = connsQ.data?.attention ?? 0;
  const connSub = connsQ.data
    ? `${nConns} linked${nBad ? ` · ${nBad} need${
        nBad === 1 ? "s" : ""} attention` : ""}`
    : null;
  const connWarn = nBad > 0;
  const schedSub = schedQ.data ? schedQ.data.daily.text : null;
  const schedWarn = !!schedQ.data?.daily.warn;

  // The dialog promises "this device's token is revoked", so the
  // decision can't ride whatever the devices query happens to hold at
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
    Alert.alert("Sign out", "This device's token is revoked and the app "
      + "returns to the login screen.", [
      { text: "Cancel", style: "cancel" },
      { text: "Sign out", style: "destructive",
        onPress: () => { void doSignOut(); } },
    ]);
  };

  return (
    <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 32 }}
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                                      progressBackgroundColor={C.card}
                                      onRefresh={() => Promise.all([
                                        me.refetch(), devices.refetch()])} />}>
      <OutboundPausedBanner />
      {/* the account read kept from before a refresh that failed */}
      <StaleLine query={me} />
      <Card>
        <H>Account</H>
        <KV k="Signed in as" v={me.data?.email ?? "…"} />
        <KV k="Role" v={me.data?.role ?? "…"} tone="mut" />
        <KV k="Server" v={serverUrl ?? "…"} tone="mut" />
        <KV k="Server version" v={me.data?.version ?? "…"} tone="mut" />
        {/* read from app.json at build time — the fast way to check
            what's actually installed, and it can't drift from the
            version the build was cut with */}
        <KV k="App build" v={Constants.expoConfig?.version ?? "…"}
            tone="mut" />
      </Card>
      <Card>
        <H>This household's devices</H>
        <StaleLine query={devices} />
        {devices.data === undefined && devices.isError && (
          <FailedLine q={devices} what="the devices" />)}
        {(devices.data?.devices ?? []).map((d) => (
          <KV key={d.id}
              k={`${d.device_name}${d.current ? " (this device)" : ""}`}
              v={d.last_seen ? `seen ${mmddyy(localDayOf(d.last_seen))}`
                             : `added ${mmddyy(localDayOf(d.created_at))}`}
              tone={d.current ? undefined : "mut"} />
        ))}
        <Text style={s.hint}>
          Revoke another device under Security &amp; household →
          Sessions; this phone&apos;s biometric lock and screenshot block
          are there too.
        </Text>
      </Card>
      {/* a member's own daily-email switch — the web's MyEmailCard: the
          household schedule is the owner's, whether it reaches THIS inbox
          is the member's */}
      {me.data?.role !== "owner" && <><MyEmailCard /><MyPushCard /></>}
      {/* owner chrome, like the web — a viewer reads the household but
          does not walk off with its full export */}
      {me.data?.role === "owner" && (
        <Card>
          <H>Your data</H>
          <Text style={s.hintL}>
            Everything is exportable, always: the full export ZIP
            {me.data && !me.data.hosted
              ? ", or the exact database dump — restore one with "
                + "./oikonome.sh restore <file>"
              : ""}
            .
          </Text>
          <ExportDownloads dump={!me.data.hosted && me.data.role === "owner"} />
        </Card>
      )}
      {me.data?.role === "owner" && !me.data.demo && hits.continuity && (
        <ContinuityCard />
      )}
      <Card>
        <H>Notifications</H>
        <Text style={s.hint}>
          Cadences and channels live under More → Email &amp; Push;
          this phone receives push once signed in.
        </Text>
        {/* the test is the owner's, as on the web, and it reaches every
            phone and browser registered in the household, not this
            phone alone */}
        {owner && !me.data?.demo && (
          <Pressable accessibilityRole="button"
                     style={[s.testBtn, (testPush.isPending || !!pushTestLock)
                                        && { opacity: 0.5 }]}
                     disabled={testPush.isPending || !!pushTestLock}
                     onPress={() => { setTestMsg(null); testPush.mutate(); }}>
            <Text style={{ color: C.text, fontWeight: "600" }}>
              Send test push to every household device
            </Text>
          </Pressable>
        )}
        {testMsg && (
          <Note style={[s.hint, { color: C.good }]}
                onPress={() => setTestMsg(null)}>{testMsg}</Note>
        )}
      </Card>
      {/* owner-only, never on demo — the web shows viewers only
          Users + Security, and demo is read-only at the server. The
          sections mirror the web Settings page; a card lives inline,
          a full screen links out — same /api/settings keys, so a
          change here IS a change there. */}
      {/* demo shows the whole page, untouchable, under the banner —
          the web renders the same cards inside a disabled fieldset */}
      {me.data?.demo && me.data.role === "owner" && (
        <Text style={[s.hint, { color: C.warn }]}>
          Demo instance — settings are read-only. Everything here is
          shown exactly as the real app renders it, but nothing can be
          changed: the login is shared, so a change would follow the
          next visitor. Explore freely; the data is synthetic.
        </Text>
      )}
      {/* A member gets the settings that are the household's MONEY —
          rules, merchants, the roster, their own security. The rows left
          out are the ACCOUNT: connections and their keys, the mail
          plumbing, exports and bundles, the AI endpoint, billing, the
          instance's health, the setup wizard. Each of those 403s on
          save, and a control that quietly does nothing is worse than one
          that is not there. */}
      {!!me.data && me.data.role !== "viewer" && (
      <View pointerEvents={me.data.demo ? "none" : "auto"}
            style={me.data.demo ? { opacity: 0.55 } : undefined}>
      <>
        {/* the web's settings search — the same keyword index, so the
            two pages find things by the same words */}
        <TextInput {...fieldA11y("Search settings")} style={s.search} placeholder="Search settings…"
                   placeholderTextColor={C.mut} autoCapitalize="none"
                   value={filter} onChangeText={setFilter} />
        {owner && (hits.conn || hits.tokens || hits.move || hits.invest) && (
          <SectionHead>Connections</SectionHead>
        )}
        {owner && hits.conn && (<>
          <NavRow label="Bank connections"
                  sub={connSub
                    ?? "link, fix, sync, remove — on the Accounts tab"}
                  warn={connWarn}
                  href="/accounts" />
          <NavRow label="Where should your data come from?"
                  sub="providers compared · Plaid/MX keys · SimpleFIN"
                  href="/connect-hub" />
          {/* the plan may not include the cross-check; the server
              refuses the setting then, so the switch is not offered */}
          {me.data.features?.plaid_recurring !== false
            && <PlaidRecurringCard />}
          {!me.data.demo && me.data.features?.enrich !== false
            && <EnrichCard />}
        </>)}
        {/* the web's Investment fees & basis card, under Connections like
            the web */}
        {owner && hits.invest && <InvestmentFeesCard />}
        {/* hosted included — the web renders script tokens everywhere */}
        {owner && hits.tokens && (
          <SharedLock note={lockGrant}><ScriptTokensCard /></SharedLock>)}
        {owner && hits.move && !me.data.hosted && (
          <SharedLock note={lockGrant}>
            <ConnectionsBackupCard />
          </SharedLock>)}
        {owner && (hits.smtp || hits.daily)
          && <SectionHead>Email &amp; Push</SectionHead>}
        {owner && hits.smtp && !me.data.hosted && (
          <SharedLock note={lockGrant}><SmtpCard /></SharedLock>)}
        {owner && hits.daily && (
          <NavRow label="Email & Push"
                  sub={schedSub
                    ?? "cadences, recipients, email, SMS + push channels"}
                  warn={schedWarn}
                  href="/notifications" />
        )}
        {/* the web's Settings → Integrations: what the instance tells
            other programs — webhooks out, the read doors in */}
        {owner && (hits.webhooks || hits.readtokens)
          && <SectionHead>Integrations</SectionHead>}
        {owner && hits.webhooks && !me.data.demo && (
          <SharedLock note={lockGrant}><WebhooksCard /></SharedLock>)}
        {owner && hits.readtokens && !me.data.demo && (
          <SharedLock note={lockGrant}>
            <ScriptTokensCard scope="read" />
          </SharedLock>)}
        {owner && hits.readtokens && <EndpointsCard />}
        {(hits.family || hits.people) && <SectionHead>Household</SectionHead>}
        {hits.family && (
          <NavRow label="Members & invites"
                  sub="members, one-time invite links"
                  href="/security" />)}
        {hits.people && (
          <SharedLock note={lockGrant}><PeopleCard /></SharedLock>)}
        {/* the web's Settings → Preferences: how the app presents itself
            (theme is this phone's own; the home pages are the household's) */}
        {hits.prefs && (<>
          <SectionHead>Preferences</SectionHead>
          <ThemeCard />
          <HomePageCard />
        </>)}
        {(hits.feedback || (owner && hits.system))
          && <SectionHead>Data</SectionHead>}
        {/* Feedback is a member-visible toggle (the web and the server
            both allow it) — only System health below stays owner-only */}
        {hits.feedback && <FeedbackToggleCard />}
        {owner && hits.system && !me.data.hosted && (
          <NavRow label="System health"
                  sub="doctor checks, collectors" href="/doctor" />
        )}
        {hits.rules && (<>
          <SectionHead>Categorization</SectionHead>
          <NavRow label="Rules"
                  sub="learned rules, rename a custom category"
                  href="/rules" />
        </>)}
        {hits.merchants && (<>
          {/* its own section, like the web's Settings → Merchants */}
          <SectionHead>Merchants</SectionHead>
          <NavRow label="Merchants"
                  sub="rename or merge payees, details and where they are"
                  href="/merchants" />
          <LogosToggleCard />
        </>)}
        {owner && hits.llm && (<>
          <SectionHead>AI</SectionHead>
          <SharedLock note={lockGrant}>
            <LlmCard hosted={!!me.data.hosted} />
          </SharedLock>
        </>)}
        {owner && hits.setup && (<>
          <SectionHead>Wizards</SectionHead>
          <WizardsCard />
        </>)}
        {owner && hits.billing && AccountCard && (<>
          <SectionHead>{ext.account!.label}</SectionHead>
          {ext.settingsCards.map((Card, i) => <Card key={i} />)}
          <AccountCard />
        </>)}
        {owner && me.data.hosted && hits.support && (<>
          <SectionHead>Support</SectionHead>
          <SharedLock note={lockGrant}>
            <SupportAccessCard owner />
          </SharedLock>
        </>)}
        {hits.security && (<>
          <SectionHead>Security</SectionHead>
          <NavRow label="Security & household"
                  sub={me.data.totp_enabled
                    ? "2FA on · password, sessions, delete account"
                    : "no 2FA — password, sessions, delete account"}
                  warn={!me.data.totp_enabled}
                  href="/security" />
        </>)}
        {filter.trim() !== ""
          && !Object.values(hits).some(Boolean) && (
          <Text style={s.hint}>
            Nothing matches “{filter.trim()}” — try “smtp”, “2fa”,
            “export”.
          </Text>
        )}
      </>
      </View>
      )}
      <Pressable accessibilityRole="button"
                 style={[s.signOut, revoke.isPending && { opacity: 0.5 }]}
                 disabled={revoke.isPending} onPress={confirmSignOut}>
        <Text style={s.signOutText}>
          {revoke.isPending ? "Signing out…" : "Sign out on this device"}
        </Text>
      </Pressable>
      {/* passkeys exist on a hosted instance only; a self-hosted web app
          has no passkey card to send anyone to */}
      {!!me.data?.hosted && (
        <Text style={s.hint}>
          Passkey enrollment is managed on the web app.
        </Text>
      )}
    </ScrollView>
  );
}

// ---- SMTP (self-host) — where the daily verdict and alerts go OUT
// through; blank password keeps the stored one ----
function SmtpCard() {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const d = settings.data as (Record<string, unknown> | undefined);
  const [seeded, setSeeded] = useState(false);
  const [host, setHost] = useState("");
  const [port, setPort] = useState("587");
  const [user, setUser] = useState("");
  const [pw, setPw] = useState("");
  const [from, setFrom] = useState("");
  const [starttls, setStarttls] = useState(true);
  const [msg, setMsg] = useState<string | null>(null);
  // a refusal reads as one: the server's words never come back green
  const [refused, setRefused] = useState(false);
  if (d && !seeded) {
    setHost(String(d.smtp_host ?? ""));
    setPort(String(d.smtp_port ?? 587));
    setUser(String(d.smtp_user ?? ""));
    setFrom(String(d.smtp_from ?? ""));
    setStarttls(d.smtp_starttls !== false);
    setSeeded(true);
  }
  const save = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: () => saveSettings(qc, client!, {
      smtp_host: host.trim(), smtp_port: port.trim(),
      smtp_user: user.trim(), smtp_from: from.trim(),
      smtp_starttls: starttls,
      ...(pw.trim() ? { smtp_password: pw.trim() } : {}) }),
    // the username box takes the saved login's masked form back: a mask
    // left over once the login is gone stands for nothing
    onSuccess: (v) => {
      setPw(""); setUser(String(v.smtp_user ?? ""));
      setRefused(false); setMsg("Email delivery settings saved.");
      qc.invalidateQueries({ queryKey: ["doctor"] });
    },
    onError: (e) => { setRefused(true); setMsg(errText(e)); },
  });
  const test = useMutation({
    mutationFn: () => client!.smtpTest(),
    onSuccess: (r) => {
      // a partial failure must read as a failure, and a skipped
      // address must be named
      const bits = [`sent to ${r.sent_to.join(", ") || "nobody"} via ${
        r.via}${r.failed.length ? "" : " ✓"}`];
      for (const sk of r.skipped ?? [])
        bits.push(`${sk.email} — not sent: ${sk.reason}`);
      for (const f0 of r.failed)
        bits.push(`${f0.email} failed — ${f0.error}`);
      setRefused(false); setMsg(bits.join("\n"));
    },
    onError: (e) => { setRefused(true); setMsg(errText(e)); },
  });
  const pwSet = !!d?.smtp_password_set;
  const [smtpOpen, setSmtpOpen] = useState(false);
  // the fields hold defaults until the stored values land: a save before
  // then would blank the user and sender nobody saw
  const waits = saveWaits(seeded, settings.isError);
  return (
    <Card>
      <View style={{ flexDirection: "row", alignItems: "center" }}>
        <View style={{ flex: 1 }}>
          <H>Email delivery (SMTP)</H>
          {/* the web's collapsed summary IS the current-state readout */}
          {!smtpOpen && (
            <Text style={s.hintL}>
              {host.trim()
                ? `${host.trim()}:${port.trim() || "587"}`
                : "using the operator's OIKONOME_SMTP_* settings"}
            </Text>
          )}
        </View>
        <Text style={{ color: C.accent, fontSize: 13 }}
              onPress={() => setSmtpOpen((x) => !x)}>
          {smtpOpen ? "done" : "change"}
        </Text>
      </View>
      {smtpOpen && (<>
      <Text style={s.hintL}>
        Where the daily verdict, alerts, invites, and feedback emails go
        out through — any provider works (Proton, Fastmail, Gmail
        app-password…).{" "}
        <Text style={{ color: C.accent }}
              onPress={() => router.push(
                "/help?topic=quickstart" as never)}>
          How this works</Text>
      </Text>
      <TextInput {...fieldA11y("SMTP server")} style={s.input} placeholder="smtp.fastmail.com"
                 placeholderTextColor={C.mut} autoCapitalize="none"
                 value={host} onChangeText={setHost} />
      <View style={{ flexDirection: "row", gap: 6 }}>
        <TextInput {...fieldA11y("SMTP port")} style={[s.input, { width: 80 }]} placeholder="587"
                   placeholderTextColor={C.mut} keyboardType="number-pad"
                   value={port} onChangeText={setPort} />
        <TextInput {...fieldA11y("SMTP username")} style={[s.input, { flex: 1 }]}
                   placeholder="username (you@example.com)"
                   placeholderTextColor={C.mut} autoCapitalize="none"
                   value={user} onChangeText={setUser} />
      </View>
      {/* some relays take their token as the username, so the read
          carries it masked; left as shown it keeps the stored one */}
      {d?.smtp_user_set ? (
        <Text style={s.hintL2}>A username is set — replace it to change.</Text>
      ) : null}
      <TextInput {...fieldA11y("SMTP password / app password")} style={s.input}
                 placeholder={pwSet
                   ? "•••••••• (one is set — type to replace)"
                   : "password / app password"}
                 placeholderTextColor={C.mut} secureTextEntry
                 value={pw} onChangeText={setPw} />
      <TextInput {...fieldA11y("From address")} style={s.input}
                 placeholder="from address (oikonome@example.com)"
                 placeholderTextColor={C.mut} autoCapitalize="none"
                 value={from} onChangeText={setFrom} />
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8,
                     marginTop: 6 }}>
        <Text style={{ color: C.text, fontSize: 13, flex: 1 }}>
          Use STARTTLS{" "}
          <Text style={s.hintL2}>
            — turn off only for a plain relay on your own network
          </Text>
        </Text>
        <Switch value={starttls}
                accessibilityLabel="Use STARTTLS"
                onValueChange={setStarttls}
                trackColor={{ true: C.accent, false: C.hover }}
                thumbColor={C.text} />
      </View>
      {msg ? (
        <Note bad={refused || msg.includes("failed")}
              style={{ color: refused || msg.includes("failed") ? C.bad : C.good,
                       fontSize: 12, marginTop: 4 }}
              onPress={() => setMsg(null)}>{msg}</Note>
      ) : null}
      <View style={{ flexDirection: "row", gap: 8, marginTop: 6 }}>
        <Pressable accessibilityRole="button" style={[s.btn, (save.isPending || !!waits)
                             && { opacity: 0.5 }, offlineGrey(offline)]}
                   disabled={save.isPending || !!waits || offline}
                   onPress={() => save.mutate()}>
          <Text style={s.btnText}>
            {save.isPending ? "saving…" : "Save SMTP settings"}
          </Text>
        </Pressable>
        <OfflineNote />
        <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                     test.isPending && { opacity: 0.5 }]}
                   disabled={test.isPending}
                   onPress={() => test.mutate()}>
          <Text style={[s.btnText, { color: C.mut }]}>
            {test.isPending ? "sending…" : "Send test email"}
          </Text>
        </Pressable>
      </View>
      {waits && <Text style={s.hintL}>{waits}</Text>}
      </>)}
    </Card>
  );
}

// ---- AI backends (optional) — OpenAI-compatible endpoints + which
// one handles each task; secrets stay write-only ----
type Backend = {
  id: string; name: string; url: string; model: string;
  // extra_body follows the api_key contract: the server reports only
  // presence (extra_body_set), "" on save keeps the stored JSON, and
  // an explicit null clears it
  vision_model?: string; api_key?: string;
  extra_body?: string | null;
  api_key_set?: boolean; extra_body_set?: boolean;
};
const LLM_TASKS: [string, string][] = [
  ["assistant", "Assistant"], ["categorize", "Categorization & tags"],
  ["vision", "Receipts & documents"]];

function LlmCard({ hosted }: { hosted: boolean }) {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const d = settings.data as (Record<string, unknown> | undefined);
  const [seeded, setSeeded] = useState(false);
  const [backends, setBackends] = useState<Backend[]>([]);
  const [roles, setRoles] = useState<Record<string, string>>({});
  const [taxOk, setTaxOk] = useState(false);
  const [bundledVision, setBundledVision] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  // the view the rows on screen were built from: its list versions go
  // with the save, so a list another device saved since is merged rather
  // than replaced. The cached view moves on every refetch; this does not.
  const [basis, setBasis] = useState<SettingsView | null>(null);
  if (d && !seeded) {
    setBasis(d as SettingsView);
    // a legacy single-endpoint config shows as one synthetic row
    setBackends(llmBackendsSeed(d));
    setRoles((d.llm_roles as Record<string, string> | null) ?? {});
    setTaxOk(!!d.taxdocs_allow_remote_llm);
    setBundledVision(String(d.llm_vision_model ?? ""));
    setSeeded(true);
  }
  const bundled = !!d?.llm_bundled;
  const bundledModel = (d?.llm_bundled as { model?: string } | undefined)
    ?.model ?? "";
  // the web's local/cloud tag — where the merchant names actually go
  const isLocal = (url: string) => {
    const h = (url.split("//")[1] ?? "").split(/[/:]/)[0].toLowerCase();
    return !!h && (h === "localhost" || h.endsWith(".local")
      || !h.includes(".")
      || /^(10\.|192\.168\.|127\.|172\.(1[6-9]|2\d|3[01])\.)/.test(h));
  };
  // the rows hold an empty list until the stored backends land: a save
  // before then would post that empty list over them
  const waits = saveWaits(seeded, settings.isError);
  const effective = (d?.llm_effective ?? {}) as
    Record<string, { model?: string; url?: string } | undefined>;
  const save = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: () => saveSettings(qc, client!, {
      llm_backends: backends.map(
        ({ api_key_set, extra_body_set, ...rest }) => rest),
      llm_roles: roles,
      taxdocs_allow_remote_llm: taxOk ? "1" : "",
      ...(bundled ? { llm_vision_model: bundledVision.trim() } : {}) },
      basis),
    onSuccess: () => {
      setMsg("LLM settings saved.");
      // the reply carries api_key_set / extra_body_set for what was just
      // stored; re-seed so the form shows presence instead of the typed
      // secret, and a second save doesn't resend it
      setSeeded(false);
    },
    onError: (e) => {
      // moved twice: the cache now holds the stored view, and the rows on
      // screen are rebuilt from it, as the sentence says
      if (e instanceof SettingsMovedError) setSeeded(false);
      setMsg(errText(e));
    },
  });
  const patch = (id: string, p: Partial<Backend>) =>
    setBackends((bs) => bs.map((b) =>
      b.id === id ? { ...b, ...p } : b));
  return (
    <Card>
      <H>AI (optional)</H>
      <Text style={s.hintL}>
        Optional — everything core works without AI. Add one or more
        OpenAI-compatible backends
        {hosted
          ? " — public APIs only (OpenAI, OpenRouter, a cloud endpoint "
            + "you run…); a model on your laptop or home network is not "
            + "reachable from this server"
          : " — local (Ollama, LM Studio…, no API key needed) or "
            + "cloud — and pick which one handles each task"}
        .{" "}
        <Text style={{ color: C.accent }}
              onPress={() => router.push(
                "/help?topic=assistant" as never)}>
          How this works</Text>
      </Text>
      {bundled && (
        <>
          <Text style={{ color: C.text, fontSize: 13, marginTop: 6,
                         fontWeight: "700" }}>
            Bundled Ollama{" "}
            <Text style={s.hintL2}>
              {bundledModel || "(no model)"} · local · built-in ·
              managed by the install
            </Text>
          </Text>
          <Text style={s.hintL2}>
            Vision model — reads receipts and documents when the bundled
            backend handles them. `./oikonome.sh llm vision` pulls
            qwen2.5vl:3b. Empty turns it off.
          </Text>
          <TextInput {...fieldA11y("Vision model (empty = off)")} style={s.input}
                     placeholder="vision model (qwen2.5vl:3b, empty = off)"
                     placeholderTextColor={C.mut} autoCapitalize="none"
                     value={bundledVision}
                     onChangeText={setBundledVision} />
        </>
      )}
      {backends.map((b) => editing === b.id ? (
        <View key={b.id} style={{ borderColor: C.border, borderWidth: 1,
                                  borderRadius: 8, padding: 8,
                                  marginTop: 6, gap: 6 }}>
          <TextInput {...fieldA11y("Backend name")} style={s.input} placeholder="name"
                     placeholderTextColor={C.mut} value={b.name}
                     onChangeText={(v) => patch(b.id, { name: v })} />
          <TextInput {...fieldA11y(`${b.name || "Backend"} URL`)} style={s.input}
                     placeholder={hosted ? "https://api.anthropic.com"
                       : "http://localhost:11434/v1"}
                     placeholderTextColor={C.mut} autoCapitalize="none"
                     value={b.url}
                     onChangeText={(v) => patch(b.id, { url: v })} />
          <TextInput {...fieldA11y(`${b.name || "Backend"} model`)} style={s.input}
                     placeholder={hosted ? "a model id from that provider"
                       : "llama3.1:8b"}
                     placeholderTextColor={C.mut} autoCapitalize="none"
                     value={b.model}
                     onChangeText={(v) => patch(b.id, { model: v })} />
          <Text style={s.hintL2}>
            Vision model (optional) — reads receipt images/PDFs
            {hosted
              ? "; use a vision-capable model from the same API"
              : "; bundled Ollama: `./oikonome.sh llm vision` pulls "
                + "qwen2.5vl:3b"}
          </Text>
          <TextInput {...fieldA11y(`${b.name || "Backend"} vision model`)} style={s.input}
                     placeholder={hosted ? "gpt-4o-mini" : "qwen2.5vl:3b"}
                     placeholderTextColor={C.mut} autoCapitalize="none"
                     value={b.vision_model ?? ""}
                     onChangeText={(v) =>
                       patch(b.id, { vision_model: v })} />
          <TextInput {...fieldA11y(`${b.name || "Backend"} API key`)} style={s.input}
                     placeholder={b.api_key_set
                       ? "•••••••• (one is set — type to replace)"
                       : hosted ? "API key (required for most clouds)"
                       : "API key (optional — cloud only)"}
                     placeholderTextColor={C.mut} secureTextEntry
                     value={b.api_key ?? ""}
                     onChangeText={(v) => patch(b.id, { api_key: v })} />
          {b.api_key_set && (
            <Text style={{ color: C.warn, fontSize: 12 }}
                  onPress={() => patch(b.id, { api_key: "" })}>
              {/* the explicit empty string is the only "clear the
                  stored key" — a blank field means keep */}
              Remove the stored API key
            </Text>
          )}
          <TextInput {...fieldA11y(`${b.name || "Backend"} extra request body`)}
                     style={[s.input, { fontFamily: "monospace",
                       fontSize: 12, minHeight: 52,
                       textAlignVertical: "top" }]}
                     placeholder={b.extra_body_set
                       ? "JSON options set — leave blank to keep them"
                       : ('extra request body (advanced JSON, '
                          + 'merged into every call)')}
                     placeholderTextColor={C.mut} multiline
                     autoCapitalize="none" autoCorrect={false}
                     value={b.extra_body ?? ""}
                     onChangeText={(v) =>
                       patch(b.id, { extra_body: v })} />
          {b.extra_body_set && (
            <Text style={{ color: C.warn, fontSize: 12 }}
                  onPress={() => patch(b.id, { extra_body: null })}>
              {/* explicit null is the only "clear the stored JSON" —
                  a blank field means keep, like the key above */}
              Remove the stored JSON options
            </Text>
          )}
          <View style={{ flexDirection: "row", gap: 8 }}>
            {/* the web's required-field gate: a backend without a URL
                and model is a row that can only fail later */}
            <Pressable accessibilityRole="button" style={[s.btn,
                         (!b.url.trim() || !b.model.trim())
                           && { opacity: 0.4 }]}
                       disabled={!b.url.trim() || !b.model.trim()}
                       onPress={() => setEditing(null)}>
              <Text style={s.btnText}>apply</Text>
            </Pressable>
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                       onPress={() => { setBackends((bs) =>
                         bs.filter((x) => x.id !== b.id));
                         setEditing(null); }}>
              <Text style={[s.btnText, { color: C.bad }]}>remove</Text>
            </Pressable>
          </View>
        </View>
      ) : (
        <View key={b.id} style={{ flexDirection: "row",
                 alignItems: "center", gap: 8,
                 borderTopColor: C.border,
                 borderTopWidth: StyleSheet.hairlineWidth,
                 paddingVertical: 6 }}>
          <View style={{ flex: 1 }}>
            <Text style={{ color: C.text, fontSize: 13,
                           fontWeight: "600" }}>{b.name}</Text>
            <Text style={s.hintL2} numberOfLines={1}>
              {b.model}
              {b.vision_model ? ` · vision ${b.vision_model}` : ""}
              {" · "}
              <Text style={{ color: isLocal(b.url) ? C.good : C.warn }}>
                {isLocal(b.url) ? "local" : "cloud"}
              </Text>
              {" · "}{b.url}
            </Text>
          </View>
          <Text style={{ color: C.accent, fontSize: 12, padding: 4 }}
                onPress={() => setEditing(b.id)}>edit</Text>
        </View>
      ))}
      <Text style={{ color: C.accent, fontSize: 12, marginTop: 6 }}
            onPress={() => {
              const id = Math.random().toString(36).slice(2, 10);
              setBackends((bs) => [...bs,
                { id, name: "", url: "", model: "" }]);
              setEditing(id);
            }}>
        + Add backend
      </Text>
      <Text style={s.hintL2}>
        Free options that work here: Google Gemini, Groq, and
        OpenRouter&apos;s free-routed models. Free tiers generally reserve
        the right to use what you send them to improve their models — and
        what this sends is merchant names from your transactions. Read
        the provider&apos;s data policy first.
        Nothing is saved until you hit Save AI settings.
      </Text>
      {/* the per-household overlay needs no operator setup — it trains
          from the household's own corrections whether or not a shipped
          model file is mounted, so this line renders unconditionally
          (web wording, copied) */}
      <Text style={s.hintL2}>
        Each night this instance also retrains a small per-household
        model from your accumulated category corrections — it
        categorizes new lookalike merchants on this machine, before any
        backend below is consulted, and your data never leaves the
        instance.
      </Text>
      {d?.categorizer_active ? (
        <Text style={s.hintL2}>
          A built-in trained classifier also categorizes merchants on
          this machine, after the per-household model — the backend
          routed to Categorization only handles what both abstain on,
          plus proposal tags and Amazon summaries.
        </Text>
      ) : null}
      <Text style={[s.hintL, { marginTop: 8, color: C.text,
                               fontWeight: "700" }]}>
        What uses what
      </Text>
      {LLM_TASKS.map(([role, label]) => (
        <View key={role} style={{ marginTop: 4 }}>
          <Text style={s.hintL2}>{label}</Text>
          <View style={{ flexDirection: "row", flexWrap: "wrap",
                         gap: 6, marginTop: 2 }}>
            <Pressable accessibilityRole="button" style={[s.chip, !roles[role] && s.chipOn]}
                       onPress={() => setRoles((r) => {
                         const n = { ...r }; delete n[role]; return n;
                       })}>
              <Text style={{ color: !roles[role] ? C.text : C.mut,
                             fontSize: 11 }}>
                default{effective[role]
                  ? ` (${effective[role]!.model
                       || effective[role]!.url})` : " (off)"}
              </Text>
            </Pressable>
            {bundled && (
              <Pressable accessibilityRole="button" style={[s.chip,
                           roles[role] === "bundled" && s.chipOn]}
                         onPress={() => setRoles((r) =>
                           ({ ...r, [role]: "bundled" }))}>
                <Text style={{ color: roles[role] === "bundled"
                                 ? C.text : C.mut, fontSize: 11 }}>
                  Bundled Ollama
                </Text>
              </Pressable>
            )}
            {backends.map((b) => (
              <Pressable accessibilityRole="button" key={b.id}
                         style={[s.chip, roles[role] === b.id && s.chipOn]}
                         onPress={() => setRoles((r) =>
                           ({ ...r, [role]: b.id }))}>
                <Text style={{ color: roles[role] === b.id
                                 ? C.text : C.mut, fontSize: 11 }}>
                  {b.name || "backend"}
                </Text>
              </Pressable>
            ))}
          </View>
        </View>
      ))}
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8,
                     marginTop: 8 }}>
        <Text style={{ color: C.text, fontSize: 12, flex: 1,
                       lineHeight: 17 }}>
          Allow sensitive documents to be sent to my remote model{" "}
          <Text style={s.hintL2}>
            — off by default. W-2/1040 imports send an image of the whole
            document, including your Social Security number; a photographed
            check sends its face, including the full routing and account
            number.
          </Text>
        </Text>
        <Switch value={taxOk}
                accessibilityLabel="Allow sensitive documents to be sent to my remote model"
                onValueChange={setTaxOk}
                trackColor={{ true: C.accent, false: C.hover }}
                thumbColor={C.text} />
      </View>
      {msg ? (
        <Note bad={!(msg.includes("saved"))} style={{ color: msg.includes("saved") ? C.good : C.bad,
                       fontSize: 12, marginTop: 4 }}
              onPress={() => setMsg(null)}>{msg}</Note>
      ) : null}
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 8 },
                   (save.isPending || editing !== null || !!waits)
                     && { opacity: 0.5 }, offlineGrey(offline)]}
                 disabled={save.isPending || editing !== null || !!waits || offline}
                 onPress={() => save.mutate()}>
        <Text style={s.btnText}>
          {save.isPending ? "saving…" : "Save AI settings"}
        </Text>
      </Pressable>
      <OfflineNote />
      {waits && <Text style={s.hintL}>{waits}</Text>}
    </Card>
  );
}

// passphrase-sealed .oikx credentials bundle — move to a fresh
// environment with banks/email/LLM still wired
function ConnectionsBackupCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  // the bundle's own passphrases — secrets being SET, not re-auth; the
  // account proof is the app-wide sheet
  const [pass, setPass] = useState("");
  const [confirm, setConfirm] = useState("");
  const [importPass, setImportPass] = useState("");
  const [file, setFile] = useState<PickedFile | null>(null);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(
    null);
  const fail = (e: unknown) => setMsg({ text: stepUpMsg(e), bad: true });
  const exp = useMutation({
    mutationFn: () => client!.connectionsExport(pass),
    onSuccess: () => {
      setPass(""); setConfirm("");
      setMsg({ text: "Bundle downloaded. Keep it and its passphrase "
                     + "safe." });
    },
    onError: fail,
  });
  const imp = useMutation({
    mutationFn: () => client!.connectionsImport(file!, importPass),
    onSuccess: (r) => {
      setFile(null); setImportPass("");
      // a key or password whose address the bundle moved was not kept
      const dropped = droppedCredentialsNote(r.credentials_dropped);
      setMsg({ text: `Imported ${r.items} bank link${
        r.items === 1 ? "" : "s"}; config restored: ${
        r.config.join(", ") || "none"}. Run a sync to pull accounts.`
        + (dropped ? ` ${dropped}` : "") });
      // the bundle restores provider config and bank links — refresh
      // what it touches instead of refetching every query in the app
      qc.invalidateQueries({ queryKey: ["settings"] });
      qc.invalidateQueries({ queryKey: ["connections"] });
      qc.invalidateQueries({ queryKey: ["accounts"] });
      // the restored config can carry AI routes
      invalidateAiRoute(qc);
    },
    onError: fail,
  });
  const canExport = pass.length >= 8 && pass === confirm;
  // this door hands over every credential the instance holds, so the
  // server wants fresh proof — a native confirm sits in front of it
  const askExport = () => Alert.alert("Download the connections bundle?",
    "Every provider key and bank link, sealed with your passphrase. "
    + "You'll confirm it's you first.",
    [{ text: "Download", onPress: () => exp.mutate() },
     { text: "Cancel", style: "cancel" }]);
  return (
    <Card>
      <H>Move to a fresh environment</H>
      <Text style={s.hintL}>
        A passphrase-sealed bundle of your instance credentials —
        Plaid/MX provider keys, the LLM endpoint + key, SMTP mail
        settings, and every live bank link.
      </Text>
      <Text style={[s.hintL, { marginTop: 8, color: C.text,
                               fontWeight: "700" }]}>Export</Text>
      <TextInput {...fieldA11y("Export passphrase (8+ chars — needed on the other side)")}
                 style={s.input}
                 placeholder="passphrase (8+ chars — needed on the other side)"
                 placeholderTextColor={C.mut} secureTextEntry
                 value={pass} onChangeText={setPass} />
      <TextInput {...fieldA11y("Confirm export passphrase")}
                 style={s.input} placeholder="confirm passphrase"
                 placeholderTextColor={C.mut} secureTextEntry
                 value={confirm} onChangeText={setConfirm} />
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   (!canExport || exp.isPending) && { opacity: 0.5 }]}
                 disabled={!canExport || exp.isPending}
                 onPress={askExport}>
        <Text style={s.btnText}>
          {exp.isPending ? "sealing…" : "Download connections bundle"}
        </Text>
      </Pressable>
      <Text style={[s.hintL, { marginTop: 8, color: C.text,
                               fontWeight: "700" }]}>Import</Text>
      <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                   { alignSelf: "flex-start", marginTop: 4 }]}
                 onPress={async () => {
                   const r0 = await DocumentPicker.getDocumentAsync(
                     { copyToCacheDirectory: true });
                   if (!r0.canceled && r0.assets[0])
                     setFile({ uri: r0.assets[0].uri,
                               name: r0.assets[0].name });
                 }}>
        <Text style={[s.btnText, { color: C.mut }]}>
          {file ? file.name : "choose bundle file (.oikx)"}
        </Text>
      </Pressable>
      <TextInput {...fieldA11y("Import passphrase")} style={s.input} placeholder="passphrase"
                 placeholderTextColor={C.mut} secureTextEntry
                 value={importPass} onChangeText={setImportPass} />
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   (!file || !importPass || imp.isPending)
                     && { opacity: 0.5 }]}
                 disabled={!file || !importPass || imp.isPending}
                 onPress={() => imp.mutate()}>
        <Text style={s.btnText}>
          {imp.isPending ? "importing…" : "Import connections"}
        </Text>
      </Pressable>
      {msg && (
        <Note bad={msg.bad} style={{ color: msg.bad ? C.bad : C.good, fontSize: 12,
                       marginTop: 6 }}
              onPress={() => setMsg(null)}>{msg.text}</Note>
      )}
    </Card>
  );
}

// re-enter the guided walkthroughs
function WizardsCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  const router = useRouter();
  // "continue" only means something while a step is left: a finished
  // wizard resumes on its last step and has nothing to continue
  const ob = useQuery({ queryKey: ["onboarding"],
    queryFn: () => client!.onboarding(), enabled: !!client });
  return (
    <Card>
      {/* the web card's name and order: Guided setup, with its
          nothing-is-deleted promise up front */}
      <H>Guided setup</H>
      <Text style={s.hintL}>
        Walkthroughs you can re-run any time — nothing is deleted, and
        you can skip out at any step.
      </Text>
      {/* the server's test, as on the web */}
      {ob.data && !ob.data.setup_complete && (
        <Text style={{ color: C.accent, fontSize: 13, paddingVertical: 4 }}
              onPress={() => router.push("/welcome" as never)}>
          Finish setup — continue where you left off ›
        </Text>
      )}
      <Text style={{ color: C.accent, fontSize: 13, paddingVertical: 4 }}
            onPress={() => Alert.alert("Onboarding wizard",
              "The setup checklist returns to Today until its steps "
              + "are done again. Nothing is deleted.",
              [{ text: "Restart",
                 onPress: () => saveSettings(qc, client!, {
                   wizard_done: false,
                   wizard_steps: wizardRestartMarks() })
                   .then(() => qc.invalidateQueries(
                     { queryKey: ["onboarding"] }))
                   .catch((e) =>
                     Alert.alert("Couldn't restart", errText(e))) },
               { text: "Cancel", style: "cancel" }])}>
        Onboarding wizard — restart the Today checklist ›
      </Text>
      <Text style={{ color: C.accent, fontSize: 13, paddingVertical: 4 }}
            onPress={() => router.push("/business-wizard" as never)}>
        Business wizard ›
      </Text>
      <Text style={{ color: C.accent, fontSize: 13, paddingVertical: 4 }}
            onPress={() =>
              router.push("/retire?wizard=1" as never)}>
        Retirement wizard ›
      </Text>
    </Card>
  );
}

// instance feedback on/off (self-host owner)
function EnrichCard() {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  // the web's "Describe imported history with Plaid" card — billed per
  // row, so a button and a monthly cap, never automatic
  const { client } = useSession();
  const viewer = useViewer();
  // Enrich is billed per row and the server takes it from the OWNER
  // only — a member's button would 403, as the web's owner gate knows
  const owner = useOwner();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["enrich-status"],
    queryFn: () => client!.enrichStatus(), enabled: !!client && owner,
    staleTime: 5 * 60_000 });
  const [last, setLast] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: () => client!.enrichRun(100),
    onSuccess: (r) => {
      setLast(r.error === "already running" ? "An Enrich run is already in progress."
        : r.error ? `Plaid said: ${r.error}`
        : r.cap_hit ? "This month's cap is used up."
        : `Sent ${r.sent}, described ${r.enriched}.`);
      qc.invalidateQueries({ queryKey: ["enrich-status"] });
      // the ledger only changed if a row actually got described
      if (r.enriched > 0)
        qc.invalidateQueries({ queryKey: ["transactions"], refetchType: "none" });
    },
    onError: (e) => setLast(errText(e)),
  });
  const d = q.data;
  // the cap is the only thing on this card that is a setting rather than an
  // action; null draft = untouched, so the box follows the server until the
  // moment someone types in it (the web's EnrichCard, same rule)
  const [capDraft, setCapDraft] = useState<string | null>(null);
  const capValue = capDraft ?? (d ? String(d.cap) : "");
  const capNum = Number.parseInt(capValue, 10);
  const capOk = Number.isFinite(capNum) && capNum >= 0
    && !!d && capNum !== d.cap;
  const saveCap = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: () => saveSettings(qc, client!, { plaid_enrich_cap: capNum }),
    onSuccess: (v) => {
      // the draft falls back to the cached cap the moment it clears, so
      // the cache must already hold the new one or the box snaps back —
      // the cap the server STORED, which it clamps to the instance's
      // ceiling; the refetch then brings the rest of the card along
      const cap = storedEnrichCap(v, capNum);
      qc.setQueryData<typeof d>(["enrich-status"], (o) => o && {
        ...o, cap,
        remaining: o.awaits_confirm ? 0 : Math.max(0, cap - o.used) });
      qc.invalidateQueries({ queryKey: ["enrich-status"] });
      setCapDraft(null); setLast("Monthly cap saved.");
    },
    onError: (e) => setLast(errText(e)),
  });
  if (!owner) return null;   // the run and its numbers are the owner's
  return (
    <Card>
      <Text style={{ color: C.text, fontSize: 14, fontWeight: "600" }}>
        Describe imported history with Plaid
      </Text>
      <Text style={{ color: C.mut, fontSize: 12, marginTop: 2 }}>
        Rows from files and other providers get Plaid's merchant, logo,
        location and category — billed per row, so only on request, newest
        first, inside a monthly cap.
      </Text>
      {d ? (
        <Text style={{ color: C.mut, fontSize: 12, marginTop: 6 }}>
          {d.candidates} still undescribed · {d.used} of {d.cap} used this month
          {!d.plaid_configured ? " · Plaid is not configured" : ""}
          {d.awaits_confirm ? " · confirm your email address to start" : ""}
        </Text>
      ) : null}
      {!viewer && (
        <Pressable accessibilityRole="button" style={{ backgroundColor: C.btn, borderRadius: 8,
                            paddingHorizontal: 14, paddingVertical: 8,
                            alignSelf: "flex-start", marginTop: 8,
                            opacity: (!d || !d.plaid_configured || d.candidates === 0
                                      || d.remaining === 0 || run.isPending) ? 0.5 : 1 }}
                   disabled={!d || !d.plaid_configured || d.candidates === 0
                             || d.remaining === 0 || run.isPending}
                   onPress={() => run.mutate()}>
          <Text style={{ color: C.text, fontWeight: "600" }}>
            {run.isPending ? "Sending…" : "Describe the next 100 rows"}
          </Text>
        </Pressable>
      )}
      {!viewer && (
        <View style={{ flexDirection: "row", alignItems: "center", gap: 8,
                       marginTop: 8 }}>
          <Text style={{ color: C.mut, fontSize: 12 }}>
            Monthly cap (rows)
          </Text>
          <TextInput {...fieldA11y("Monthly cap (rows)")}
                     style={[s.input, { marginTop: 0, minWidth: 88 }]}
                     keyboardType="number-pad"
                     value={capValue}
                     onChangeText={setCapDraft}
                     placeholderTextColor={C.mut} />
          <Pressable accessibilityRole="button" style={[{ backgroundColor: C.btn, borderRadius: 8,
                              paddingHorizontal: 12, paddingVertical: 6,
                              opacity: !capOk || saveCap.isPending ? 0.5 : 1 }, offlineGrey(offline)]}
                     disabled={!capOk || saveCap.isPending || offline}
                     onPress={() => saveCap.mutate()}>
            <Text style={{ color: C.text, fontSize: 13, fontWeight: "600" }}>
              {saveCap.isPending ? "saving…" : "Save"}
            </Text>
          </Pressable>
          <OfflineNote />
        </View>
      )}
      {last ? <Text style={{ color: C.mut, fontSize: 12, marginTop: 6 }}>{last}</Text> : null}
    </Card>
  );
}


function InvestmentFeesCard() {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  // the web's "Investment fees & basis" card: the Net Worth page's fee
  // estimate for robo-advisors (no fee rows in their exports, so a stated
  // rate is the only honest number) and money-in anchors where the feed's
  // cost basis is near zero for shares transferred in. Same keys, same
  // labels, same validation (settings-pure.investBody). Owner-only, as the
  // server is: it refuses these keys from a member's save.
  const { client } = useSession();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  // null = untouched, so the rows follow the server until someone edits;
  // from the first edit the draft keeps the view it started from, so Save
  // can tell which sections were edited. `seen` is the stored sections
  // that view held, which Save sends as the base so a section another
  // device changed since is refused, not lost.
  const [draft, setDraft] = useState<{ base: InvestForm; form: InvestForm;
                                       seen: InvestSeen } | null>(null);
  const form = draft?.form ?? investFormOf(q.data);
  const [note, setNote] = useState<{ text: string; bad?: boolean } | null>(
    null);
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      saveSettings(qc, client!, body),
    scope: SETTINGS_SAVES,
    onSuccess: () => {
      // saveSettings seeded ["settings"], so dropping the draft shows what
      // the server stored; the reports reading these keys are what moved
      setDraft(null);
      setNote({ text: "Saved — the Net Worth page now uses these." });
      qc.invalidateQueries({ queryKey: ["report"] });
    },
    onError: (e) => {
      // another device changed a section this phone edited: drop the
      // draft so the rows follow the server again, and fetch the current
      // ones for the person to redo the change on
      if (e instanceof ApiError && e.status === INVEST_STALE_STATUS) {
        setDraft(null);
        qc.invalidateQueries({ queryKey: ["settings"] });
      }
      setNote({ text: errText(e), bad: true });
    },
  });
  const edit = (f: (o: InvestForm) => InvestForm) => setDraft((d) => ({
    base: d?.base ?? investFormOf(q.data),
    seen: d?.seen ?? investSeenOf(q.data),
    form: f(d?.form ?? investFormOf(q.data)) }));
  const setFee = (i: number, p: Partial<FeeRow>) => edit((o) => ({
    ...o, fees: o.fees.map((r, j) => j === i ? { ...r, ...p } : r) }));
  const setBasis = (i: number, p: Partial<BasisRow>) => edit((o) => ({
    ...o, basis: o.basis.map((r, j) => j === i ? { ...r, ...p } : r) }));
  const submit = () => {
    // only the sections edited since the form opened: each one replaces
    // its stored key whole, so an untouched one would put back this
    // phone's copy over anything saved elsewhere since
    const r = investChanges(draft?.base ?? form, form,
                            draft?.seen ?? investSeenOf(q.data));
    if (!r.ok) { setNote({ text: r.error, bad: true }); return; }
    if (!Object.keys(r.body).length) {
      setDraft(null);
      setNote({ text: "Nothing to save — no changes." });
      return;
    }
    setNote(null);
    save.mutate(r.body);
  };
  const sub = { color: C.mut, fontSize: 12, marginTop: 2 } as const;
  const h3 = { color: C.text, fontSize: 13, fontWeight: "600" as const,
               marginTop: 12 };
  const row = { flexDirection: "row" as const, alignItems: "center" as const,
                gap: 8, marginTop: 6 };
  return (
    <Card>
      <Text style={{ color: C.text, fontSize: 14, fontWeight: "600" }}>
        Investment fees &amp; basis
      </Text>
      <Text style={sub}>
        Used by the Net Worth page. Robo-advisors take their fee out of the
        balance without a fee row, so name the institution and its yearly
        rate and the fee is estimated from the managed balance.
      </Text>
      {/* until the stored settings are here the form would be blank, and
          saving a blank form clears what the household typed in */}
      {!q.data ? (
        q.isError ? (
          <View style={row}>
            <Text style={[sub, { color: C.bad }]}>
              Couldn&apos;t load these settings.
            </Text>
            <Pressable accessibilityRole="button" onPress={() => q.refetch()}>
              <Text style={{ color: C.mut, fontSize: 12 }}>retry</Text>
            </Pressable>
          </View>
        ) : (
          <Text style={[sub, { marginTop: 8 }]}>Loading…</Text>
        )
      ) : (<>
      <Text style={h3}>Advisory fees</Text>
      {form.fees.map((r, i) => (
        <View key={i} style={row}>
          <TextInput {...fieldA11y("Institution name contains")}
                     style={[s.input, { marginTop: 0, flex: 1 }]}
                     placeholder="Institution name contains"
                     placeholderTextColor={C.mut} autoCapitalize="none"
                     value={r.inst}
                     onChangeText={(t) => setFee(i, { inst: t })} />
          <TextInput style={[s.input, { marginTop: 0, width: 72 }]}
                     placeholder="0.25" placeholderTextColor={C.mut}
                     keyboardType="decimal-pad" value={r.pct}
                     accessibilityLabel="Yearly fee %"
                     onChangeText={(t) => setFee(i, { pct: t })} />
          <Text style={sub}>%</Text>
          <Pressable accessibilityRole="button" onPress={() => edit((o) => ({
                       ...o, fees: o.fees.filter((_r, j) => j !== i) }))}>
            <Text style={{ color: C.mut, fontSize: 12 }}>remove</Text>
          </Pressable>
        </View>
      ))}
      <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet, { alignSelf: "flex-start",
                                              marginTop: 6 }]}
                 onPress={() => edit((o) => ({
                   ...o, fees: [...o.fees, { inst: "", pct: "" }] }))}>
        <Text style={s.btnText}>+ Add institution</Text>
      </Pressable>
      <Text style={[sub, { marginTop: 10 }]}>
        Fee-free accounts (last characters, comma-separated)
      </Text>
      {/* a plain keyboard: some banks' masks carry letters, and a
          number pad cannot type them */}
      <TextInput {...fieldA11y("Fee-free accounts (last characters, comma-separated)")}
                 style={s.input} placeholder="1234, 5678"
                 placeholderTextColor={C.mut} keyboardType="default"
                 autoCapitalize="characters" autoCorrect={false}
                 value={form.exempt}
                 onChangeText={(t) => edit((o) => ({ ...o, exempt: t }))} />
      <Text style={sub}>
        Self-directed accounts at those institutions that pay no advisory
        fee.
      </Text>
      <Text style={h3}>Money-in overrides</Text>
      <Text style={sub}>
        Where the feed&apos;s cost basis is wrong — shares transferred in
        arrive with almost none — state the dollars actually put into the
        account.
      </Text>
      {form.basis.map((r, i) => (
        <View key={i} style={row}>
          <TextInput {...fieldA11y("Account last characters")}
                     style={[s.input, { marginTop: 0, width: 110 }]}
                     placeholder="Account last characters"
                     placeholderTextColor={C.mut} keyboardType="default"
                     autoCapitalize="characters" autoCorrect={false}
                     value={r.mask}
                     onChangeText={(t) => setBasis(i, { mask: t })} />
          <Text style={sub}>Money in $</Text>
          <TextInput {...fieldA11y("Money in $")} style={[s.input, { marginTop: 0, flex: 1 }]}
                     placeholder="0" placeholderTextColor={C.mut}
                     keyboardType="decimal-pad" value={r.amount}
                     onChangeText={(t) => setBasis(i, { amount: t })} />
          <Pressable accessibilityRole="button" onPress={() => edit((o) => ({
                       ...o, basis: o.basis.filter((_r, j) => j !== i) }))}>
            <Text style={{ color: C.mut, fontSize: 12 }}>remove</Text>
          </Pressable>
        </View>
      ))}
      <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet, { alignSelf: "flex-start",
                                              marginTop: 6 }]}
                 onPress={() => edit((o) => ({
                   ...o, basis: [...o.basis, { mask: "", amount: "" }] }))}>
        <Text style={s.btnText}>+ Add account</Text>
      </Pressable>
      <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start", marginTop: 12,
                                  opacity: save.isPending ? 0.5 : 1 }, offlineGrey(offline)]}
                 disabled={save.isPending || offline} onPress={submit}>
        <Text style={s.btnText}>{save.isPending ? "saving…" : "Save"}</Text>
      </Pressable>
      <OfflineNote />
      </>)}
      {note ? (
        <Note bad={!!note.bad} style={[sub, { marginTop: 6 },
                      note.bad ? { color: C.bad } : null]}>{note.text}</Note>
      ) : null}
    </Card>
  );
}

// A Switch bound to cached settings has to move the moment it is tapped,
// and each save writes the whole stored view back. Two quick taps (or two
// switches) could answer out of order, and the older reply would put back
// a value already changed — on screen, or on the server when the second
// POST overtook the first. So the saves go out one at a time in the same
// queue as the email switches and schedule, and every tap not yet answered
// is drawn over whatever the cache holds, as the email grid does. Once the
// key has nothing left in flight, `settled` hears the stored value. Covers:
// Plaid's recurring cross-check, merchant logos, feedback enabled.
function useSettingToggle(key: string,
                          settled?: (on: boolean) => void) {
  const { client } = useSession();
  const qc = useQueryClient();
  const pending = useRef<{ id: number; on: boolean }[]>([]);
  const [, redraw] = useState(0);
  const nextId = useRef(0);
  const save = useMutation({
    mutationFn: (v: boolean) => saveSettings(qc, client!, { [key]: v }),
    scope: SETTINGS_SAVES,
    onMutate: (v) => {
      const id = ++nextId.current;
      pending.current = [...pending.current, { id, on: v }];
      redraw((n) => n + 1);
      return { id };
    },
    onError: (e) => {
      qc.invalidateQueries({ queryKey: ["settings"] });
      Alert.alert("Couldn't save", errText(e));
    },
    onSettled: (_r, _e, _v, ctx) => {
      pending.current = pending.current.filter((x) => x.id !== ctx?.id);
      redraw((n) => n + 1);
      if (settled && !pending.current.length) {
        const stored = (qc.getQueryData<SettingsView>(["settings"]) as
          Record<string, unknown> | undefined)?.[key];
        settled(stored !== false);
      }
    },
  });
  return {
    /** what the switch shows: the newest unanswered tap, else the cache */
    on: (cached: unknown): boolean => {
      const mine = pending.current[pending.current.length - 1];
      return mine ? mine.on : cached !== false;
    },
    set: (v: boolean) => save.mutate(v),
  };
}

function PlaidRecurringCard() {
  // the web's "Cross-check bills against Plaid's recurring streams" box
  const { client } = useSession();
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const toggle = useSettingToggle("plaid_recurring");
  const on = toggle.on((settings.data as Record<string, unknown> | undefined)
    ?.plaid_recurring);
  return (
    <Card>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 10 }}>
        <View style={{ flex: 1 }}>
          <Text style={{ color: C.text, fontSize: 14 }}>
            Cross-check bills against Plaid's recurring streams
          </Text>
          <Text style={{ color: C.mut, fontSize: 12 }}>
            Plaid's own recurring detection, offered nightly as bill
            proposals beside ours — never applied without you
          </Text>
        </View>
        <Switch value={on}
                accessibilityLabel="Cross-check bills against Plaid's recurring streams"
                onValueChange={(v) => toggle.set(v)}
                trackColor={{ true: C.accent, false: C.hover }}
                thumbColor={C.text} />
      </View>
    </Card>
  );
}


function LogosToggleCard() {
  // the web's "Show merchant logos" checkbox (Settings → Merchants)
  const { client } = useSession();
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const qc = useQueryClient();
  // every avatar reads the flag from ["me"], so that copy flips too: on
  // the tap, and to the stored value once the saves are answered
  const toggle = useSettingToggle("merchant_logos", (stored) =>
    patchQuery<Me>(qc, ["me"], { merchant_logos: stored }));
  const on = toggle.on((settings.data as Record<string, unknown> | undefined)
    ?.merchant_logos);
  return (
    <Card>
      <View style={{ flexDirection: "row", alignItems: "center",
                     gap: 10 }}>
        <View style={{ flex: 1 }}>
          <Text style={{ color: C.text, fontSize: 14 }}>
            Show merchant logos
          </Text>
          <Text style={{ color: C.mut, fontSize: 12 }}>
            on the ledger, merchants, spending and accounts; off for a
            plainer look (the daily email never carries images)
          </Text>
        </View>
        <Switch value={on}
                accessibilityLabel="Show merchant logos"
                onValueChange={(v) => {
                  patchQuery<Me>(qc, ["me"], { merchant_logos: v });
                  toggle.set(v);
                }}
                trackColor={{ true: C.accent, false: C.hover }}
                thumbColor={C.text} />
      </View>
    </Card>
  );
}


function FeedbackToggleCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  // the Feedback screen asks /api/testing, not settings
  const toggle = useSettingToggle("feedback_enabled", () =>
    qc.invalidateQueries({ queryKey: ["testing"] }));
  const on = toggle.on((settings.data as Record<string, unknown> | undefined)
    ?.feedback_enabled);
  return (
    <Card>
      <View style={{ flexDirection: "row", alignItems: "center",
                     gap: 10 }}>
        <Text style={{ color: C.text, fontSize: 14, flex: 1 }}>
          Feedback &amp; bug reports enabled on this instance
        </Text>
        <Switch value={on}
                accessibilityLabel="Feedback and bug reports enabled on this instance"
                onValueChange={(v) => toggle.set(v)}
                trackColor={{ true: C.accent, false: C.hover }}
                thumbColor={C.text} />
      </View>
    </Card>
  );
}

// the shared download button lives in components/; other screens still
// import it through here, so keep the old path working
export { DownloadButton } from "../components/download-button";

// ---- theme — resolved at bundle load, so a change applies on the
// next launch (every screen's styles capture the palette at import) ----
function MyEmailCard() {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
                        enabled: !!client });
  // who the worker actually mails: the saved list and each address's
  // invitation, and whether this server can send invitations at all
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const notify = useQuery({ queryKey: ["notify"],
    queryFn: () => client!.notifyStatus(), enabled: !!client });
  const d = me.data?.daily_email;
  const [err, setErr] = useState<string | null>(null);
  const set = useMutation({
    mutationFn: (muted: boolean) => client!.meEmail(muted),
    onSuccess: (r, muted) => {
      setErr(null);
      // the label reads me.daily_email.muted — the reply carries it, so
      // the button flips now rather than after a refetch (the mute door
      // answers `muted`, the kind door `prefs`: one shape covers both)
      qc.setQueryData<Me>(["me"], (o) => o?.daily_email && {
        ...o, daily_email: { ...o.daily_email, muted: r.muted ?? muted } });
    },
    onError: (e) => setErr(errText(e)),
  });
  // one kind on or off for my own inbox (the web's row of boxes); the
  // switch moves on the tap and the reply (my whole row) settles it
  const pref = useMutation({
    mutationFn: (v: { kind: string; on: boolean }) =>
      client!.meEmailPref(v.kind, v.on),
    onMutate: (v) => qc.setQueryData<Me>(["me"], (o) => o?.daily_email && {
      ...o, daily_email: { ...o.daily_email,
        prefs: { ...o.daily_email.prefs, [v.kind]: v.on } } }),
    onSuccess: (r) => {
      setErr(null);
      qc.setQueryData<Me>(["me"], (o) => o?.daily_email && {
        ...o, daily_email: { ...o.daily_email,
                             prefs: r.prefs ?? o.daily_email.prefs } });
    },
    onError: (e) => {
      setErr(errText(e));
      qc.invalidateQueries({ queryKey: ["me"] });
    },
  });
  if (!d) return null;
  const hourLabel = (h: number) =>
    h === 0 ? "12am" : h < 12 ? `${h}am` : h === 12 ? "12pm" : `${h - 12}pm`;
  const sv = settings.data as Record<string, unknown> | undefined;
  const line = myDailyLine({
    me: me.data?.email ?? "", on: d.on, muted: d.muted, prefs: d.prefs,
    verified: me.data?.verified, hosted: me.data?.hosted,
    recipients: sv?.email_recipients as string[] | null | undefined,
    listConfigured: sv?.email_list_configured as boolean | undefined,
    onList: sv?.email_on_list as boolean | undefined,
    status: sv?.email_recipient_status as
      Parameters<typeof myDailyLine>[0]["status"],
    needBaseUrl: notify.data?.invites_need_base_url });
  return (
    <Card>
      <H>Daily email</H>
      <Text style={s.hintL}>
        The household's verdict email goes out at {hourLabel(d.hour)} as{" "}
        {d.summary ? "the verdict-only card" : "the full report"} —
        whether it reaches your inbox is yours:
      </Text>
      {!d.on && (
        <Text style={s.hintL}>The owner has the daily email turned off for
          the household right now.</Text>
      )}
      <Text style={[s.hintL, { color: C.text, marginTop: 6 }]}>
        {line.text}
      </Text>
      {/* a mute stops every kind of household mail, not just the daily
          one, so lifting it must stay reachable while the daily is off */}
      {(d.on || d.muted) && (
        <Pressable accessibilityRole="button"
                   style={[s.testBtn, set.isPending && { opacity: 0.5 }, offlineGrey(offline)]}
                   disabled={set.isPending || offline}
                   onPress={() => set.mutate(!d.muted)}>
          <Text style={{ color: C.text, fontWeight: "600" }}>
            {d.muted ? "Unmute me" : "Turn off for me"}
          </Text>
        </Pressable>
      )}
      <OfflineNote />
      {d.muted && (
        <Text style={s.hintL}>Unmute to choose which emails you get.</Text>
      )}
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6,
                     marginTop: 8, opacity: d.muted ? 0.6 : 1 }}>
        {EMAIL_KINDS.map((k) => {
          // a kind the household does not send reads as off; the choice
          // returns when the owner turns it on
          const off = kindOffNote(k, d.cadences);
          const on = !d.muted && !off && prefOn(d.prefs, k);
          return (
            <Pressable key={k} disabled={d.muted || pref.isPending || !!off}
              accessibilityRole="checkbox"
              accessibilityLabel={`${EMAIL_KIND_LABEL[k]} email`}
              accessibilityState={{ checked: on, disabled: d.muted || !!off }}
              style={[s.chip, on && s.chipOn, off ? { opacity: 0.5 } : null]}
              onPress={() => pref.mutate({ kind: k, on: !on })}>
              <Text style={{ color: on ? C.text : C.mut, fontSize: 12 }}>
                {on ? "☑" : "☐"} {EMAIL_KIND_LABEL[k]}
                {off ? (k === "daily" ? " · email off" : " · report off") : ""}
              </Text>
            </Pressable>
          );
        })}
      </View>
      {err && <Note bad style={[s.hint, { color: C.warn }]}>{err}</Note>}
    </Card>
  );
}

/** A household member's own push switch — the web's MyPushCard: the
 *  household's push notices (daily verdict, alerts, reports) stop reaching
 *  THIS person's phones and browsers; the phone stays registered and
 *  notices about their own login still arrive. POST /api/me/push, a door
 *  every role holds; the owner's roster reads the same switch. */
function MyPushCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
                        enabled: !!client });
  const [err, setErr] = useState<string | null>(null);
  const set = useMutation({
    mutationFn: (muted: boolean) => client!.mePush(muted),
    onSuccess: (r) => {
      setErr(null);
      qc.setQueryData<Me>(["me"], (o) => o && { ...o, push_muted: r.muted });
      qc.invalidateQueries({ queryKey: ["members"] });
    },
    onError: (e) => setErr(errText(e)),
  });
  // older servers carry no switch; say nothing about one then
  if (!me.data || me.data.push_muted === undefined) return null;
  const muted = !!me.data.push_muted;
  return (
    <Card>
      <H>Push</H>
      <Text style={s.hintL}>
        Whether the household's push notices — the daily verdict, alerts,
        reports — reach your phones and browsers is yours. Notices about
        your own login, household security warnings and your own test push
        always arrive.{" "}
        <Text style={{ color: C.accent }}
              onPress={() => router.push(
                "/help?topic=security" as never)}>
          How this works</Text>
      </Text>
      <View style={{ flexDirection: "row", alignItems: "center",
                     justifyContent: "space-between", marginTop: 8 }}>
        <Text style={{ color: C.text, fontSize: 14, flex: 1 }}>
          {muted ? "Household push is off for you"
                 : "You receive household push"}
        </Text>
        <Switch value={!muted} disabled={set.isPending}
                accessibilityLabel="household push notices to my devices"
                onValueChange={(on) => set.mutate(!on)} />
      </View>
      {err && <Note bad style={[s.hint, { color: C.warn }]}>{err}</Note>}
    </Card>
  );
}

function ThemeCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  // two theme taps a moment apart commit in the order they were made
  const saveQueued = useQueuedSettingsSave(qc, client);
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  const [mode, setMode] = useState<ThemeMode>(getThemeMode());
  const [pending, setPending] = useState(themeRestartPending());
  // the web rule: an owner's or member's theme follows the HOUSEHOLD
  // (settings.theme, reconciled across devices); a viewer and the demo
  // keep a per-device choice — their POST would 403
  const persist = themeFollowsHousehold(me.data);
  return (
    <Card>
      <H>Appearance</H>
      <View style={{ flexDirection: "row", gap: 8, marginTop: 4 }}>
        {(["auto", "dark", "light"] as ThemeMode[]).map((m0) => (
          <Pressable accessibilityRole="button" key={m0} style={[s.chip, mode === m0 && s.chipOn]}
                     onPress={() => { setThemeMode(m0); setMode(m0);
                                      setPending(themeRestartPending());
                                      if (persist) {
                                        // the launch-time reconcile reads the
                                        // cached settings: they must carry the
                                        // new theme from the tap, or the next
                                        // launch writes the old one back
                                        patchQuery<SettingsView>(qc,
                                          ["settings"], { theme: m0 });
                                        saveQueued(
                                          { theme: m0 }).catch(() =>
                                          qc.invalidateQueries(
                                            { queryKey: ["settings"] }));
                                      }
                                    }}>
            <Text style={{ color: mode === m0 ? C.text : C.mut,
                           fontSize: 13 }}>
              {m0 === "auto" ? "match system" : m0}
            </Text>
          </Pressable>
        ))}
      </View>
      <Text style={s.hintL}>
        {pending
          ? "Close and reopen the app to apply."
          : "Auto follows the system setting at each launch."}
        {persist ? " Saved for the household, like the web." : ""}
      </Text>
    </Card>
  );
}

// ---- support access (hosted) ----
function SupportAccessCard({ owner }: { owner: boolean }) {
  const { client } = useSession();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["support-access"],
    queryFn: () => client!.supportAccess(), enabled: !!client,
    staleTime: 5 * 60_000 });
  const [hours, setHours] = useState(24);
  const [reason, setReason] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const grant = useMutation({
    mutationFn: () => client!.supportAccessGrant(hours, reason.trim()),
    onSuccess: () => {
      // flip the card now; the server's exact expiry lands on the refetch
      patchQuery(qc, ["support-access"], { granted: true,
        expires_at: new Date(Date.now() + hours * 3600_000).toISOString(),
        reason: reason.trim() || null });
      setReason(""); setMsg(null);
      qc.invalidateQueries({ queryKey: ["support-access"] });
    },
    onError: (e) => setMsg(stepUpMsg(e)),
  });
  const revoke = useMutation({
    mutationFn: () => client!.supportAccessRevoke(),
    onSuccess: () => patchQuery(qc, ["support-access"],
      { granted: false, expires_at: null, reason: null }),
    onError: (e) => setMsg(errText(e)),
  });
  const g = q.data;
  if (!g) return null;
  return (
    <Card>
      <H>Support access</H>
      <Text style={s.hintL}>
        Oikonome support can never see your data unless you grant it. A
        grant is time-boxed, revocable, and every access it allows is
        logged.{" "}
        <Text style={{ color: C.accent }}
              onPress={() => router.push(
                "/help?topic=security" as never)}>
          How this works</Text>
      </Text>
      {g.granted ? (
        <>
          <Text style={{ color: C.good, fontSize: 13, marginTop: 4 }}>
            Support access is on until{" "}
            {g.expires_at ? new Date(g.expires_at).toLocaleString() : "…"}.
            {g.reason ? `  Reason: ${g.reason}` : ""}
          </Text>
          {owner && (
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                         { alignSelf: "flex-start", marginTop: 6 },
                         revoke.isPending && { opacity: 0.5 }]}
                       disabled={revoke.isPending}
                       onPress={() => revoke.mutate()}>
              <Text style={[s.btnText, { color: C.warn }]}>
                {revoke.isPending ? "revoking…" : "revoke now"}
              </Text>
            </Pressable>
          )}
          {msg ? (
            <Note bad style={{ color: C.bad, fontSize: 12 }}
                  onPress={() => setMsg(null)}>{msg}</Note>
          ) : null}
        </>
      ) : !owner ? (
        <Text style={s.hintL}>
          Only the account owner can grant support access.
        </Text>
      ) : (
        <>
          <View style={{ flexDirection: "row", gap: 6, marginTop: 6 }}>
            {([[1, "1 hour"], [24, "24 hours"], [72, "3 days"],
               [168, "7 days"]] as [number, string][]).map(([h, l]) => (
              <Pressable accessibilityRole="button"
                         key={h} style={[s.chip, hours === h && s.chipOn]}
                         onPress={() => setHours(h)}>
                <Text style={{ color: hours === h ? C.text : C.mut,
                               fontSize: 11 }}>{l}</Text>
              </Pressable>
            ))}
          </View>
          <TextInput {...fieldA11y("Reason (optional)", msg)}
                     style={s.input} placeholder="reason (optional)"
                     placeholderTextColor={C.mut}
                     value={reason} onChangeText={setReason} />
          {msg ? (
            <Note bad style={{ color: C.bad, fontSize: 12 }}
                  onPress={() => setMsg(null)}>{msg}</Note>
          ) : null}
          <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start",
                       marginTop: 6 },
                       grant.isPending && { opacity: 0.5 }]}
                     disabled={grant.isPending}
                     onPress={() => grant.mutate()}>
            <Text style={s.btnText}>grant support access</Text>
          </Pressable>
        </>
      )}
    </Card>
  );
}

// ---- script tokens (self-host collectors) ----
// One card, two scopes (the web's shape): Connections renders the push
// half (a collector's credential), Integrations the read half (a scraper's,
// a sensor's, an MCP server's).
function ScriptTokensCard({ scope = "push" }: { scope?: TokenScope }) {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["tokens"],
    queryFn: () => client!.tokens(), enabled: !!client,
    staleTime: 5 * 60_000 });
  const [name, setName] = useState("");
  const [fresh, setFresh] =
    useState<{ name: string; token: string } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const read = scope === "read";
  // a token is a durable grant, so minting/revoking one is elevation-
  // gated — the same sheet the support-access grant raises
  const mint = useMutation({
    mutationFn: () => client!.tokenMint(name.trim(), scope),
    onSuccess: (r) => {
      // the plaintext appears ONLY here — it won't be shown again
      setFresh({ name: r.name, token: r.token });
      setName(""); setMsg(null);
      // show the row now; the refetch only firms up created_at
      qc.setQueryData<typeof q.data>(["tokens"], (o) => o && { ...o,
        tokens: [...o.tokens, { id: r.id, name: r.name,
          created_at: new Date().toISOString(), last_used_at: null,
          revoked_at: null, scope: r.scope ?? scope }] });
      qc.invalidateQueries({ queryKey: ["tokens"] });
    },
    onError: (e) => setMsg(stepUpMsg(e)),
  });
  const mintOnce = useSingleFlight(mint);
  const revoke = useMutation({
    mutationFn: (id: string) => client!.tokenRevoke(id),
    onSuccess: (_r, id) => removeFromList(qc, ["tokens"], "tokens",
      (t: { id: string }) => t.id === id),
    onError: (e) => setMsg(stepUpMsg(e)),
  });
  // an older row carries no scope and was minted when push was the only kind
  const rows = (q.data?.tokens ?? [])
    .filter((t) => !t.revoked_at && (t.scope ?? "push") === scope);
  return (
    <Card>
      <H>{read ? "Integration tokens" : "Script tokens"}</H>
      <Text style={s.hintL}>
        {read
          ? "Read-only credentials for the programs that watch your "
            + "money. A read token can read the integrations "
            + "endpoints — nothing else: it can't import a row, change a "
            + "setting or see a credential."
          : "Credentials for your own collector scripts. A token can push "
            + "data through the import endpoints — nothing else: it can't "
            + "read your ledger or change settings."}
        {" "}
        <Text style={{ color: C.accent }}
              onPress={() => router.push(
                (read ? "/help?topic=integrations"
                      : "/help?topic=community-scripts") as never)}>
          How this works</Text>
      </Text>
      {fresh && (
        <View style={{ backgroundColor: C.bg, borderColor: C.good,
                       borderWidth: 1, borderRadius: 8, padding: 8,
                       marginTop: 6, gap: 4 }}>
          <Text style={s.hintL}>
            {fresh.name} — copy this token now; it won&apos;t be shown
            again:
          </Text>
          <Text style={{ color: C.text, fontFamily: "monospace",
                         fontSize: 12 }} selectable>
            {fresh.token}
          </Text>
          <SecretCopyButtons text={fresh.token} what="token"
                             onDone={() => setFresh(null)} />
        </View>
      )}
      {/* a failed read is not "no tokens": the failed line sits where
          the list would */}
      <StaleLine query={q} />
      {q.data === undefined && q.isError && (
        <FailedLine q={q} what="the tokens" />)}
      {rows.map((t) => (
        <View key={t.id} style={{ flexDirection: "row",
                 alignItems: "center", gap: 8,
                 borderTopColor: C.border,
                 borderTopWidth: StyleSheet.hairlineWidth,
                 paddingVertical: 6 }}>
          <View style={{ flex: 1 }}>
            <Text style={{ color: C.text, fontSize: 13,
                           fontWeight: "600" }}>{t.name}</Text>
            <Text style={s.hintL2}>
              created {mmddyy(localDayOf(t.created_at))} · last used{" "}
              {t.last_used_at ? mmddyy(localDayOf(t.last_used_at)) : "never"}
            </Text>
          </View>
          <Text style={[{ color: C.bad, fontSize: 12, padding: 4 },
                        revoke.isPending && { opacity: 0.5 }]}
                onPress={() => {
                  if (revoke.isPending) return;
                  Alert.alert("Revoke token",
                    `Revoke "${t.name}"? The script using it stops `
                    + "pushing immediately.",
                    [{ text: "Revoke", style: "destructive",
                       onPress: () => revoke.mutate(t.id) },
                     { text: "Cancel", style: "cancel" }]);
                }}>
            {revoke.isPending && revoke.variables === t.id
              ? "revoking…" : "revoke"}
          </Text>
        </View>
      ))}
      <TextInput {...fieldA11y(read ? "What will use it" : "Script name", msg)} style={s.input}
                 placeholder={read ? "what will use it (e.g. grafana)"
                                   : "script name (e.g. my-bank)"}
                 placeholderTextColor={C.mut}
                 autoCapitalize="none" value={name}
                 onChangeText={setName} />
      {msg ? (
        <Note bad style={{ color: C.bad, fontSize: 12 }}
              onPress={() => setMsg(null)}>{msg}</Note>
      ) : null}
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 6 },
                   (!name.trim() || mint.isPending) && { opacity: 0.5 }, offlineGrey(offline)]}
                 disabled={!name.trim() || mint.isPending || offline}
                 onPress={() => mintOnce()}>
        <Text style={s.btnText}>
          {mint.isPending ? "creating…" : "Create token"}
        </Text>
      </Pressable>
      <OfflineNote />
    </Card>
  );
}


// ---- Integrations: webhooks out, the read doors in (the web's cards) ----
const ALL_EVENTS = "*";

function EventChips({ events, value, onChange }: {
  events: WebhookEvent[]; value: string[]; onChange: (v: string[]) => void;
}) {
  const all = value.includes(ALL_EVENTS);
  const toggle = (name: string) => {
    if (name === ALL_EVENTS) return onChange(all ? [] : [ALL_EVENTS]);
    if (all) return;
    onChange(value.includes(name) ? value.filter((v) => v !== name)
                                  : [...value, name]);
  };
  return (
    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6,
                   marginTop: 6 }}>
      {[{ name: ALL_EVENTS, description: "every event" }, ...events]
        .map((ev) => {
          const on = all ? true : value.includes(ev.name);
          return (
            <Pressable accessibilityRole="button" key={ev.name} style={[s.chip, on && s.chipOn,
                         all && ev.name !== ALL_EVENTS && { opacity: 0.5 }]}
                       onPress={() => toggle(ev.name)}>
              <Text style={{ color: on ? C.text : C.mut, fontSize: 12 }}>
                {ev.name === ALL_EVENTS ? "every event" : ev.name}
              </Text>
            </Pressable>
          );
        })}
    </View>
  );
}

function WebhookRow({ hook }: { hook: Webhook }) {
  const { client } = useSession();
  const qc = useQueryClient();
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const patch = (row: Webhook) =>
    qc.setQueryData<{ webhooks: Webhook[]; events: WebhookEvent[] }>(
      ["webhooks"], (o) => o && { ...o,
        webhooks: o.webhooks.map((w) => (w.id === row.id ? row : w)) });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) =>
      client!.webhookUpdate(hook.id, { enabled }),
    onSuccess: (row) => { patch(row); setMsg(null); },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const test = useMutation({
    mutationFn: () => client!.webhookTest(hook.id),
    onSuccess: (r) => {
      setMsg(r.ok ? { text: `Delivered — HTTP ${r.status}.` }
                  : { text: `Not delivered: ${r.error ?? "no answer"}`,
                      bad: true });
      qc.invalidateQueries({ queryKey: ["webhooks"] });
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const remove = useMutation({
    mutationFn: () => client!.webhookDelete(hook.id),
    onSuccess: () => {
      removeFromList(qc, ["webhooks"], "webhooks",
                     (w: { id: string }) => w.id === hook.id);
      qc.invalidateQueries({ queryKey: ["webhooks"] });
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const busy = toggle.isPending || test.isPending || remove.isPending;
  const status = hook.disabled_reason ? "switched off"
    : hook.last_status == null ? "never sent"
    : hook.last_error ? `last: ${hook.last_error.slice(0, 40)}`
    : `last HTTP ${hook.last_status}`;
  return (
    <View style={{ borderTopColor: C.border,
                   borderTopWidth: StyleSheet.hairlineWidth,
                   paddingVertical: 8, gap: 4 }}>
      <View style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>
        <View style={{ flex: 1 }}>
          <Text style={{ color: C.text, fontSize: 13, fontWeight: "600" }}>
            {hook.name || "webhook"}
          </Text>
          <Text style={s.hintL2} numberOfLines={1}>{hook.url}</Text>
        </View>
        <Switch value={hook.enabled} disabled={busy}
                accessibilityLabel={`${hook.name || "webhook"} enabled`}
                onValueChange={(v) => toggle.mutate(v)}
                trackColor={{ true: C.accent, false: C.hover }}
                thumbColor={C.text} />
      </View>
      <Text style={s.hintL2}>
        {hook.events.includes(ALL_EVENTS) ? "every event"
          : hook.events.join(" · ")}
        {" · "}{status}
        {hook.last_attempt_at ? ` · ${mmddyy(hook.last_attempt_at)}` : ""}
      </Text>
      {hook.disabled_reason ? (
        <Text style={{ color: C.bad, fontSize: 12 }}>
          {hook.disabled_reason} — fix the receiver, then switch it back on.
        </Text>
      ) : null}
      {msg ? (
        <Note bad={msg.bad} style={{ color: msg.bad ? C.bad : C.good, fontSize: 12 }}
              onPress={() => setMsg(null)}>{msg.text}</Note>
      ) : null}
      <View style={{ flexDirection: "row", gap: 8, marginTop: 2 }}>
        <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet, busy && { opacity: 0.5 }]}
                   disabled={busy} onPress={() => test.mutate()}>
          <Text style={s.btnText}>
            {test.isPending ? "sending…" : "Send a test"}</Text>
        </Pressable>
        <View style={{ flex: 1 }} />
        <Text style={[{ color: C.bad, fontSize: 12, padding: 6 },
                      busy && { opacity: 0.5 }]}
              onPress={() => {
                if (busy) return;
                Alert.alert("Delete webhook",
                  `Delete "${hook.name || hook.url}"? Nothing further `
                  + "will be sent to it.",
                  [{ text: "Delete", style: "destructive",
                     onPress: () => remove.mutate() },
                   { text: "Cancel", style: "cancel" }]);
              }}>
          {remove.isPending ? "deleting…" : "delete"}
        </Text>
      </View>
    </View>
  );
}

function WebhooksCard() {
  // offline, the saves here are greyed with "You're offline." beside them
  const offline = useOffline();
  const { client } = useSession();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["webhooks"],
    queryFn: () => client!.webhooks(), enabled: !!client,
    staleTime: 5 * 60_000 });
  const [adding, setAdding] = useState(false);
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [evs, setEvs] = useState<string[]>([]);
  const [fresh, setFresh] =
    useState<{ name: string; secret: string } | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  // the ledger gets posted to this URL — elevation-gated, like a token
  const create = useMutation({
    mutationFn: () => client!.webhookCreate({ url: url.trim(), events: evs,
                                              name: name.trim() }),
    onSuccess: (r) => {
      const { secret, ...row } = r;
      setFresh({ name: row.name || row.url, secret });
      setUrl(""); setName(""); setEvs([]); setAdding(false); setMsg(null);
      qc.setQueryData<typeof q.data>(["webhooks"], (o) => o && { ...o,
        webhooks: [...o.webhooks, row as Webhook] });
      qc.invalidateQueries({ queryKey: ["webhooks"] });
    },
    onError: (e) => setMsg(stepUpMsg(e)),
  });
  const createOnce = useSingleFlight(create);
  const hooks = q.data?.webhooks ?? [];
  return (
    <Card>
      <H>Webhooks</H>
      <Text style={s.hintL}>
        Tell another program when something happens: a sync that brought
        new charges, an alert, the daily verdict, a bill someone edited.
        {" "}
        <Text style={{ color: C.accent }}
              onPress={() => router.push(
                "/help?topic=integrations" as never)}>
          How this works</Text>
      </Text>
      {fresh ? (
        <View style={{ backgroundColor: C.bg, borderColor: C.good,
                       borderWidth: 1, borderRadius: 8, padding: 8,
                       marginTop: 6, gap: 4 }}>
          <Text style={s.hintL}>
            {fresh.name} — copy the signing secret now; it won&apos;t be
            shown again:
          </Text>
          <Text style={{ color: C.text, fontFamily: "monospace",
                         fontSize: 12 }} selectable>
            {fresh.secret}
          </Text>
          <SecretCopyButtons text={fresh.secret} what="secret"
                             onDone={() => setFresh(null)} />
        </View>
      ) : null}
      <StaleLine query={q} />
      {q.data === undefined && q.isError && (
        <FailedLine q={q} what="the webhooks" />)}
      {hooks.map((h) => <WebhookRow key={h.id} hook={h} />)}
      {!hooks.length && q.data !== undefined ? (
        <Text style={[s.hintL2, { marginTop: 6 }]}>No webhooks yet.</Text>
      ) : null}
      {adding ? (
        <View style={{ marginTop: 6 }}>
          <TextInput {...fieldA11y("Webhook name")}
                     style={s.input} placeholder="name (e.g. home-assistant)"
                     placeholderTextColor={C.mut} autoCapitalize="none"
                     value={name} onChangeText={setName} />
          <TextInput {...fieldA11y("Webhook URL", msg)}
                     style={s.input} placeholder="https://receiver.example/hook"
                     placeholderTextColor={C.mut} autoCapitalize="none"
                     autoCorrect={false} keyboardType="url"
                     value={url} onChangeText={setUrl} />
          <EventChips events={q.data?.events ?? []} value={evs}
                      onChange={setEvs} />
          {msg ? (
            <Note bad style={{ color: C.bad, fontSize: 12, marginTop: 4 }}
                  onPress={() => setMsg(null)}>{msg}</Note>
          ) : null}
          <View style={{ flexDirection: "row", gap: 8, marginTop: 8 }}>
            <Pressable accessibilityRole="button" style={[s.btn, (create.isPending || !url.trim()
                                        || !evs.length) && { opacity: 0.5 }, offlineGrey(offline)]}
                       disabled={create.isPending || !url.trim() || !evs.length || offline}
                       onPress={() => createOnce()}>
              <Text style={s.btnText}>
                {create.isPending ? "creating…" : "Create webhook"}</Text>
            </Pressable>
            <OfflineNote />
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                       onPress={() => setAdding(false)}>
              <Text style={s.btnText}>cancel</Text>
            </Pressable>
          </View>
        </View>
      ) : (
        <Pressable accessibilityRole="button"
                   style={[s.btn, { alignSelf: "flex-start", marginTop: 8 }]}
                   onPress={() => setAdding(true)}>
          <Text style={s.btnText}>Add a webhook</Text>
        </Pressable>
      )}
    </Card>
  );
}

// where the read doors are, with this instance's address filled in; the
// paste-ready snippets live on the web card and in the guide
function EndpointsCard() {
  const { serverUrl } = useSession();
  const base = (serverUrl ?? "").replace(/\/$/, "");
  return (
    <Card>
      <H>Read endpoints</H>
      <Text style={s.hintL}>
        Every one takes a read token as a bearer.
      </Text>
      <KV k="summary" v={`${base}/api/integrations/summary`} tone="mut" />
      <KV k="metrics" v={`${base}/metrics`} tone="mut" />
      <KV k="search" v={`${base}/api/integrations/transactions?q=…`}
          tone="mut" />
      <HelpLink topic="integrations" />
    </Card>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  signOut: { backgroundColor: C.card, borderColor: C.bad, borderWidth: 1,
             borderRadius: C.r, marginHorizontal: 12, marginTop: 16,
             paddingVertical: 12, alignItems: "center" },
  signOutText: { color: C.bad, fontSize: 15, fontWeight: "600" },
  hint: { color: C.mut, fontSize: 12, textAlign: "center", marginTop: 10,
          marginHorizontal: 20 },
  testBtn: { backgroundColor: C.hover, borderRadius: 8, marginTop: 10,
             paddingVertical: 10, alignItems: "center" },
  hintL: { color: C.mut, fontSize: 12, lineHeight: 17 },
  hintL2: { color: C.mut, fontSize: 11 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 14, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
  chip: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
          borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  chipOn: { borderColor: C.accent, backgroundColor: C.hover },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14,
           paddingHorizontal: 10, paddingVertical: 8, marginTop: 6 },
  search: { backgroundColor: C.card, borderColor: C.field, borderWidth: 1,
            borderRadius: 8, color: C.text, fontSize: 14,
            paddingHorizontal: 12, paddingVertical: 9,
            marginHorizontal: 12, marginTop: 14 },
});


// ---- default home page, per client (mirrors the web's Settings card) ----
// Household-level like `theme`; both halves editable from either client.
const WEB_HOMES: [string, string][] = [
  ["/", "Today"], ["/transactions", "Transactions"], ["/bills", "Bills"],
  ["/accounts", "Accounts"], ["/networth", "Net worth"],
  ["/budget", "Budget"], ["/cashflow", "Cash flow"],
  ["/reimburse", "Reimburse"], ["/business", "Business"],
];
const MOBILE_HOMES: [string, string][] = [
  ["index", "Today"], ["transactions", "Transactions"], ["bills", "Bills"],
  ["accounts", "Accounts"], ["more", "More"],
];
function HomePageCard() {
  const { client } = useSession();
  const qc = useQueryClient();
  // two picks a moment apart commit in the order they were made; the
  // sequencing below keeps a failed older pick from undoing a newer one
  const saveQueued = useQueuedSettingsSave(qc, client);
  const viewer = useViewer();
  const q = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  const me = useQuery({ queryKey: ["me"],
    queryFn: () => client!.me(), enabled: !!client });
  // Per-KEY request sequencing, as on the web card: a slower request for
  // the same key must neither roll back nor overwrite a later one that
  // already landed — saveSettings seeds the WHOLE returned document, so
  // even a slow SUCCESS would revert a newer choice unless the newest
  // value is re-applied on top of it.
  const seq = useRef<Record<string, number>>({});
  const latest = useRef<Record<string, string>>({});
  const set = (key: "home_web" | "home_mobile", value: string) => {
    const prev = q.data?.[key];
    const mine = (seq.current[key] = (seq.current[key] ?? 0) + 1);
    latest.current[key] = value;
    patchQuery<SettingsView>(qc, ["settings"], { [key]: value });
    saveQueued({ [key]: value })
      .then(() => {
        if (mine !== seq.current[key])       // a newer choice landed after
          patchQuery<SettingsView>(qc, ["settings"],
                                   { [key]: latest.current[key] });
      })
      .catch((e) => { if (mine !== seq.current[key]) return;
                      Alert.alert("Couldn't save", errText(e));
                      patchQuery<SettingsView>(qc, ["settings"],
                                               { [key]: prev }); });
  };
  // a viewer cannot write settings — editing chrome stays hidden, as on
  // every other card here
  if (viewer || !q.data) return null;
  // no entity, no Business as a home page
  const webHomes = WEB_HOMES.filter(([r]) =>
    r !== "/business" || me.data?.has_business);
  const row = (label: string, opts: [string, string][],
               cur: string, key: "home_web" | "home_mobile") => (
    <>
      <Text style={{ color: C.mut, fontSize: 12, marginTop: 8 }}>{label}</Text>
      <View style={{ flexDirection: "row", gap: 8, marginTop: 4,
                     flexWrap: "wrap" }}>
        {opts.map(([v, l]) => (
          <Pressable accessibilityRole="button" key={v} style={[s.chip, cur === v && s.chipOn]}
                     onPress={() => set(key, v)}>
            <Text style={{ color: cur === v ? C.text : C.mut,
                           fontSize: 13 }}>{l}</Text>
          </Pressable>
        ))}
      </View>
    </>
  );
  return (
    <Card>
      <H>Home page</H>
      {row("This app opens on", MOBILE_HOMES,
           q.data.home_mobile || "index", "home_mobile")}
      {row("Web app opens on", webHomes, q.data.home_web || "/",
           "home_web")}
      <Text style={s.hintL}>Applied once per launch — the Today tab is
        always a tap away.</Text>
    </Card>
  );
}


/** A credential rotation paused the household's own outbound settings —
 *  the relay, extra recipients, the AI endpoint — until the owner says
 *  they are theirs (mirrors the web banner). */
function OutboundPausedBanner() {
  const { client } = useSession();
  const qc = useQueryClient();
  // only the owner may resume, and not on the shared demonstration login;
  // anyone else is told why the mail and the AI changed, with no button
  // that could only be refused
  const owner = useOwner();
  const lock = useSharedLock("grant");
  const canResume = owner && !lock;
  const q = useQuery({ queryKey: ["settings"], queryFn: () => client!.settingsFull(),
                       enabled: !!client });
  const [err, setErr] = useState<string | null>(null);
  // resuming re-opens destinations, so the server wants an elevated
  // session; the client's elevation sheet collects the proof when it is not
  const resume = useMutation({
    // the resume names the record it was shown, so a pause that changed
    // since this screen read it is refused rather than confirmed unseen
    mutationFn: () => client!.outboundResume(q.data?.outbound_paused?.version),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["settings"] });
                       invalidateAiRoute(qc); },
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) {
        qc.invalidateQueries({ queryKey: ["settings"] });
        setErr("The paused record changed since this screen loaded — reload "
               + "and check it again before resuming.");
        return;
      }
      setErr(errText(e));
    },
  });
  const p = q.data?.outbound_paused;
  if (!p) return null;
  const what: string[] = [];
  if (p.smtp) what.push("the mail relay saved in Settings");
  if (p.recipients.length)
    what.push(`${p.recipients.length === 1 ? "the extra recipient" : "the extra recipients"} ${p.recipients.join(", ")}`);
  if (p.llm) what.push("the AI endpoint");
  // the household's own Plaid / MX keys are not in the paused list —
  // they keep serving every sync of the banks already linked — but new
  // links on them are HELD (a new link, a re-auth, the MX widget) until
  // the owner confirms the keys or removes them; the owner is shown which
  // client, anyone else only that links are held (mirrors the web)
  const heldKeys = (p.aggregator_keys ?? []).map((k) =>
    `${k.provider === "mx" ? "MX" : "Plaid"} client ${k.client_id} (${k.env}, `
    + (k.saved_at ? `saved ${mmddyy(localDayOf(k.saved_at))}`
                  : "saved before this record") + ")");
  const byoKeys = !p.aggregator ? ""
    : heldKeys.length
    ? `New bank links are held: ${heldKeys.join("; ")}.`
    : "New bank links are held until the owner confirms the bank-connection keys saved in Settings (Plaid / MX).";
  // an owner's recovery also removes members its recent invites created;
  // a non-owner is told how many, not who
  const removed = p.removed_members ?? [];
  const removedCount = removed.length || (p.removed_members_count ?? 0);
  const names = removed.length
    ? removed.map((m) => `${m.email} (${m.role}, joined ${mmddyy(localDayOf(m.joined))})`).join(", ")
    : `${removedCount} ${removedCount === 1 ? "member" : "members"}`;
  if (!canResume)
    return (
      <Card>
        {what.length > 0 ? <>
          <Text style={{ color: C.warn, fontWeight: "700" }}>
            Paused since {mmddyy(localDayOf(p.at))} after
            {p.reason === "recovery" ? " the owner's account was recovered" : " the owner's password, login email or second factor changed"}
          </Text>
          <Text style={{ color: C.warn, marginTop: 4 }}>
            {what.join("; ")}. Mail goes through the instance's own relay and
            the AI runs on the instance's own backend until the owner confirms
            these are theirs.{owner && lock ? ` ${lock}` : ""}
          </Text></> : null}
        {byoKeys ? (
          <Text style={{ color: C.warn, marginTop: 4 }}>{byoKeys}</Text>) : null}
        {removedCount > 0 ? (
          <Text style={{ color: C.warn, marginTop: 4 }}>
            Removed {p.reason === "recovery" ? "with the recovery"
              : "with the password, login-email or second-factor change"}, because they
            joined in the last days through the owner's invites: {names}.
          </Text>) : null}
      </Card>
    );
  return (
    <Card>
      {what.length > 0 ? <>
        <Text style={{ color: C.warn, fontWeight: "700" }}>
          Paused since {mmddyy(localDayOf(p.at))} after
          {p.reason === "recovery" ? " your account was recovered" : " your password, login email or second factor changed"}
        </Text>
        <Text style={{ color: C.warn, marginTop: 4 }}>
          {what.join("; ")}. Mail goes through the instance's own relay and the AI
          runs on the instance's own backend until you confirm these are yours.
          If you don't recognise one, change it below first.
        </Text></> : null}
      {byoKeys ? (
        <Text style={{ color: C.warn, marginTop: 4 }}>
          {byoKeys} If these are yours, resume; if not, disconnect those
          banks and remove the keys in Connections.
        </Text>) : null}
      {removedCount > 0 ? (
        <Text style={{ color: C.warn, marginTop: 4 }}>
          Removed when {p.reason === "recovery" ? "your account was recovered"
            : "your password, login email or second factor changed"}, because they joined
          in the last days through your invites: {names}. Invite again the
          ones that are yours.
        </Text>) : null}
      {err ? <Note bad style={{ color: C.bad, marginTop: 4 }}>{err}</Note> : null}
      <Pressable accessibilityRole="button"
                 onPress={() => resume.mutate()} disabled={resume.isPending}
                 style={{ marginTop: 8, alignSelf: "flex-start",
                          backgroundColor: C.hover, borderColor: C.border,
                          borderWidth: 1, borderRadius: 8,
                          paddingHorizontal: 12, paddingVertical: 6 }}>
        <Text style={{ color: C.accent, fontWeight: "600" }}>
          {resume.isPending ? "resuming…"
            : what.length || p.aggregator ? "These are mine — resume"
            : "Got it"}
        </Text>
      </Pressable>
    </Card>
  );
}
