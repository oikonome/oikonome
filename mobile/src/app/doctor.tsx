// Doctor — the instance's own health checks, grouped by section, with
// the overall verdict, a re-run button, and the host-side collectors
// table (expected-hours + email-when-stale), which a hosted household has
// without the checks.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Redirect } from "expo-router";
import { useState } from "react";
import { Alert, Pressable, ScrollView, StyleSheet, Switch, Text, TextInput, View } from "react-native";
import PullRefresh from "../components/pull-refresh";

import { FailedLine, StaleLine } from "../components/loaded";
import { Card, H, HelpLink, Note, Skeleton } from "../components/ui";
import { useSession } from "../lib/session";
import { type Client, errText } from "../lib/api";
import { removeFromList } from "../lib/cache";
import { hostedHealthLanding, scriptStatusTone, type ScriptTone }
  from "../lib/pure";
import { watchHours } from "../lib/settings-index";
import { C, mmddyy, money } from "../lib/theme";
import { DownloadButton } from "./settings";
import { useOwner } from "../lib/viewer";
import { fieldA11y } from "../components/field";

// the web's status pill colours: an unwatched ("off") source is plain text
const SCRIPT_TONE: Record<ScriptTone, string> = {
  good: C.good, warn: C.warn, plain: C.text };

// the business equity list's names for the two kinds
const KIND_LABEL: Record<string, string> = {
  contribution: "Capital contribution", reimbursement: "Reimbursement" };

// A capital contribution or reimbursement booked for a charge that was
// later deleted, from before deletes took the movement along — the web's
// Unlinked capital card.
function UnlinkedCapital({ viewer }: { viewer: boolean }) {
  const { client } = useSession();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["doctor-unlinked"],
    queryFn: () => client!.doctorUnlinked(), enabled: !!client });
  type Unlinked = NonNullable<typeof q.data>;
  const remove = useMutation({
    mutationFn: (m: Unlinked["movements"][number]) =>
      client!.doctorUnlinkedRemove(m.id),
    onSuccess: (_r, m) => {
      removeFromList<Unlinked, Unlinked["movements"][number]>(
        qc, ["doctor-unlinked"], "movements", (r) => r.id === m.id);
      // the check row and the business's own capital figures moved
      qc.invalidateQueries({ queryKey: ["doctor"] });
      qc.invalidateQueries({ queryKey: ["equity", m.entity_id] });
      qc.invalidateQueries({ queryKey: ["balancesheet", m.entity_id] });
    },
    onError: (e) => Alert.alert("Couldn't remove", errText(e)),
  });
  const rows = q.data?.movements ?? [];
  if (!rows.length) return null;
  return (
    <Card>
      <H>Unlinked capital</H>
      <Text style={s.mut}>
        Recorded for a charge that was later deleted. Each still counts on
        its business&apos;s capital account.
      </Text>
      {rows.map((m) => (
        <View key={m.id} style={[s.row, { alignItems: "center" }]}>
          <View style={{ flex: 1 }}>
            <Text style={{ color: C.text, fontSize: 14, fontWeight: "600" }}>
              {m.entity_name ?? "a business"}
            </Text>
            <Text style={{ color: C.mut, fontSize: 12 }}>
              {mmddyy(m.date)} · {KIND_LABEL[m.kind] ?? m.kind}
            </Text>
          </View>
          <Text style={{ color: C.text, fontSize: 14 }}>
            {money(m.amount, true)}
          </Text>
          <Pressable style={[s.btn, (viewer || remove.isPending)
                               && { opacity: 0.5 }]}
                     disabled={viewer || remove.isPending}
                     accessibilityRole="button"
                     onPress={() => Alert.alert("Remove movement",
                       "Remove this movement? It changes the "
                       + "capital-account balance.",
                       [{ text: "Remove", style: "destructive",
                          onPress: () => remove.mutate(m) },
                        { text: "Cancel", style: "cancel" }])}>
            <Text style={s.btnText}>
              {remove.isPending && remove.variables?.id === m.id
                ? "removing…" : "Remove"}
            </Text>
          </Pressable>
        </View>
      ))}
    </Card>
  );
}

type Scripts = Awaited<ReturnType<Client["doctorScripts"]>>;

// The scripts and imports that push into this ledger, each with its watch:
// how often it is expected, and whether a quiet one is mailed about.
function Collectors({ rows, viewer }:
                    { rows: Scripts["scripts"]; viewer: boolean }) {
  const { client } = useSession();
  const qc = useQueryClient();
  // the web's relative age for collector pushes
  const age = (hours: number): string =>
    hours < 1 ? `${Math.round(hours * 60)}m ago`
    : hours < 48 ? `${hours.toFixed(1)}h ago`
    : `${Math.round(hours / 24)}d ago`;
  const [hoursDraft, setHoursDraft] =
    useState<Record<string, string>>({});
  // why a source's last change was not saved; its box then shows the
  // setting that stands, never the number that was refused
  const [failed, setFailed] = useState<Record<string, string>>({});
  const dropDraft = (source: string) => setHoursDraft((h) => {
    const { [source]: _gone, ...rest } = h;
    return rest;
  });
  const upd = useMutation({
    mutationFn: ({ source, body }: { source: string;
        body: { expected_hours?: number; alerts?: boolean } }) =>
      client!.doctorScriptUpdate(source, body),
    // the Switch is bound to the cached value, so it flips here — on the
    // tap — and a refused write puts it back
    onMutate: async ({ source, body }) => {
      setFailed((f) => ({ ...f, [source]: "" }));
      await qc.cancelQueries({ queryKey: ["doctor-scripts"] });
      const before = qc.getQueryData<Scripts>(["doctor-scripts"]);
      qc.setQueryData<Scripts>(["doctor-scripts"], (o) => o && {
        ...o, scripts: o.scripts.map((sc) => sc.source !== source ? sc : {
          ...sc,
          ...(body.alerts !== undefined ? { alerts: body.alerts ? 1 : 0 } : {}),
          ...(body.expected_hours !== undefined
              ? { expected_hours: body.expected_hours } : {}),
        }),
      });
      return { before };
    },
    onError: (e, { source }, ctx) => {
      if (ctx?.before) qc.setQueryData(["doctor-scripts"], ctx.before);
      dropDraft(source);
      setFailed((f) => ({ ...f, [source]: `Not saved. ${errText(e)}` }));
    },
    onSettled: () =>
      qc.invalidateQueries({ queryKey: ["doctor-scripts"] }),
  });
  if (!rows.length) return null;
  return (
    <Card>
      <H>Collectors</H>
      <Text style={s.mut}>
        Host-side scripts pushing data in. Expected hours sets when
        a silent one counts as stale; the switch emails you when it
        goes quiet.
      </Text>
      {rows.map((sc) => (
        <View key={sc.source} style={[s.row, { alignItems: "center" }]}>
          <View style={{ flex: 1 }}>
            <Text style={{ color: C.text, fontSize: 13,
                           fontWeight: "600" }}>
              {/* the web's status pill: fresh / stale / off */}
              <Text style={{ color: SCRIPT_TONE[scriptStatusTone(sc.status)] }}>
                ● {sc.status}{"  "}
              </Text>
              {sc.label || sc.source}
              {sc.label && sc.label !== sc.source ? (
                <Text style={{ color: C.mut, fontWeight: "400" }}>
                  {" "}({sc.source})
                </Text>
              ) : null}
            </Text>
            <Text style={{ color: C.mut, fontSize: 11 }}>
              {sc.age_hours != null ? age(sc.age_hours)
                : sc.last_push ? "pushed" : "never pushed"}
              {sc.last_rows != null ? ` · ${sc.last_rows} rows` : ""}
            </Text>
            <Text style={{ color: C.mut, fontSize: 10 }}>
              every __ h (0 = don&apos;t warn) · switch = email me
              when stale
            </Text>
            {failed[sc.source] ? (
              <Note bad style={{ color: C.bad, fontSize: 12 }}>
                {failed[sc.source]}</Note>
            ) : null}
          </View>
          <TextInput {...fieldA11y(`${sc.label || sc.source}: warn after how many hours`)}
                     style={s.hours} keyboardType="number-pad"
                     placeholder="hrs" placeholderTextColor={C.mut}
                     value={hoursDraft[sc.source]
                       ?? (sc.expected_hours != null
                           ? String(sc.expected_hours) : "")}
                     onChangeText={(v) => setHoursDraft((h) =>
                       ({ ...h, [sc.source]: v }))}
                     editable={!viewer}
                     onEndEditing={() => {
                       const v = hoursDraft[sc.source];
                       // blank = 0 = "don't warn" — a watch must
                       // be clearable
                       if (v === undefined) return;
                       const r = watchHours(v);
                       if ("refused" in r) {
                         dropDraft(sc.source);
                         setFailed((f) => ({ ...f,
                           [sc.source]: r.refused }));
                       } else
                         upd.mutate({ source: sc.source,
                           body: { expected_hours: r.hours } });
                     }} />
          <Switch value={!!sc.alerts} disabled={viewer}
                  accessibilityLabel={`Email me when ${sc.label || sc.source} is stale`}
                  onValueChange={(v) => upd.mutate({
                    source: sc.source, body: { alerts: v } })}
                  trackColor={{ true: C.accent, false: C.hover }}
                  thumbColor={C.text} />
        </View>
      ))}
    </Card>
  );
}

export default function Doctor() {
  const { client } = useSession();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  // the collector watch settings write through a script-token door,
  // which is the owner's — everyone else reads the checks
  const viewer = !useOwner();
  const query = useQuery({
    queryKey: ["doctor"],
    queryFn: () => client!.doctor(),
    // the web's cadence: failing instances re-check every 10s, healthy
    // ones every 30s — health that only updates on pull-down is stale.
    // A hosted phone renders "managed by the host" and never needs it.
    enabled: !!client && me.data?.hosted === false,
    refetchInterval: (q) =>
      q.state.data && !q.state.data.ok ? 10_000 : 30_000,
  });
  // hosted too: the household's own scripts push there as well, and this
  // list is the only place to stop or tune a watch
  const scripts = useQuery({
    queryKey: ["doctor-scripts"],
    queryFn: () => client!.doctorScripts(),
    enabled: !!client && !!me.data,
  });
  // the same cache entry the list reads, so a hosted screen knows whether
  // the list is all it has — the Business screen links here when it has rows
  const unlinked = useQuery({ queryKey: ["doctor-unlinked"],
    queryFn: () => client!.doctorUnlinked(),
    enabled: !!client && me.data?.hosted === true });
  // Hosted: the host runs the box, so none of the checks show. The
  // household's own records do: its unlinked capital and its collectors.
  if (me.data?.hosted) {
    if (unlinked.isPending || scripts.isPending) return null;
    const rows = scripts.data?.scripts ?? [];
    // only lists that ANSWERED empty send the screen away: a failed read
    // is not "nothing of the household's here"
    if ((unlinked.data?.movements.length ?? 0) > 0 || rows.length > 0
        || unlinked.data === undefined || scripts.data === undefined)
      return (
        <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 24 }}>
          {unlinked.data === undefined && (
            <FailedLine q={unlinked} what="the unlinked records" />)}
          <UnlinkedCapital viewer={viewer} />
          {scripts.data === undefined && (
            <FailedLine q={scripts} what="the data collectors" />)}
          <Collectors rows={rows} viewer={viewer} />
        </ScrollView>
      );
    // with nothing of the household's to show there is no System health
    // screen here, and a stale link lands on Settings:
    // the one alert that links here is the AI model failing, which an
    // owner fixes in Settings' AI section — open Settings on it, not at
    // the top of a long page with no System health row to find
    return <Redirect href={hostedHealthLanding(!viewer) as never} />;
  }
  const checks = query.data?.checks ?? [];
  const sections = [...new Set(checks.map((c) => c.section))];
  const bad = checks.filter((c) => !c.ok);
  return (
    <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 24 }}
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                                      progressBackgroundColor={C.card}
                                      onRefresh={() => query.refetch()} />}>
      <StaleLine query={query} />
      {query.isPending && <Skeleton />}
      {query.data === undefined && query.isError && (
        <FailedLine q={query} what="the health checks" />
      )}
      {query.data && (
        <Card>
          <View style={{ flexDirection: "row", alignItems: "center",
                         gap: 8 }}>
            <Text style={{ color: query.data.ok ? C.good : C.warn,
                           fontSize: 16, fontWeight: "700", flex: 1,
                           // the last check's verdict, kept: greyed
                           opacity: query.isError ? 0.55 : undefined }}>
              {query.data.ok ? "All checks pass."
                : `${bad.length} check${bad.length === 1 ? "" : "s"} `
                  + "need attention."}
            </Text>
            <Pressable accessibilityRole="button" style={[s.btn,
                         query.isRefetching && { opacity: 0.5 }]}
                       disabled={query.isRefetching}
                       onPress={() => query.refetch()}>
              <Text style={s.btnText}>
                {query.isRefetching ? "running…" : "Re-run"}
              </Text>
            </Pressable>
          </View>
          {!query.isError && (
            <Text style={s.mut}>
              auto-refreshes — checked{" "}
              {new Date(query.dataUpdatedAt).toLocaleTimeString()}
              {query.isFetching ? " ⟳" : ""}
            </Text>)}
          {/* the bundle is what bug reports ask for (the web's link); it
              is JSON, so it is saved under the web's name */}
          <DownloadButton path="/api/doctor/bundle"
                          filename="oikonome-system-health.json"
                          label="Download diagnostic bundle" />
          <Text style={s.mut}>
            Check output and versions only — no tokens and no transaction
            contents. Hostnames, bank names and collector labels are not
            included.
          </Text>
        </Card>
      )}
      {sections.map((sec) => (
        <Card key={sec}>
          <H>{sec}</H>
          {checks.filter((c) => c.section === sec).map((c) => (
            <View key={c.name} style={s.row}>
              {/* dot + WORD — never color alone */}
              <Text style={{ color: c.ok ? C.good
                               : c.severity === "warn" ? C.warn : C.bad,
                             fontSize: 12, width: 40 }}>
                ● {c.ok ? "ok" : c.severity === "warn" ? "warn" : "fail"}
              </Text>
              <View style={{ flex: 1 }}>
                <Text style={{ color: C.text, fontSize: 14,
                               fontWeight: "600" }}>{c.name}</Text>
                <Text style={{ color: C.mut, fontSize: 12 }}>
                  {c.detail}
                </Text>
              </View>
            </View>
          ))}
        </Card>
      ))}
      <UnlinkedCapital viewer={viewer} />
      <Collectors rows={scripts.data?.scripts ?? []} viewer={viewer} />
      <HelpLink topic="troubleshooting" />
    </ScrollView>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  center: { color: C.mut, textAlign: "center", padding: 20 },
  mut: { color: C.mut, fontSize: 12, lineHeight: 17 },
  row: { flexDirection: "row", gap: 10, alignItems: "flex-start",
         borderTopColor: C.border, borderTopWidth: StyleSheet.hairlineWidth,
         paddingVertical: 7 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 14, paddingVertical: 7 },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
  hours: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 13, width: 52,
           paddingHorizontal: 8, paddingVertical: 5,
           textAlign: "center" },
});
