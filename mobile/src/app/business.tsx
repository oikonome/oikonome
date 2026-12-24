// Business — the web section's six tabs, native: Overview tiles,
// Transactions (Schedule-C review + the flagged-on-personal-cards
// ledger), Books (P&L, balance sheet, owner equity), Tax (set-aside,
// estimated taxes, 1099 contractors, compliance calendar), Receipts
// (mileage log + itemized expenses), and Settings (entity lifecycle,
// account assignment, tax reserve, members). CSV/zip/ics exports ride
// the bearer-authenticated download door into the OS share sheet.
import { useInfiniteQuery, useMutation, useQuery, useQueryClient }
  from "@tanstack/react-query";
import type { InfiniteData, QueryClient, QueryKey }
  from "@tanstack/react-query";
import { useRouter } from "expo-router";
import { memo, useCallback, useEffect, useState } from "react";
import { Alert, Linking, Pressable, ScrollView, StyleSheet,
         Switch, Text, TextInput, View } from "react-native";
import PullRefresh from "../components/pull-refresh";

import { EmptyState, FailedLine, StaleLine } from "../components/loaded";
import { Card, H, HelpLink, KV, Pill, Note } from "../components/ui";
import { ApiError, errText, Account, BizData, BizTxn, Entity,
         EstimatedTax,
         Obligation,
         Vendor } from "../lib/api";
import { patchList, patchQueries, patchQuery, removeFromList, bizKeys, costFigureKeys, personalKeys, invalidateAll } from "../lib/cache";
import { ymd } from "../lib/dates";
import { bizDefaultTaxYear, bizTaxYears,
  householdDay,
  isValidYmd, catLabel, numberDraft, percentDraft, parseMoneyDraft, bizShownBucket,
  bizNeedsLine, bizUnchosen,
  changedText, memberPatch, numberFieldsPatch, bizMemberDoorMissing, figureGreyed, knownOr,
  UNKNOWN_FIGURE, EMPTY_LINES, accountLabel, kindWords, bizViewWithout,
  bizPairingAnswers, bizPairingQuestion, bizQuestionsNote, bizLoanWords,
  bizPrincipalLines }
  from "../lib/pure";
import { useSingleFlight } from "../lib/single-flight";
import { DownloadButton } from "../components/download-button";
import { useSession } from "../lib/session";
import { useMe, useOwner, useViewer } from "../lib/viewer";
import { C, mmddyy, money } from "../lib/theme";
import { disclosure } from "../lib/a11y";
import { byPersonChanged } from "../lib/people";
import Sheet from "../components/sheet";
import { fieldA11y } from "../components/field";

// a figure not known prints the unknown mark, as on the web
const m$ = (n: number | null | undefined) => money(n, false);
// account kind is "type/subtype" — never compare with ===
const kindIs = (a: { kind: string }, ...types: string[]) =>
  types.some((t) => a.kind === t || a.kind.startsWith(t + "/"));
// the free-text date fields' shared complaint — the web uses a native
// picker, so only this client can produce "2026-02-30"
const DATE_ERR = "Enter a real date as YYYY-MM-DD.";

const TABS: [string, string][] = [
  ["overview", "Overview"], ["transactions", "Review"],
  ["books", "Books"], ["tax", "Tax"], ["log", "Receipts"],
  ["settings", "Settings"]];
const BUCKETS: [string, string][] = [
  ["operating", "Operating"],
  ["organizational", "Organizational (§248)"],
  ["startup_195", "Start-up (§195)"]];
const EQUITY_KINDS: [string, string][] = [
  ["contribution", "Capital contribution"], ["draw", "Owner's draw"],
  ["distribution", "Distribution"], ["reimbursement", "Reimbursement"]];

// every cached query that reads one entity's money — what a write that
// moves transactions into or out of the entity (assigning an account,
// importing the legacy flags, deleting the entity) can have changed.
// the summary row is the entity every tab renders from; lifecycle and
// settings writes return the updated Entity, so it lands in place
const putEntity = (qc: QueryClient, e: Entity) =>
  patchList<{ entities: Entity[] }, Entity>(
    qc, ["biz-summary"], "entities", (x) => x.id === e.id, e);

// The owner's one line pointing at Doctor's Unlinked capital list — the
// web's notice. The list is the household's own records, so it is
// reachable on hosted too, where the rest of Doctor is not. Same query key
// as the list, so a Remove there brings the count down here.
function UnlinkedCapitalNotice() {
  const { client } = useSession();
  const owner = useOwner();
  const router = useRouter();
  const q = useQuery({ queryKey: ["doctor-unlinked"],
    queryFn: () => client!.doctorUnlinked(), enabled: !!client && owner });
  const n = q.data?.movements.length ?? 0;
  if (!owner || !n) return null;
  return (
    <Text style={[s.mut, { marginHorizontal: 12, marginTop: 10 }]}>
      {n === 1
        ? "1 capital contribution or reimbursement lost the charge it was recorded for and still counts"
        : `${n} capital contributions or reimbursements lost the charges they were recorded for and still count`}
      {" — "}
      <Text style={{ color: C.accent }} accessibilityRole="link"
            onPress={() => router.push("/doctor" as never)}>
        review unlinked capital
      </Text>
    </Text>
  );
}

export default function Business() {
  const { client } = useSession();
  const viewer = useViewer();
  const qc = useQueryClient();
  const router = useRouter();
  const [tab, setTab] = useState("overview");
  const summary = useQuery({
    queryKey: ["biz-summary"],
    queryFn: () => client!.businessSummary(),
    enabled: !!client,
  });
  const entities = summary.data?.entities ?? [];
  const [picked, setPicked] = useState<string | null>(null);
  // an archived business is out of active use but never out of reach: it
  // keeps its books readable and restorable, so it lives in a collapsed
  // Archived list (the web's pattern), not in the working switcher
  const actives = entities.filter((e) => e.status === "active");
  const archivedList = entities.filter((e) => e.status !== "active");
  const entity = entities.find((e) => e.id === picked)
    ?? actives[0] ?? entities[0];
  const entityId = entity?.id;
  // archived entity or viewer role → everything read-only
  const ro = !entity || entity.status !== "active" || viewer;
  // the web's STRUCTURES labels, one vocabulary in both clients
  const structureLabel: Record<string, string> = {
    sole_prop: "Sole proprietorship", llc: "LLC",
    single_member_llc: "Single-member LLC",
    multi_member_llc: "Multi-member LLC",
    s_corp: "S-corp", partnership: "partnership" };

  type Summary = { entities: Entity[]; flagged_unassigned: number;
                   combined: boolean };
  // the Switch is bound to the cached summary, so it flips here and is
  // put back only if the server refuses; the combined view changes the
  // PERSONAL aggregates (business money joins or leaves the budget), not
  // the business books, so that is the side to refresh
  const combine = useMutation({
    mutationFn: (on: boolean) => client!.businessCombine(on),
    onMutate: async (on) => {
      await qc.cancelQueries({ queryKey: ["biz-summary"] });
      const prev = qc.getQueryData<Summary>(["biz-summary"]);
      patchQuery<Summary>(qc, ["biz-summary"], { combined: on });
      return { prev };
    },
    onSuccess: (r) =>
      patchQuery<Summary>(qc, ["biz-summary"], { combined: r.combined }),
    onError: (e, _on, ctx) => {
      if (ctx?.prev) qc.setQueryData(["biz-summary"], ctx.prev);
      Alert.alert("Couldn't change", errText(e));
    },
    // combined view also decides which accounts net worth counts
    onSettled: () => invalidateAll(qc, [["accounts"], ...personalKeys]),
  });
  const importFlags = useMutation({
    // the business travels with the call: another may be picked by the time
    // the reply lands
    mutationFn: (e: { id: string; name: string }) =>
      client!.entityImportFlags(e.id),
    onSuccess: (r, e) => {
      Alert.alert("Imported",
        `${r.moved} transaction${r.moved === 1 ? "" : "s"} moved into `
        + `${e.name}.`);
      // the "N carry the old flag" line reads the summary — clear it now
      patchQuery<Summary>(qc, ["biz-summary"], { flagged_unassigned: 0 });
      // flagged rows sit in the personal budget until assigned (the
      // personal filter excludes entity rows, not the flag), so the
      // verdict, reports and lenses move with them
      invalidateAll(qc, [...bizKeys(e.id), ["biz-summary"],
                         ["business"], ...personalKeys]);
    },
    onError: (e) => Alert.alert("Import failed", errText(e)),
  });
  const refreshSummary = () =>
    qc.invalidateQueries({ queryKey: ["biz-summary"] });
  // pull-to-refresh: the summary plus what the open tab shows — not the
  // whole cache, which refetched every other screen's queries too
  const refreshAll = () => {
    const keys: QueryKey[] = [["biz-summary"]];
    if (entityId) {
      keys.push(...bizKeys(entityId), ["compliance", entityId],
                ["equity", entityId], ["mileage", entityId],
                ["entity", entityId]);
    }
    if (tab === "transactions") keys.push(["business"]);
    if (tab === "log") keys.push(["receipt-report"]);
    if (tab === "overview" || tab === "tax" || tab === "settings")
      keys.push(["accounts"]);
    // returned so the pull spinner stays up until every key has refetched
    return invalidateAll(qc, keys);
  };

  return (
    <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 24 }}
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                                      progressBackgroundColor={C.card}
                                      onRefresh={refreshAll} />}>
      <StaleLine query={summary} />
      <UnlinkedCapitalNotice />
      {summary.isPending && <Text style={s.center}>Loading…</Text>}
      {summary.isError && !summary.data && (
        <FailedLine q={summary} what="your businesses" />
      )}
      {summary.data && entities.length === 0 && !viewer && (
        <Card>
          <Text style={s.mut}>
            No businesses yet — set one up and its money stays out of
            your personal budget, cash flow and net worth.
          </Text>
          {/* guided setup owns the empty state, the same rule as the
              web: a flat form asks cold questions the wizard explains */}
          <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start",
                                      marginTop: 8 }]}
                     onPress={() => router.push(
                       "/business-wizard" as never)}>
            <Text style={s.btnText}>Set up a business</Text>
          </Pressable>
        </Card>
      )}
      {entity && (
        <>
          <ContinueSetupPrompt entity={entity} viewer={viewer} />
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6,
                         paddingHorizontal: 12, paddingTop: 10 }}>
            {TABS.map(([k, l]) => (
              <Pressable accessibilityRole="button" key={k} style={[s.chip, tab === k && s.chipOn]}
                         onPress={() => setTab(k)}>
                <Text style={{ color: tab === k ? C.text : C.mut,
                               fontSize: 12 }}>{l}</Text>
              </Pressable>
            ))}
          </View>
          <Card>
            <View style={{ flexDirection: "row", alignItems: "center",
                           gap: 6, flexWrap: "wrap" }}>
              <H>{entity.name}</H>
              {entity.status !== "active" && (
                <Pill text="archived · read-only" tone="warn" />
              )}
            </View>
            <Text style={s.mut}>
              {structureLabel[entity.structure] ?? entity.structure}
              {entity.state ? ` · ${entity.state}` : ""}
              {entity.ein_last4 ? ` · EIN •••••${entity.ein_last4}` : ""}
              {entity.business_start_date
                ? ` · operating since ${entity.business_start_date}` : ""}
            </Text>
            {actives.length > 1 && (
              <View style={{ flexDirection: "row", flexWrap: "wrap",
                             gap: 6, marginTop: 6 }}>
                {actives.map((e) => (
                  <Pressable accessibilityRole="button" key={e.id}
                             style={[s.chip, entityId === e.id && s.chipOn]}
                             onPress={() => setPicked(e.id)}>
                    <Text style={{ color: entityId === e.id
                                     ? C.text : C.mut, fontSize: 12 }}>
                      {e.name}
                    </Text>
                  </Pressable>
                ))}
              </View>
            )}
            <View style={[s.rowLine, { marginTop: 6 }]}>
              <Text style={{ color: C.mut, fontSize: 12, flex: 1 }}>
                Combined view — show business + personal together
              </Text>
              <Switch value={!!summary.data?.combined}
                      disabled={combine.isPending}
                      accessibilityLabel="Combined view"
                      onValueChange={(v) => combine.mutate(v)}
                      trackColor={{ true: C.accent, false: C.hover }}
                      thumbColor={C.text} />
            </View>
            {(summary.data?.flagged_unassigned ?? 0) > 0 && !ro && (
              <Text style={{ color: C.warn, fontSize: 12, marginTop: 4 }}>
                {summary.data!.flagged_unassigned} transaction
                {summary.data!.flagged_unassigned === 1 ? "" : "s"} carry
                the old business flag.{" "}
                <Text style={{ color: C.accent }}
                      onPress={() => !importFlags.isPending
                        && importFlags.mutate({ id: entity.id,
                                                name: entity.name })}>
                  Import them into this entity
                </Text>
              </Text>
            )}
          </Card>

          {/* every tab is keyed by the business: all it holds for one (an
              open form, a typed name, a draft) ends with the switch to
              another, and a save already sent finishes on the business it
              was made for */}
          {tab === "overview" && <Overview key={entity.id} entity={entity} />}
          {tab === "transactions" && (
            <>
              <ReviewQueue key={entity.id} entityId={entity.id} ro={ro} />
              <FlaggedLedger />
            </>
          )}
          {tab === "books" && <Books key={entity.id} entity={entity} ro={ro} />}
          {tab === "tax" && <Tax key={entity.id} entity={entity} ro={ro}
                                 onChanged={refreshSummary} />}
          {tab === "log" && <ReceiptsTab key={entity.id} entity={entity} ro={ro} />}
          {tab === "settings" && (
            <SettingsTab key={entity.id} entity={entity} ro={ro}
                         onChanged={refreshSummary} onSelect={setPicked} />
          )}
        </>
      )}
      {archivedList.length > 0 && (
        <ArchivedBusinesses archived={archivedList} viewer={viewer}
                            onView={(id) => setPicked(id)} />
      )}
      <HelpLink topic="business" />
    </ScrollView>
  );
}

// an archived business stays reachable — a collapsed list (the web's
// Archived section) with view / restore / delete-forever; every record
// is kept throughout
function ArchivedBusinesses({ archived, viewer, onView }: {
  archived: Entity[]; viewer: boolean; onView: (id: string) => void;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  const owner = useOwner();
  const [open, setOpen] = useState(false);
  const [nuking, setNuking] = useState<string | null>(null);
  const restore = useMutation({
    mutationFn: (id: string) => client!.entityRestore(id),
    onSuccess: (r, id) => {
      // the reply is the restored Entity — it moves from this list into
      // the switcher at once, not after the summary comes back
      putEntity(qc, r);
      onView(id);
      qc.invalidateQueries({ queryKey: ["biz-summary"] });
    },
    onError: (e) => Alert.alert("Couldn't restore", errText(e)),
  });
  return (
    <Card>
      <Pressable onPress={() => setOpen((x) => !x)}
                 {...disclosure(open, `Archived — ${archived.length} business`
                   + `${archived.length > 1 ? "es" : ""} (records kept)`)}>
        <Text style={{ color: C.mut, fontSize: 13 }}>
          {open ? "▾" : "▸"} Archived — {archived.length} business
          {archived.length > 1 ? "es" : ""} (records kept)
        </Text>
      </Pressable>
      {open && archived.map((e) => (
        <View key={e.id} style={{ marginTop: 8 }}>
          <Text style={{ color: C.text, fontSize: 13 }}>
            {e.name}{" "}
            <Text style={{ color: C.mut, fontSize: 12 }}>
              {e.archived_at
                ? `archived ${mmddyy(e.archived_at)}` : ""}
            </Text>
          </Text>
          <View style={{ flexDirection: "row", gap: 14, marginTop: 2 }}>
            <Text style={{ color: C.accent, fontSize: 12 }}
                  onPress={() => onView(e.id)}>view</Text>
            {!viewer && (
              <>
                <Text style={{ color: C.accent, fontSize: 12,
                               opacity: restore.isPending
                                 && restore.variables === e.id ? 0.5 : 1 }}
                      onPress={() => !restore.isPending
                        && restore.mutate(e.id)}>restore</Text>
                {/* delete forever is owner-only — it irreversibly destroys
                    the entity's tax records; the server gates it with
                    _owner_only, so a member never sees the control */}
                {owner && (
                  <Text style={{ color: C.bad, fontSize: 12 }}
                        onPress={() => setNuking(
                          nuking === e.id ? null : e.id)}>
                    delete forever…</Text>
                )}
              </>
            )}
          </View>
          {nuking === e.id && owner && (
            <DeleteForeverConfirm entity={e}
              onDone={() => {
                // only its own card: another may be open by now
                setNuking((n) => n === e.id ? null : n);
                qc.invalidateQueries({ queryKey: ["biz-summary"] });
              }}
              onCancel={() => setNuking(null)} />
          )}
        </View>
      ))}
    </Card>
  );
}

// permanent destruction — the made-this-by-mistake case only; archiving
// is the normal way to remove a business. The typed exact name mirrors
// the web's confirm, and the server enforces the same match, so this
// gate can't be skipped. The copy states exactly what dies (per-table
// counts from the server) and what merely returns to personal.
function DeleteForeverConfirm({ entity, onDone, onCancel }: {
  entity: Entity; onDone: () => void; onCancel: () => void;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const impact = useQuery({ queryKey: ["entity-impact", entity.id],
    queryFn: () => client!.entityDeleteImpact(entity.id),
    enabled: !!client });
  const nuke = useMutation({
    mutationFn: () => client!.entityDeleteForever(entity.id, name),
    onSuccess: (r) => {
      removeFromList<{ entities: Entity[] }, Entity>(
        qc, ["biz-summary"], "entities", (x) => x.id === entity.id);
      // the accounts come back to personal and the Business door keys
      // on me.has_business; detached transactions move personal money
      invalidateAll(qc, [["accounts"], ["me"],
        ...(r.detached?.accounts || r.detached?.transactions
          ? personalKeys : [])]);
      onDone();
    },
    onError: (e) => Alert.alert("Couldn't delete", errText(e)),
  });
  const d = impact.data;
  const cnt = (x: number, w: string) => `${x} ${w}${x === 1 ? "" : "s"}`;
  const destroyed = d ? [
    cnt(d.destroyed.equity_movements, "equity movement"),
    cnt(d.destroyed.mileage_trips, "mileage trip"),
    cnt(d.destroyed.compliance_obligations, "compliance obligation"),
    cnt(d.destroyed.vendors_1099, "1099 vendor"),
    cnt(d.destroyed.members, "member"),
  ].join(", ") : "…";
  return (
    <View style={{ marginTop: 6, padding: 10, borderRadius: 8,
                   borderWidth: 1,
                   borderColor: "rgba(224,105,93,.45)" }}>
      <Text style={{ color: C.bad, fontSize: 13, fontWeight: "600" }}>
        Delete {entity.name} forever
      </Text>
      <Text style={[s.mut, { marginTop: 4 }]}>
        This permanently destroys the entity and its records —{" "}
        {destroyed}.
        {d ? ` ${cnt(d.detached.accounts, "account")} and `
          + `${cnt(d.detached.transactions, "transaction")} return to `
          + "personal — no transaction is deleted." : ""} There is no
        undo. If you might ever need these books again, archive instead:
        archiving keeps everything.
      </Text>
      <Text style={[s.mut, { marginTop: 6 }]}>
        Type {entity.name} to confirm
      </Text>
      <TextInput {...fieldA11y(`Type ${entity.name} to confirm`)}
                 style={[s.input, { marginTop: 4 }]}
                 placeholder={entity.name} placeholderTextColor={C.mut}
                 autoCapitalize="none" autoCorrect={false}
                 value={name} onChangeText={setName} />
      <View style={{ flexDirection: "row", gap: 8, marginTop: 8 }}>
        <Pressable accessibilityRole="button" style={[s.btn, { backgroundColor: C.danger,
                     opacity: name === entity.name ? 1 : 0.5 }]}
                   disabled={nuke.isPending || name !== entity.name}
                   onPress={() => nuke.mutate()}>
          <Text style={[s.btnText, { color: C.onDanger }]}>
            {nuke.isPending ? "deleting…" : "Delete forever"}
          </Text>
        </Pressable>
        <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]} onPress={onCancel}>
          <Text style={[s.btnText, { color: C.mut }]}>Cancel</Text>
        </Pressable>
      </View>
    </View>
  );
}

// ---- overview: four tiles ----
// guided setup is FINISHED when the entity has at least one assigned
// account (the web's rule) — until then the prompt offers the resume
// point. The wizard's step marks are household-wide and outlive the
// business they were written for, so they never decide this per entity.
function ContinueSetupPrompt({ entity, viewer }: {
  entity: Entity; viewer: boolean;
}) {
  const { client } = useSession();
  const router = useRouter();
  const accounts = useQuery({ queryKey: ["accounts"],
    queryFn: () => client!.accounts(), enabled: !!client && !viewer });
  if (viewer) return null;
  const assigned = (accounts.data?.accounts ?? [])
    .some((a) => a.entity_id === entity.id);
  if (assigned || !accounts.data) return null;
  return (
    <Text style={{ color: C.accent, fontSize: 13, marginHorizontal: 12,
                   marginTop: 10 }}
          onPress={() => router.push({ pathname: "/business-wizard",
            params: { resume: entity.id } } as never)}>
      Continue guided setup — assign accounts and review start-up
      costs ›
    </Text>
  );
}

/** Today on the household's clock — the day the server dates the books,
 *  the deadlines and the tax year by — with the phone's own clock only
 *  until /api/me has answered. */
function useHouseholdDay(): Date {
  const me = useMe();
  return householdDay(new Date(), me.data?.timezone);
}

function Overview({ entity }: { entity: Entity }) {
  const { client } = useSession();
  const day = useHouseholdDay();
  const year = day.getFullYear();
  // no placeholder across an entity switch: the only thing that changes
  // these keys IS the entity, and the previous one's profit, tax and
  // deadline under the new name read as its figures — "—" is honest
  const pnl = useQuery({ queryKey: ["pnl", entity.id, year],
    queryFn: () => client!.entityPnl(entity.id, year), enabled: !!client });
  const compliance = useQuery({ queryKey: ["compliance", entity.id],
    queryFn: () => client!.entityCompliance(entity.id),
    enabled: !!client });
  const est = useQuery({ queryKey: ["esttax", entity.id, year],
    queryFn: () => client!.estTax(entity.id, year), enabled: !!client });
  const sugg = useQuery({ queryKey: ["biz-suggestions", entity.id],
    queryFn: () => client!.bizSuggestions(entity.id), enabled: !!client });
  // this month's profit and the cash in the business are the P&L reply's
  // (books.period_profit by the year's own rules, books.entity_cash with
  // linked backups and hidden accounts out), as on the web; an older
  // server sends neither and the screen leaves them out
  const monthProfit = pnl.data?.this_month?.net_operating;
  const cash = pnl.data?.cash;
  const today = ymd(day);
  // "none" only from a calendar that answered: unread, it is unknown
  const deadlines = knownOr(compliance, (d) => d.obligations ?? []);
  const next = (deadlines ?? [])
    .filter((o) => o.due >= today)
    .sort((a, b) => a.due.localeCompare(b.due))[0];
  return (
    <Card>
      <View style={figureGreyed(pnl) ? { opacity: 0.55 } : undefined}>
      <KV k="Profit this year" v={m$(pnl.data?.net_operating)} />
      {monthProfit != null && (
        <Text style={s.mut}>{m$(monthProfit)} this month</Text>)}
      <KV k="Cash in the business" v={m$(cash?.total)} />
      {cash && (
        <Text style={s.mut}>
          {cash.accounts} account{cash.accounts === 1 ? "" : "s"}
        </Text>)}
      </View>
      {/* a figure that counts loan payments whole, principal included,
          says so: the server's sentence for each (an older server sends
          none) */}
      {bizPrincipalLines(pnl.data, est.data).map((line) => (
        <Text key={line} style={s.mut}>{line}</Text>))}
      <View style={figureGreyed(compliance) ? { opacity: 0.55 } : undefined}>
      <KV k="Next deadline"
          v={deadlines === null ? UNKNOWN_FIGURE
             : next ? mmddyy(next.due) : "none"} />
      </View>
      {est.data !== undefined && (
        <Text style={s.mut}>
          {m$(est.data.next_payment ?? est.data.quarterly)} est. quarterly
        </Text>)}
      {(() => {
        // the endpoint's real COUNT, as on the web — never the length of
        // the capped page it returned, which would stick at the page size
        const n = knownOr(sugg, (d) =>
          (d as { unclassified?: number }).unclassified);
        return (
          <>
            <KV k="Needs attention"
                v={n === null ? UNKNOWN_FIGURE : String(n)}
                tone={n ? "warn" : "mut"} />
            {n !== null && (
              <Text style={s.mut}>
                {n === 0 ? "nothing outstanding"
                  : "unclassified transactions"}
              </Text>)}
          </>
        );
      })()}
      {/* each read the figures come from says so in place when it failed */}
      {pnl.data === undefined && pnl.isError && (
        <FailedLine q={pnl} what="this year's profit and cash" />)}
      {compliance.data === undefined && compliance.isError && (
        <FailedLine q={compliance} what="the filing deadlines" />)}
      {est.data === undefined && est.isError && (
        <FailedLine q={est} what="the tax estimate" />)}
      {sugg.data === undefined && sugg.isError && (
        <FailedLine q={sugg} what="the review queue" />)}
    </Card>
  );
}

// ---- Schedule C review queue ----
function ReviewQueue({ entityId, ro }: {
  entityId: string; ro: boolean;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  const sugg = useQuery({ queryKey: ["biz-suggestions", entityId],
    queryFn: () => client!.bizSuggestions(entityId), enabled: !!client });
  const [pickFor, setPickFor] = useState<string | null>(null);
  type Sugg = NonNullable<typeof sugg.data> & { unclassified?: number };
  const classify = useMutation({
    mutationFn: ({ txnId, bucket, line }:
        { txnId: string; bucket: string; line?: string }) =>
      client!.bizClassify(entityId, txnId,
        { bucket, sched_c_line: line }),
    onSuccess: (_r, v) => {
      // the accepted row leaves the queue in this frame; the refetch
      // refills the 25-row window behind it
      qc.setQueryData<Sugg>(["biz-suggestions", entityId], (o) => o && {
        ...o,
        suggestions: o.suggestions.filter((x) => x.txn_id !== v.txnId),
        unclassified: Math.max(
          0, (o.unclassified ?? o.suggestions.length) - 1),
      });
      invalidateAll(qc, [...costFigureKeys(entityId), ["biztxns", entityId]]);
    },
    onError: (e) => Alert.alert("Couldn't classify", errText(e)),
  });
  // only the row in flight is held, not all 25 Accept buttons
  const busyRow = (id: string) =>
    classify.isPending && classify.variables?.txnId === id;
  const d = sugg.data;
  // a failed queue is not an empty one: the web's card, with the reason
  if (!d)
    return sugg.isError ? (
      <Card>
        <H>Schedule C review</H>
        <FailedLine q={sugg} what="the review queue" />
      </Card>
    ) : null;
  const total = (d as { unclassified?: number }).unclassified
    ?? d.suggestions.length;
  return (
    <Card>
      <H>
        Schedule C review{" "}
        {total > 0 && (
          <Text style={[s.mut, { fontWeight: "400" }]}>
            — {total} to go
          </Text>
        )}
      </H>
      {d.suggestions.length === 0 ? (
        <Text style={s.mut}>
          Nothing to review — every business transaction has a line.
        </Text>
      ) : (
        <Text style={s.mut}>
          Nothing is filed automatically. Accept a suggestion or pick a
          different line; a wrong line is a wrong number on your return.
        </Text>
      )}
      {d.suggestions.slice(0, 25).map((x) => (
        <View key={x.txn_id} style={s.row}>
          <View style={{ flex: 1 }}>
            <View style={{ flexDirection: "row", alignItems: "center",
                           gap: 6 }}>
              <Text style={{ color: C.text, fontSize: 13,
                             fontWeight: "600", flexShrink: 1 }}
                    numberOfLines={1}>{x.payee}</Text>
              {/* learned: the owner's own earlier line for this vendor;
                  a kind: the built-in list of business kinds (the bank's
                  category is never a source) */}
              {(x as { source?: string | null }).source === "merchant"
                ? <Pill text="learned" tone="good" />
                : (x as { source?: string | null }).source === "kind"
                  ? <Pill text={(x as { kind_label?: string | null })
                      .kind_label ?? "suggested"} tone="warn" />
                  : (x as { source?: string | null }).source === "category"
                    ? <Pill text="guess" tone="warn" /> : null}
            </View>
            <Text style={s.mut}>
              {(x as { date?: string }).date
                ? `${mmddyy((x as { date: string }).date)} · ` : ""}
              {money(x.amount)}
              {x.suggested_line ? ` → ${x.suggested_line}` : ""}
            </Text>
            {pickFor === x.txn_id && (
              <View style={{ flexDirection: "row", flexWrap: "wrap",
                             gap: 4, marginTop: 4 }}>
                {d.lines.map((ln) => (
                  <Pressable accessibilityRole="button" key={ln}
                             style={[s.chip,
                               x.suggested_line === ln && s.chipOn]}
                             disabled={busyRow(x.txn_id)}
                             onPress={() => { setPickFor(null);
                               classify.mutate({ txnId: x.txn_id,
                                 bucket: x.suggested_bucket, line: ln });
                             }}>
                    <Text style={{ color: C.mut, fontSize: 11 }}>
                      {ln}
                    </Text>
                  </Pressable>
                ))}
              </View>
            )}
          </View>
          {!ro && (<>
            <Pressable accessibilityRole="button" style={[s.sBtn,
                         (busyRow(x.txn_id) || !x.suggested_line)
                           && { opacity: 0.5 }]}
                       disabled={busyRow(x.txn_id) || !x.suggested_line}
                       onPress={() => classify.mutate({
                         txnId: x.txn_id, bucket: x.suggested_bucket,
                         line: x.suggested_line ?? undefined })}>
              <Text style={{ color: C.text, fontSize: 12,
                             fontWeight: "600" }}>Accept</Text>
            </Pressable>
            <Text style={{ color: C.accent, fontSize: 12, padding: 4 }}
                  onPress={() => setPickFor(
                    pickFor === x.txn_id ? null : x.txn_id)}>
              line ▾
            </Text>
          </>)}
        </View>
      ))}
      {d.suggestions.length > 25 && (
        <Text style={s.mut}>
          Showing 25 of {total} — the list refills as you go.
        </Text>
      )}
    </Card>
  );
}

// ---- the flagged-on-personal-cards ledger ----
function FlaggedLedger() {
  const { client } = useSession();
  const viewer = useViewer();
  // the worksheet as a file is the owner's to take: the door refuses a
  // member or a viewer, so neither gets the button (web: isOwner)
  const owner = useOwner();
  const qc = useQueryClient();
  const router = useRouter();
  const [year, setYear] = useState<number | undefined>(undefined);
  // render window over the fetched rows (the web renders all of them; a
  // phone list grows on demand) — items.tsx's show-more pattern
  const [rowLimit, setRowLimit] = useState(40);
  // …and the FETCH is capped too: the server ships 500 rows by default,
  // 1000 at most, while `count` spans the whole scope. Growing only the
  // render window would stop dead at 500 and send a tenant with more to
  // the CSV, so the fetch widens once, as the web's does.
  const [limit, setLimit] = useState(500);
  const q = useQuery({ queryKey: ["business", year ?? "all", limit],
    queryFn: () => client!.business(year, limit), enabled: !!client,
    // a year chip swaps the key; keep the card up instead of collapsing
    placeholderData: (prev) => prev });
  type Row = BizData["rows"][number];
  // every row an unflag is in flight for, not only the last one asked: a
  // row whose request is out stays greyed, so it cannot be sent twice
  const [unflagging, setUnflagging] = useState<ReadonlySet<string>>(
    () => new Set());
  const markUnflagging = (id: string, on: boolean) =>
    setUnflagging((s) => {
      const next = new Set(s);
      if (on) next.add(id); else next.delete(id);
      return next;
    });
  const unflag = useMutation({
    mutationFn: (t: Row) => client!.bizFlag(t.id, false),
    onMutate: (t) => markUnflagging(t.id, true),
    onSettled: (_r, _e, t) => markUnflagging(t.id, false),
    onSuccess: (_r, t) => {
      // the row leaves every cached view whose year holds it at once —
      // the total and count with it — instead of after the refetch; a
      // view of another year keeps its figures (the cache is persisted,
      // so a wrong one would outlive the session)
      for (const [key, o] of qc.getQueriesData<BizData>(
          { queryKey: ["business"] })) {
        if (!o || !Array.isArray(o.rows)) continue;
        const scope = key[1];
        qc.setQueryData<BizData>(key, bizViewWithout(
          o, typeof scope === "number" ? scope : "all", t));
      }
      qc.invalidateQueries({ queryKey: ["business"] });
      qc.invalidateQueries({ queryKey: ["transactions"], refetchType: "none" });
    },
    onError: (e) => Alert.alert("Unflag failed", errText(e)),
  });
  const { mutate: unflagMutate } = unflag;
  const unflagRow = useCallback((t: Row) => unflagMutate(t),
                                [unflagMutate]);
  const openRow = useCallback((t: Row) => {
    // a flagged-business row is not a whole ledger row (it lacks the
    // flags and receipt fields), so it is not handed over: the
    // transaction screen reads the whole row from the server by its id
    router.push({ pathname: "/txn", params: { id: t.id } } as never);
  }, [router]);
  const d = q.data;
  return (
    <Card>
      <H>Flagged on personal cards</H>
      <Text style={s.mut}>
        the biz tag from Transactions — separate from the entity&apos;s
        own books; import them to merge
      </Text>
      {d && d.years.length > 0 && (
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6,
                       marginTop: 4 }}>
          <Pressable accessibilityRole="button" style={[s.chip, !year && s.chipOn]}
                     onPress={() => setYear(undefined)}>
            <Text style={{ color: !year ? C.text : C.mut,
                           fontSize: 11 }}>all years</Text>
          </Pressable>
          {d.years.map((y) => (
            <Pressable accessibilityRole="button" key={y} style={[s.chip, year === y && s.chipOn]}
                       onPress={() => setYear(y)}>
              <Text style={{ color: year === y ? C.text : C.mut,
                             fontSize: 11 }}>{y}</Text>
            </Pressable>
          ))}
        </View>
      )}
      {d && (
        <Text style={{ color: C.text, fontSize: 13, marginTop: 4 }}>
          <Text style={{ fontWeight: "700" }}>{m$(d.total)}</Text>
          {" across "}{d.count} transaction{d.count === 1 ? "" : "s"}
          {year ? ` in ${year}` : ""}
        </Text>
      )}
      {d && d.rows.length === 0 && (
        <Text style={s.mut}>
          Nothing flagged{year ? ` in ${year}` : ""} — hit the biz
          button on any transaction.
        </Text>
      )}
      {/* while another year's rows stand in they are dimmed and not
          tappable — a tap would open or unflag a row of the wrong year */}
      <View pointerEvents={q.isPlaceholderData ? "none" : "auto"}
            style={q.isPlaceholderData ? { opacity: 0.5 } : null}>
      {(d?.rows ?? []).slice(0, rowLimit).map((t) => (
        <FlaggedRow key={t.id} t={t} viewer={viewer}
                    pending={unflagging.has(t.id)}
                    onOpen={openRow} onUnflag={unflagRow} />
      ))}
      </View>
      {d && (d.rows.length > rowLimit
             || (d.count > d.rows.length && limit < 1000)) && (
        <Text style={{ color: C.accent, fontSize: 13, marginTop: 6 }}
              onPress={() => {
                setRowLimit((n) => n + 100);
                // window caught up with what was fetched, and the scope
                // holds more — widen the fetch as well
                if (rowLimit + 100 >= d.rows.length
                    && d.count > d.rows.length && limit < 1000)
                  setLimit(1000);
              }}>
          show more ({Math.min(rowLimit, d.rows.length)} of {d.count})
        </Text>
      )}
      {/* the fetch is at the server's ceiling while `count` spans the
          whole scope — say so once the fetched rows are exhausted */}
      {d && limit >= 1000 && d.rows.length <= rowLimit
       && d.count > d.rows.length && (
        <Text style={s.mut}>
          Showing the newest {d.rows.length} of {d.count}
          {owner ? " — the CSV lists all." : "."}
        </Text>
      )}
      {owner && d && d.count > 0 && (
        <DownloadButton
          path={`/api/business/export.csv${year ? `?year=${year}` : ""}`}
          filename="business.csv" label="Download CSV" />
      )}
    </Card>
  );
}

// one ledger row, memoized: the list is a ScrollView map (a FlatList
// cannot virtualize inside the page's own ScrollView), so a "show more"
// or an unflag in flight must not re-render the hundreds already shown
const FlaggedRow = memo(function FlaggedRow({ t, viewer, pending, onOpen,
                                              onUnflag }: {
  t: BizData["rows"][number]; viewer: boolean; pending: boolean;
  onOpen: (t: BizData["rows"][number]) => void;
  onUnflag: (t: BizData["rows"][number]) => void;
}) {
  return (
    <View style={s.row}>
      <Pressable accessibilityRole="button" style={{ flex: 1 }} onPress={() => onOpen(t)}>
        <Text style={{ color: C.text, fontSize: 13,
                       fontWeight: "600" }} numberOfLines={1}>
          {t.payee}
          {t.pending ? <Text style={s.mut}>  pend</Text> : null}
        </Text>
        <Text style={s.mut} numberOfLines={1}>
          {mmddyy(t.date)} · {catLabel(t.category)}
          {t.note ? `  ✎ ${t.note}` : ""}
        </Text>
      </Pressable>
      {/* Schedule-C framing: expenses positive, refunds negative */}
      <Text style={{ color: t.amount < 0 ? C.good : C.text,
                     fontSize: 13, fontVariant: ["tabular-nums"] }}>
        {money(t.amount)}
      </Text>
      {!viewer && (
        <Text style={{ color: C.mut, fontSize: 12, padding: 4,
                       opacity: pending ? 0.5 : 1 }}
              onPress={() => !pending && onUnflag(t)}>
          unflag
        </Text>
      )}
    </View>
  );
});

// ---- books: P&L + balance sheet + equity ----
const BOOKS_PAGE = 100;

type PairingAsk = {
  movementId: string; txnId: string; state: "covers" | "repeats";
  text: string;
  /** the transfer's record is an earlier answer: "same" removes this row */
  keepsRecord?: boolean;
  /** repeats: the transfer's record the question names; another one there
   *  now refuses the answer */
  recordedId?: string | null };

/** One question about a movement recorded by hand and an owner transfer
 *  of the same amount, in the web's words: the text, and for someone who
 *  may edit the two answers. A pair that changed since the screen loaded
 *  answers 409 and the screen reloads to show what it is now. */
function PairingQuestion({ entityId, ask, ro, onDone }:
  { entityId: string; ask: PairingAsk; ro: boolean; onDone: () => void }) {
  const { client } = useSession();
  const [yes, no] = bizPairingAnswers(ask.state, ask.keepsRecord);
  const answer = useMutation({
    mutationFn: (a: "same" | "separate") => client!.equityPairingAnswer(
      entityId, ask.movementId,
      { txn_id: ask.txnId, expect: ask.state, answer: a,
        recorded_id: ask.recordedId ?? null }),
    onError: (e) => Alert.alert("Couldn't save the answer", errText(e)),
    onSettled: onDone,
  });
  return (
    <View style={{ gap: 4, marginTop: 4 }}>
      <Text style={{ color: C.text, fontSize: 12 }}>{ask.text}</Text>
      {!ro && (
        <View style={{ flexDirection: "row", gap: 6, flexWrap: "wrap" }}>
          {([["same", yes], ["separate", no]] as const).map(([a, label]) => (
            <Pressable accessibilityRole="button" key={a}
                       style={[s.chip, answer.isPending && { opacity: 0.5 }]}
                       disabled={answer.isPending}
                       onPress={() => answer.mutate(a)}>
              <Text style={{ color: C.text, fontSize: 11 }}>{label}</Text>
            </Pressable>
          ))}
        </View>
      )}
    </View>
  );
}

/** The interest part of one loan payment, read off the lender's statement:
 *  only that much of the payment is a cost. Blank forgets it. The text
 *  goes to the server as typed, which reads and judges it. */
function InterestBox({ entityId, txn, onSaved }:
  { entityId: string; txn: BizTxn; onSaved: () => void }) {
  const { client } = useSession();
  const stored = txn.interest_amount != null
    ? txn.interest_amount.toFixed(2) : "";
  const [v, setV] = useState(stored);
  const save = useMutation({
    mutationFn: () => client!.bizClassify(entityId, txn.id,
      { bucket: txn.bucket ?? bizShownBucket(txn),
        interest_amount: v.trim() }),
    onSuccess: onSaved,
    onError: (e) => Alert.alert("Couldn't save the interest", errText(e)),
  });
  const saveOnce = useSingleFlight(save);
  return (
    <View style={{ flexDirection: "row", alignItems: "center", gap: 6,
                   marginTop: 4 }}>
      <Text style={s.mut}>Interest</Text>
      <TextInput {...fieldA11y(`Interest part of the payment to ${txn.payee}`)}
                 style={[s.input, { width: 90 }]}
                 keyboardType="decimal-pad" value={v} onChangeText={setV} />
      {v.trim() !== stored && (
        <Text accessibilityRole="button"
              style={{ color: save.isPending ? C.mut : C.accent,
                       fontSize: 12, padding: 4 }}
              onPress={save.isPending ? undefined : () => saveOnce()}>
          save
        </Text>
      )}
    </View>
  );
}

function Books({ entity, ro }: { entity: Entity; ro: boolean }) {
  const { client } = useSession();
  const qc = useQueryClient();
  // the books as a file are the owner's to take (web: isOwner)
  const owner = useOwner();
  const day = useHouseholdDay();
  const now = day.getFullYear();
  const [year, setYear] = useState<number | undefined>(now);
  // a year chip swaps the key; the P&L line stays up meanwhile — but
  // only the SAME entity's: another entity's figures under this name
  // would read as its own
  const pnl = useQuery({ queryKey: ["pnl", entity.id, year ?? "all"],
    queryFn: () => client!.entityPnl(entity.id, year),
    enabled: !!client,
    placeholderData: (prev, q) =>
      q?.queryKey[1] === entity.id ? prev : undefined });
  const txns = useQuery({ queryKey: ["biztxns", entity.id, year ?? "all"],
    queryFn: () => client!.bizTxns(entity.id, year),
    enabled: !!client && year !== undefined,
    placeholderData: (prev, q) =>
      q?.queryKey[1] === entity.id ? prev : undefined });
  // 'all' is fetched a page at a time: the whole history in one reply is
  // the slow part. Still under the "biztxns" prefix so every invalidation
  // reaches it.
  const allTxns = useInfiniteQuery({
    queryKey: ["biztxns", entity.id, "all", "pages"],
    queryFn: ({ pageParam }) =>
      client!.bizTxnsPage(entity.id, pageParam, BOOKS_PAGE),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const got = pages.reduce((n, pg) => n + pg.transactions.length, 0);
      return typeof last.total === "number" && last.transactions.length > 0
        && got < last.total ? got : undefined;
    },
    enabled: !!client && year === undefined,
  });
  const [shown, setShown] = useState(BOOKS_PAGE);
  useEffect(() => { setShown(BOOKS_PAGE); }, [year]);
  const bs = useQuery({ queryKey: ["balancesheet", entity.id],
    queryFn: () => client!.balanceSheet(entity.id), enabled: !!client });
  const equity = useQuery({ queryKey: ["equity", entity.id],
    queryFn: () => client!.entityEquity(entity.id), enabled: !!client });
  const [bucketFor, setBucketFor] = useState<string | null>(null);
  // a row bucketed here with no line stays in Schedule C review; the
  // line is offered on the row too, from the closed list the review
  // queue reads (the same cache entry)
  const [lineFor, setLineFor] = useState<string | null>(null);
  // a row that has a line keeps the picker, so a line saved by mistake
  // can be changed or cleared (the web's Books table, same rule)
  const lineEditable = (x: BizTxn) =>
    bizNeedsLine(x) || (x.amount > 0 && !!x.sched_c_line);
  const lineList = useQuery({ queryKey: ["biz-suggestions", entity.id],
    queryFn: () => client!.bizSuggestions(entity.id), enabled: !!client });
  type TxnList = { transactions: BizTxn[] };
  // the bucket label is a pure field on the row: flip it in every cached
  // year view up front, put it back if the server refuses, and refetch
  // only the figures that derive from it (P&L, estimated tax)
  // a line goes with the bucket only when one is picked on the row: a
  // bucket change alone leaves any line the server holds as it is
  const classify = useMutation({
    // `line` undefined leaves the stored line alone; null clears it (the
    // body names the key, which the server reads as "set this line")
    mutationFn: ({ txnId, bucket, line }:
        { txnId: string; bucket: string; line?: string | null;
          loan?: boolean }) =>
      client!.bizClassify(entity.id, txnId,
        line !== undefined ? { bucket, sched_c_line: line } : { bucket }),
    onMutate: async ({ txnId, bucket, line }) => {
      await qc.cancelQueries({ queryKey: ["biztxns", entity.id] });
      const prev = qc.getQueriesData<TxnList>(
        { queryKey: ["biztxns", entity.id] });
      const flip = (rows: BizTxn[]) => rows.map((x) =>
        x.id === txnId ? { ...x, bucket, effective_bucket: bucket,
                           ...(line !== undefined
                             ? { sched_c_line: line } : {}) } : x);
      // the prefix holds both a year's list and the paged 'all' view
      patchQueries<TxnList | InfiniteData<TxnList>>(
        qc, ["biztxns", entity.id], (o) => "pages" in o
          ? { ...o, pages: o.pages.map((pg) => ({
              ...pg, transactions: flip(pg.transactions) })) }
          : { ...o, transactions: flip(o.transactions) });
      return { prev };
    },
    onSuccess: (_r, { loan }) => {
      // on a loan payment the line decides whether it is said to include
      // principal (a lease does not), which the other figures repeat
      if (loan) { interestSaved(); return; }
      // a bucket or line set here moves the row in or out of review, and
      // every figure its cost is in
      invalidateAll(qc, costFigureKeys(entity.id));
    },
    onError: (e, _v, ctx) => {
      for (const [k, v] of ctx?.prev ?? []) qc.setQueryData(k, v);
      Alert.alert("Couldn't classify", errText(e));
    },
  });
  // A loan payment's interest moves every figure its cost is in, and the
  // server words the row, so nothing is flipped up front: all of them are
  // read again, the paged list too.
  const interestSaved = () => {
    invalidateAll(qc, [...costFigureKeys(entity.id),
                       ["biztxns", entity.id]]);
  };
  const [eqKind, setEqKind] = useState("contribution");
  const [eqAmt, setEqAmt] = useState("");
  const [eqDate, setEqDate] = useState(ymd(day));
  const [eqForm, setEqForm] = useState("");
  const [eqErr, setEqErr] = useState<string | null>(null);
  // a saved movement that a nearby transfer of the same amount may be is
  // asked about at once, under the form
  const [justSaved, setJustSaved] = useState<PairingAsk | null>(null);
  const answered = () => {
    setJustSaved(null);
    qc.invalidateQueries({ queryKey: ["equity", entity.id] });
    qc.invalidateQueries({ queryKey: ["balancesheet", entity.id] });
    qc.invalidateQueries({ queryKey: ["biztxns", entity.id] });
  };
  const record = useMutation({
    mutationFn: () => client!.equityRecord(entity.id,
      { kind: eqKind, amount: parseMoneyDraft(eqAmt) as number,
        date: eqDate, form: eqForm || undefined }),
    onSuccess: (mv) => {
      setEqAmt(""); setEqForm("");
      const p = mv?.pairing;
      setJustSaved(p && mv.date ? { movementId: mv.id, txnId: p.txn_id,
        state: p.state, text: bizPairingQuestion({ state: p.state,
          kind: mv.kind, amount: mv.amount, handDate: mv.date,
          bankDate: p.date, recordedKind: p.recorded_kind }),
        keepsRecord: !!p.recorded_confirmed,
        recordedId: p.recorded_id ?? null } : null);
      // the capital account is a line on the balance sheet as well
      qc.invalidateQueries({ queryKey: ["equity", entity.id] });
      qc.invalidateQueries({ queryKey: ["balancesheet", entity.id] });
    },
    onError: (e) => Alert.alert("Couldn't record", errText(e)),
  });
  const recordOnce = useSingleFlight(record);
  type EquityView = NonNullable<typeof equity.data>;
  const eqDel = useMutation({
    mutationFn: (movementId: string) =>
      client!.equityDelete(entity.id, movementId),
    onSuccess: (_r, movementId) => {
      removeFromList<EquityView, EquityView["movements"][number]>(
        qc, ["equity", entity.id], "movements",
        (mv) => mv.id === movementId);
      qc.invalidateQueries({ queryKey: ["equity", entity.id] });
      qc.invalidateQueries({ queryKey: ["balancesheet", entity.id] });
    },
    onError: (e) => Alert.alert("Couldn't delete", errText(e)),
  });
  // an owner transfer recorded as a contribution or a draw, at the row's
  // own amount and date (the server decides which)
  const ownerTx = useMutation({
    mutationFn: (txnId: string) => client!.bizOwnerTransfer(entity.id, txnId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["equity", entity.id] });
      qc.invalidateQueries({ queryKey: ["balancesheet", entity.id] });
      qc.invalidateQueries({ queryKey: ["biztxns", entity.id] });
    },
    onError: (e) => {
      Alert.alert("Couldn't record", errText(e));
      // refused because a hand record may already be it: show the question
      qc.invalidateQueries({ queryKey: ["equity", entity.id] });
    },
  });
  const p = pnl.data;
  // offset paging over a list that changed between pages can skip a row;
  // a page whose total disagrees with the first page's says it did, so the
  // list starts over from the first page
  const pageTotals = (allTxns.data?.pages ?? []).map((pg) => pg.total);
  useEffect(() => {
    if (pageTotals.some((t) => t !== pageTotals[0]))
      qc.resetQueries({ queryKey: ["biztxns", entity.id, "all", "pages"] });
  }, [pageTotals.join(","), entity.id, qc]);
  // rows that arrive while paging can shift a later page by one; a row is
  // listed once
  const loaded: BizTxn[] = year !== undefined
    ? (txns.data?.transactions ?? [])
    : (() => {
        const seen = new Set<string>();
        return (allTxns.data?.pages ?? []).flatMap((pg) => pg.transactions)
          .filter((x) => !seen.has(x.id) && !!seen.add(x.id));
      })();
  const total = year === undefined
    ? allTxns.data?.pages[0]?.total : undefined;
  const serverPaged = typeof total === "number";
  // the costs only (the server's role): money the owner moved is listed
  // under Owner equity; an older server sends no role and every money-out
  // row stays listed as before
  const expenses = loaded.filter((x) => x.amount > 0
    && (x.role ?? "cost") === "cost");
  // a server-paged list shows every expense it has loaded; otherwise (one
  // year, or a server that sent everything) the render is capped instead
  const visible = serverPaged ? expenses : expenses.slice(0, shown);
  // the year list is disabled under 'all', where its placeholder is stale
  const dimmed = year !== undefined && txns.isPlaceholderData;
  const cap = equity.data?.capital;
  return (
    <>
      <Card>
        <View style={{ flexDirection: "row", alignItems: "center",
                       gap: 6, flexWrap: "wrap" }}>
          <H>Books &amp; P&amp;L</H>
          <View style={{ flexDirection: "row", gap: 4,
                         marginLeft: "auto" }}>
            {[undefined, now, now - 1, now - 2].map((y) => (
              <Pressable accessibilityRole="button" key={y ?? "all"}
                         style={[s.chip, year === y && s.chipOn]}
                         onPress={() => setYear(y)}>
                <Text style={{ color: year === y ? C.text : C.mut,
                               fontSize: 11 }}>
                  {y ?? "all"}
                </Text>
              </Pressable>
            ))}
          </View>
        </View>
        {/* a failed P&L or list is said in place, never just left out */}
        {!p && pnl.isError && (
          <FailedLine q={pnl} what="the profit and loss" />)}
        {(year !== undefined ? txns : allTxns).data === undefined
          && (year !== undefined ? txns : allTxns).isError && (
          <FailedLine q={year !== undefined ? txns : allTxns}
                      what="the business transactions" />)}
        {/* a new business: one line rather than a header over nothing */}
        {(year !== undefined ? txns : allTxns).isSuccess
          && loaded.length === 0 && (
          <EmptyState title={EMPTY_LINES.businessBooks} />)}
        {p && (
          <>
            <Text style={{ color: C.text, fontSize: 13, marginTop: 4 }}>
              Revenue <B>{m$(p.revenue)}</B> − Operating{" "}
              <B>{m$(p.operating_expenses)}</B> = Net{" "}
              <Text style={{ fontWeight: "700",
                             color: p.net_operating >= 0
                               ? C.good : C.bad }}>
                {m$(p.net_operating)}
              </Text>
            </Text>
            {p.organizational > 0 && (
              <Text style={s.mut}>
                Organizational (§248) {m$(p.organizational)} ·{" "}
                {m$(p.organizational_deduction.immediate)} deductible
                now.
              </Text>
            )}
            {p.startup_195 > 0 && (
              <Text style={s.mut}>
                Start-up (§195) {m$(p.startup_195)} ·{" "}
                {m$(p.startup_deduction.immediate)} now,{" "}
                {m$(p.startup_deduction.amortizable)} over 180 mo.
              </Text>
            )}
            <Text style={s.mut}>
              Estimates — confirm the tax treatment with your CPA.
            </Text>
            {/* loan payments counted whole, in the server's sentence */}
            {p.principal_note
              ? <Text style={s.mut}>{p.principal_note}</Text> : null}
            {owner && (
              <DownloadButton
                path={`/api/business/entities/${entity.id}/pnl.csv${
                  year ? `?year=${year}` : ""}`}
                filename="pnl.csv" label="Download P&L CSV" />
            )}
          </>
        )}
        {expenses.length > 0 && (
          <Text style={[s.mut, { marginTop: 6 }]}>
            Expenses only — classify each into a bucket. Revenue is
            summed into the figure above.
          </Text>
        )}
        {/* placeholder rows belong to another year: shown dimmed, not
            tappable, until the chosen year's land */}
        <View pointerEvents={dimmed ? "none" : "auto"}
              style={dimmed ? { opacity: 0.5 } : null}>
        {visible.map((x) => (
          <View key={x.id} style={s.row}>
            <View style={{ flex: 1 }}>
              <Text style={{ color: C.text, fontSize: 13 }}
                    numberOfLines={1}>
                {x.payee}
                {x.note ? <Text style={s.mut}>  ✎ {x.note}</Text> : null}
              </Text>
              <Text style={s.mut}>
                {x.date ? mmddyy(x.date) : "·"} · {money(x.amount)}
              </Text>
              {bizLoanWords(x, money)
                ? <Text style={s.mut}>{bizLoanWords(x, money)}</Text>
                : null}
              {!ro && x.loan_payment
                ? <InterestBox key={x.interest_amount ?? ""}
                    entityId={entity.id} txn={x} onSaved={interestSaved} />
                : null}
              {bucketFor === x.id && !ro && (
                <View style={{ flexDirection: "row", flexWrap: "wrap",
                               gap: 4, marginTop: 4 }}>
                  {BUCKETS.map(([v, l]) => (
                    <Pressable accessibilityRole="button" key={v}
                               style={[s.chip,
                                 !bizUnchosen(x) && bizShownBucket(x) === v
                                 && s.chipOn]}
                               disabled={classify.isPending
                                 && classify.variables?.txnId === x.id}
                               onPress={() => { setBucketFor(null);
                                 classify.mutate({ txnId: x.id,
                                                   bucket: v }); }}>
                      <Text style={{ color: C.mut, fontSize: 11 }}>
                        {l}
                      </Text>
                    </Pressable>
                  ))}
                </View>
              )}
              {lineFor === x.id && !ro && lineEditable(x) && (
                <View style={{ flexDirection: "row", flexWrap: "wrap",
                               gap: 4, marginTop: 4 }}>
                  {(lineList.data?.lines ?? []).map((ln) => (
                    <Pressable accessibilityRole="button" key={ln}
                               style={[s.chip,
                                 x.sched_c_line === ln && s.chipOn]}
                               disabled={classify.isPending
                                 && classify.variables?.txnId === x.id}
                               onPress={() => { setLineFor(null);
                                 if (ln !== x.sched_c_line)
                                   classify.mutate({ txnId: x.id,
                                     bucket: x.bucket ?? "operating",
                                     line: ln, loan: x.loan_payment }); }}>
                      <Text style={{ color: C.mut, fontSize: 11 }}>
                        {ln}
                      </Text>
                    </Pressable>
                  ))}
                  {x.sched_c_line ? (
                    <Pressable accessibilityRole="button" style={s.chip}
                               disabled={classify.isPending
                                 && classify.variables?.txnId === x.id}
                               onPress={() => { setLineFor(null);
                                 classify.mutate({ txnId: x.id,
                                   bucket: x.bucket ?? "operating",
                                   line: null, loan: x.loan_payment }); }}>
                      <Text style={{ color: C.bad, fontSize: 11 }}>
                        clear line
                      </Text>
                    </Pressable>
                  ) : null}
                </View>
              )}
              {!ro && x.sched_c_line ? (
                <Text style={s.mut} numberOfLines={1}>
                  {x.sched_c_line}
                </Text>
              ) : null}
            </View>
            {!ro && lineEditable(x) && (
              <Text style={{ color: C.accent, fontSize: 12, padding: 4 }}
                    onPress={() => setLineFor(
                      lineFor === x.id ? null : x.id)}>
                line ▾
              </Text>
            )}
            <Text style={{ color: ro ? C.mut : C.accent, fontSize: 12 }}
                  onPress={ro ? undefined
                    : () => setBucketFor(
                        bucketFor === x.id ? null : x.id)}>
              {(BUCKETS.find(([v]) => v === bizShownBucket(x))
                ?.[1] ?? bizShownBucket(x))}
              {/* a row nobody classified counts in its default bucket,
                  which it names as not chosen (as on the web) */}
              {bizUnchosen(x) ? " (not chosen)" : ""}{ro ? "" : " ▾"}
            </Text>
          </View>
        ))}
        </View>
        {!serverPaged && expenses.length > shown && (
          <Text style={[s.mut, { marginTop: 6 }]}>
            Showing {shown} of {expenses.length}{"  "}
            <Text style={{ color: C.accent }}
                  onPress={() => setShown(shown + BOOKS_PAGE)}>
              show more</Text>
          </Text>
        )}
        {/* the count is transactions, revenue included — the list shows
            the expenses among them */}
        {serverPaged && allTxns.hasNextPage && (
          <Text style={[s.mut, { marginTop: 6 }]}>
            Showing the newest {loaded.length} of {total} transactions{"  "}
            <Text style={{ color: C.accent }}
                  onPress={allTxns.isFetchingNextPage ? undefined
                    : () => { allTxns.fetchNextPage(); }}>
              show more</Text>
          </Text>
        )}
      </Card>

      {/* a failed balance sheet keeps the card's place */}
      {!bs.data && bs.isError && (
        <Card>
          <H>Balance sheet</H>
          <FailedLine q={bs} what="the balance sheet" />
        </Card>
      )}
      {bs.data && (
        <Card>
          <H>Balance sheet</H>
          {bs.data.assets.length === 0
            && bs.data.liabilities.length === 0 ? (
            <Text style={s.mut}>
              Assign a business bank or credit account and its balances
              show up here as assets and liabilities.
            </Text>
          ) : (
            <>
              <Text style={{ color: C.text, fontSize: 13 }}>
                Assets <B>{m$(bs.data.total_assets)}</B> − Liabilities{" "}
                <B>{m$(bs.data.total_liabilities)}</B> = Net{" "}
                <B>{m$(bs.data.net)}</B> · Capital account{" "}
                <B>{m$(bs.data.capital_account)}</B>
                {bizQuestionsNote(bs.data.questions)
                  ? <Text style={{ color: C.accent }}>
                      {" "}{bizQuestionsNote(bs.data.questions)}</Text>
                  : null}
                {bs.data.household_capital != null
                  && bs.data.household_share_pct != null
                  ? <> · your capital account ({bs.data.household_share_pct}% owner){" "}
                      <B>{m$(bs.data.household_capital)}</B></>
                  : null}
              </Text>
              {bs.data.principal_note
                ? <Text style={s.mut}>{bs.data.principal_note}</Text> : null}
              {(bs.data.reconcile ?? []).map((line) => (
                <Text key={line} style={s.mut}>{line}</Text>))}
              <Text style={s.mut}>
                Snapshot from business account balances — not
                double-entry books.
              </Text>
            </>
          )}
        </Card>
      )}

      <Card>
        <H>Owner equity</H>
        {equity.data === undefined && equity.isError && (
          <FailedLine q={equity} what="the owner equity" />)}
        {cap && (
          <Text style={{ color: C.text, fontSize: 13 }}>
            Capital account:{" "}
            <Text style={{ fontWeight: "700",
                           color: cap.capital_balance >= 0
                             ? C.good : C.bad }}>
              {m$(cap.capital_balance)}
            </Text>
            <Text style={s.mut}>
              {" "}(contributions {m$(cap.contributions)}
              {(cap.paid_personally ?? 0) > 0
                ? `, ${m$(cap.paid_personally ?? 0)} of it costs paid personally`
                : ""}
              {cap.net_income != null
                ? ` + retained earnings ${m$(cap.net_income)}` : ""}
              {" "}− draws{" "}
              {m$(cap.draws + cap.distributions)})
              {cap.reimbursements > 0
                ? ` · reimbursements ${m$(cap.reimbursements)}` : ""}
              {cap.household_capital != null
                && cap.household_share_pct != null
                ? ` · your capital account (${cap.household_share_pct}% owner): ${
                    m$(cap.household_capital)}` : ""}
            </Text>
            {bizQuestionsNote(cap.questions)
              ? <Text style={{ color: C.accent }}>
                  {" "}{bizQuestionsNote(cap.questions)}</Text>
              : null}
            {/* records the bank's withdrawal left out, which no question
                asks about: the server's sentence (none from an older one) */}
            {cap.withdrawn_note
              ? <Text style={s.mut}>{" · "}{cap.withdrawn_note}</Text>
              : null}
            {/* its retained earnings count loan payments whole */}
            {cap.principal_note
              ? <Text style={s.mut}>{"\n"}{cap.principal_note}</Text>
              : null}
          </Text>
        )}
        {(equity.data?.owner_transfers ?? []).length > 0 && (
          <Text style={[s.mut, { marginTop: 6 }]}>
            Money you moved in or out — not business income or expenses
          </Text>
        )}
        {(equity.data?.owner_transfers ?? []).map((t) => (
          <View key={t.txn_id} style={[s.row, { flexWrap: "wrap" }]}>
            <Text style={[s.mut, { width: 60 }]}>
              {t.date ? mmddyy(t.date) : "·"}
            </Text>
            <Text style={{ color: C.text, fontSize: 13, flex: 1 }}>
              {t.payee}
              <Text style={s.mut}>
                {` · ${money(Math.abs(t.amount))} ${
                  t.role === "owner_in" ? "in" : "out"}`}
              </Text>
            </Text>
            {/* a movement recorded by hand may be this transfer's
                record (the server decides): never offered twice,
                asked instead; an older server names no movement */}
            {t.owner_recorded ? (
              <Text style={s.mut}>recorded as a {t.owner_recorded}</Text>
            ) : t.owner_covered?.movement_id ? (
              <View style={{ flexBasis: "100%" }}>
                <PairingQuestion entityId={entity.id} ro={ro}
                  onDone={answered} ask={{
                    movementId: t.owner_covered.movement_id,
                    txnId: t.txn_id, state: "covers",
                    text: bizPairingQuestion({ state: "covers",
                      kind: t.owner_covered.kind,
                      amount: t.owner_covered.amount ?? Math.abs(t.amount),
                      handDate: t.owner_covered.date,
                      bankDate: t.date }) }} />
              </View>
            ) : t.owner_covered ? (
              <Text style={s.mut}>
                recorded as the {t.owner_covered.kind} of{" "}
                {mmddyy(t.owner_covered.date)}</Text>
            ) : !ro ? (
              <Pressable accessibilityRole="button"
                         style={[s.chip, ownerTx.isPending
                           && ownerTx.variables === t.txn_id
                           && { opacity: 0.5 }]}
                         disabled={ownerTx.isPending}
                         onPress={() => ownerTx.mutate(t.txn_id)}>
                <Text style={{ color: C.text, fontSize: 11 }}>
                  Record as a {t.offer}
                </Text>
              </Pressable>
            ) : null}
          </View>
        ))}
        {(equity.data?.movements ?? []).map((mv) => (
          <View key={mv.id} style={s.row}>
            {/* a movement the capital figures leave out is greyed and
                says why, in the server's words; its delete stays lit */}
            <Text style={[s.mut, { width: 60 },
                          mv.not_counted ? { opacity: 0.55 } : null]}>
              {mv.date ? mmddyy(mv.date) : "·"}
            </Text>
            <View style={{ flex: 1 }}>
              <Text style={[{ color: C.text, fontSize: 13 },
                            mv.not_counted ? { opacity: 0.55 } : null]}>
                {EQUITY_KINDS.find(([v]) => v === mv.kind)?.[1] ?? mv.kind}
                {mv.form ? <Text style={s.mut}> · {mv.form}</Text> : null}
              </Text>
              {mv.not_counted ? (
                <Text style={s.mut}>{mv.not_counted}</Text>
              ) : null}
              {/* a transfer already recorded that this one repeats:
                  counted once, asked here */}
              {mv.pairing?.state === "repeats" && mv.date ? (
                <PairingQuestion entityId={entity.id} ro={ro}
                  onDone={answered} ask={{ movementId: mv.id,
                    txnId: mv.pairing.txn_id, state: "repeats",
                    keepsRecord: !!mv.pairing.recorded_confirmed,
                    recordedId: mv.pairing.recorded_id ?? null,
                    text: bizPairingQuestion({ state: "repeats",
                      kind: mv.kind, amount: mv.amount, handDate: mv.date,
                      bankDate: mv.pairing.date,
                      recordedKind: mv.pairing.recorded_kind }) }} />
              ) : null}
            </View>
            <Text style={{ color: C.text, fontSize: 13,
                           fontVariant: ["tabular-nums"],
                           opacity: mv.not_counted ? 0.55 : 1 }}>
              {money(mv.amount)}
            </Text>
            {!ro && (
              <Text style={{ color: C.mut, fontSize: 14, padding: 4,
                             opacity: eqDel.isPending
                               && eqDel.variables === mv.id ? 0.5 : 1 }}
                    accessibilityRole="button" accessibilityLabel="Delete this movement"
                    onPress={() => !eqDel.isPending
                      && Alert.alert("Delete movement",
                      "Delete this equity movement? It changes the "
                      + "capital-account balance.",
                      [{ text: "Delete", style: "destructive",
                         onPress: () => eqDel.mutate(mv.id) },
                       { text: "Cancel", style: "cancel" }])}>
                ✕
              </Text>
            )}
          </View>
        ))}
        {!ro && (
          <View style={{ gap: 6, marginTop: 8 }}>
            <View style={{ flexDirection: "row", flexWrap: "wrap",
                           gap: 6 }}>
              {EQUITY_KINDS.map(([v, l]) => (
                <Pressable accessibilityRole="button"
                           key={v} style={[s.chip, eqKind === v && s.chipOn]}
                           onPress={() => setEqKind(v)}>
                  <Text style={{ color: eqKind === v ? C.text : C.mut,
                                 fontSize: 11 }}>{l}</Text>
                </Pressable>
              ))}
            </View>
            <View style={{ flexDirection: "row", gap: 6 }}>
              <TextInput {...fieldA11y("Equity amount")} style={[s.input, { flex: 1 }]}
                         placeholder="amount" placeholderTextColor={C.mut}
                         keyboardType="decimal-pad" value={eqAmt}
                         onChangeText={setEqAmt} />
              <TextInput {...fieldA11y("Equity date (YYYY-MM-DD)")} style={[s.input, { flex: 1 }]}
                         placeholder="YYYY-MM-DD"
                         placeholderTextColor={C.mut} value={eqDate}
                         autoCapitalize="none" onChangeText={setEqDate} />
            </View>
            <View style={{ flexDirection: "row", gap: 6 }}>
              <TextInput {...fieldA11y("Form (Cash, ACH…)")} style={[s.input, { flex: 1 }]}
                         placeholder="form (Cash, ACH…)"
                         placeholderTextColor={C.mut} value={eqForm}
                         onChangeText={setEqForm} />
              <Pressable accessibilityRole="button" style={[s.btn,
                           (!eqAmt || record.isPending)
                             && { opacity: 0.5 }]}
                         disabled={!eqAmt || record.isPending}
                         onPress={() => {
                           if (!isValidYmd(eqDate)) {
                             setEqErr(DATE_ERR);
                             return;
                           }
                           if (parseMoneyDraft(eqAmt) === null) {
                             setEqErr("The amount is not a number");
                             return;
                           }
                           setEqErr(null);
                           recordOnce();
                         }}>
                <Text style={s.btnText}>record</Text>
              </Pressable>
            </View>
            {eqErr && (
              <Note bad style={{ color: C.bad, fontSize: 12 }}>{eqErr}</Note>
            )}
            {justSaved && (
              <PairingQuestion entityId={entity.id} ro={ro}
                               ask={justSaved} onDone={answered} />
            )}
          </View>
        )}
      </Card>
    </>
  );
}

function B({ children }: { children: React.ReactNode }) {
  return (
    <Text style={{ color: C.text, fontWeight: "700" }}>{children}</Text>
  );
}

// ---- tax: set-aside + estimated + 1099 + compliance ----
/** What would make a figure covering every member the household's share:
 *  the server's own rule, so the screen never asks for a mark that changes
 *  nothing (an S-corp is never split; a marked member needs every share
 *  given, together 100%). Older servers send no reason; they get the
 *  plain request to mark a member. */
function bizHouseholdHint(why: EstimatedTax["household_unavailable"]): string {
  if (why === "s_corp") return "";
  if (why === "shares_incomplete")
    return " — your member is marked \"this is us\", but every member needs an ownership share and together they must make 100% before yours can be split out";
  return " — mark your member as \"this is us\" in Settings (with every member's share given, together 100%) to see yours";
}

/** A member's share or household mark moves the estimate and the
 *  household's share of the capital account, which the Books tab's
 *  equity and balance-sheet cards both show. */
function bizMembersChanged(qc: QueryClient, entityId: string) {
  for (const k of ["entity", "esttax", "equity", "balancesheet"])
    qc.invalidateQueries({ queryKey: [k, entityId] });
}

// This year's paycheck series and the household's answer on each: the
// estimate counts a person's pay received so far only from a series said
// to be their job pay with Social Security withheld
// (specs/business-books.md, "This year's pay with Social Security
// withheld"). The question and its answers are the server's words. Web
// twin: WithheldPay in webapp/src/pages/Business.tsx.
type Series = NonNullable<EstimatedTax["paycheck_series"]>[number];
// With a year (the Income screen's by-person view) the answer is written
// for that year's series, and `holders` prints who held the answered role.
export function WithheldPay({ series, year, holders }: {
  series: Series[]; year?: number; holders?: boolean;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  // the row whose answers are on screen in the sheet
  const [asking, setAsking] = useState<Series | null>(null);
  // grouped rows the person asked to see in full
  const [all, setAll] = useState<Record<string, boolean>>({});
  // what a grouped row's answer covers is exactly what it lists now
  const shownMembers = (p: Series) =>
    (p.descriptions ?? []).length === 0 ? undefined
      : all[p.key] ? p.members_all : p.members;
  // rows whose waiting checks are listed under the note: "Count them
  // too" shows them first, and only a press with them on screen covers
  // them
  const [waiting, setWaiting] = useState<Record<string, boolean>>({});
  const save = useMutation({
    mutationFn: (v: { p: Series;
                      answer: "primary" | "spouse" | "no" | "joint";
                      members?: string[] }) =>
      client!.paycheckSeriesAnswer(v.p.key, v.answer,
                                   v.members ?? shownMembers(v.p), year),
    // refetched on a refusal too: a row whose pay folded into another
    // series since this screen loaded is gone from the list. A grouped
    // row names the members it lists: a check under a line not shown,
    // or that joined since, waits
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["esttax"] });
      // whose pay a series is moves every figure read by person; the
      // Income screen's by-person card is one of them, so it is read
      // again here and asks for no refetch of its own
      byPersonChanged(qc);
    },
    onError: (e) => Alert.alert("Not saved", errText(e)),
  });
  // the server's question and answers, as sent, one row each in a sheet:
  // a system alert keeps only three buttons on Android, and a series can
  // have four answers. Cancel, Back or a tap outside writes nothing
  const ask = (p: Series) => setAsking(p);
  return (
    <>
      {series.map((p) => {
        // the covered checks still count, so their answer shows and
        // what waits is said beside it; a server without those words
        // gets the row as not answered, so the answer is asked again
        const shown = p.uncovered_note ? p.answer
          : p.uncovered ? undefined : p.answer ?? p.suggested;
        const label = (p.answers ?? []).find((a) => a.value === shown)?.label;
        const more = !all[p.key] && !!p.descriptions_more
          && (p.descriptions ?? []).length > 0;
        // the row's tappable line and its buttons are siblings: a
        // touchable inside another one does not get its own touch
        return (
          <View key={p.key} style={{ marginTop: 4 }}>
            <Pressable onPress={() => ask(p)}
                       disabled={save.isPending} hitSlop={8}
                       accessibilityRole="button">
              <Text style={s.mut}>{p.question}</Text>
              <Text style={s.mut}>
                <Text style={{ fontWeight: "600" }}>{p.name || "A payer"}</Text>
                {/* the server's words for which employer a processor's
                    series pays for, so two employers' rows tell apart */}
                {p.employer ? ` for ${p.employer}` : ""}
                {p.account ? ` into ${p.account}` : ""}
                {p.cadence ? `, ${p.cadence}` : ""}
                {p.typical != null ? `, about ${m$(p.typical)}` : ""}
              </Text>
              {/* a grouped row lists every description it holds, so the
                  answer is for checks the person can see */}
              {(p.descriptions ?? []).length > 0
                ? <>
                    {[...(p.descriptions ?? []),
                      ...(all[p.key] ? p.descriptions_rest ?? [] : [])
                    ].map((d, i) => (
                      <Text key={i} style={[s.mut, { fontSize: 11 }]}>
                        {d.text} ({d.count === 1 ? "1 check"
                                                 : `${d.count} checks`})</Text>))}
                    {all[p.key]
                      ? (p.descriptions_hidden
                        ? <Text style={[s.mut, { fontSize: 11 }]}>
                            {p.descriptions_hidden}</Text>
                        : null)
                      : p.descriptions_more
                        ? <Text style={[s.mut, { fontSize: 11 }]}>
                            {p.descriptions_more}</Text>
                        : null}
                  </>
                : p.description
                  ? <Text style={[s.mut, { fontSize: 11 }]}>{p.description}</Text>
                  : null}
              <Text style={{ color: C.accent, fontSize: 13 }}>
                {label ?? "Not answered"} ▾</Text>
            </Pressable>
            {/* who held the answered role, in the server's names */}
            {holders && p.holders && shown === "primary"
              ? <Text style={s.mut}>
                  Primary earner: {p.holders.primary}</Text> : null}
            {holders && p.holders && shown === "spouse"
              ? <Text style={s.mut}>Spouse: {p.holders.spouse}</Text> : null}
            {holders && p.problem === "two_people"
              ? <Text style={s.mut}>
                  This looks like two people's pay — if it is, answer
                  {" "}“two people's pay”.</Text> : null}
            {more && (p.descriptions_rest ?? []).length > 0
              ? <Pressable onPress={() => setAll({ ...all, [p.key]: true })}
                           hitSlop={8} accessibilityRole="button">
                  <Text style={{ color: C.accent, fontSize: 13 }}>
                    show all</Text>
                </Pressable>
              : null}
            {p.uncovered_note && p.answer
              ? <>
                  <Text style={s.mut}>{p.uncovered_note}</Text>
                  {/* a server that names the waiting lines: the first
                      press lists them, the next covers them with what
                      the row shows (the same answer only adds); one
                      that does not gets the row's view posted again */}
                  {waiting[p.key]
                    ? (p.uncovered_descriptions ?? []).map((d, i) => (
                      <Text key={i} style={[s.mut, { fontSize: 11 }]}>
                        {d.text} ({d.count === 1 ? "1 check"
                                                 : `${d.count} checks`})</Text>))
                    : null}
                  {p.uncovered_members === undefined
                   || p.uncovered_members.length > 0
                    ? <Pressable onPress={() => {
                                   const extra = p.uncovered_members;
                                   if (extra === undefined)
                                     save.mutate({ p, answer: p.answer! });
                                   else if (!waiting[p.key])
                                     setWaiting({ ...waiting, [p.key]: true });
                                   else save.mutate({ p, answer: p.answer!,
                                     members: [...new Set(
                                       [...(shownMembers(p) ?? []),
                                        ...extra])] });
                                 }}
                                 disabled={save.isPending} hitSlop={8}
                                 accessibilityRole="button">
                        <Text style={{ color: C.accent, fontSize: 13 }}>
                          {p.uncovered_action}</Text>
                      </Pressable>
                    : null}
                </>
              : null}
          </View>
        );
      })}
      <Sheet visible={!!asking} onClose={() => setAsking(null)}
             title={asking?.question ?? ""}>
        {(asking?.answers ?? []).map((a) => (
          <Pressable key={a.value} accessibilityRole="button"
                     style={s.answerRow}
                     onPress={() => {
                       const p = asking!;
                       setAsking(null);
                       save.mutate({ p, answer: a.value });
                     }}>
            <Text style={{ color: C.text, fontSize: 15 }}>{a.label}</Text>
          </Pressable>))}
        <Pressable accessibilityRole="button" style={s.answerRow}
                   onPress={() => setAsking(null)}>
          <Text style={{ color: C.mut, fontSize: 15 }}>Cancel</Text>
        </Pressable>
      </Sheet>
    </>
  );
}

function Tax({ entity, ro, onChanged }: {
  entity: Entity; ro: boolean; onChanged: () => void;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  // gates the year-end package download (owner-only door)
  const owner = useOwner();
  const day = useHouseholdDay();
  const year = day.getFullYear();
  const est = useQuery({ queryKey: ["esttax", entity.id, year],
    queryFn: () => client!.estTax(entity.id, year), enabled: !!client });
  // the filing year the package and the 1099 list read together, so last
  // year's return can be put together in March
  const taxYears = bizTaxYears(day, entity.formation_date,
                               entity.business_start_date);
  const [taxYear, setTaxYear] = useState(
    () => bizDefaultTaxYear(day, taxYears));
  const vendors = useQuery({ queryKey: ["vendors", entity.id, taxYear],
    queryFn: () => client!.vendorList(entity.id, taxYear),
    enabled: !!client });
  const compliance = useQuery({ queryKey: ["compliance", entity.id],
    queryFn: () => client!.entityCompliance(entity.id),
    enabled: !!client });
  const [rate, setRate] =
    useState(entity.income_tax_rate != null
      ? String(entity.income_tax_rate) : "");
  const [sqft, setSqft] =
    useState(entity.home_office_sqft != null
      ? String(entity.home_office_sqft) : "");
  // what the fields held when loaded: only a field typed into since is
  // sent, so saving the rate never puts back a size changed elsewhere
  const [taxLoaded, setTaxLoaded] = useState({ rate, sqft });
  // a value that is not a number is refused here: sent, it would go out
  // as null, which the server reads as "clear" and wipes the stored one
  const saveTax = useMutation({
    mutationFn: async () => {
      const patch = numberFieldsPatch({
        income_tax_rate: { draft: rate, loaded: taxLoaded.rate,
                           label: "tax rate", percent: true },
        home_office_sqft: { draft: sqft, loaded: taxLoaded.sqft,
                            label: "home office size" } });
      if (!Object.keys(patch).length) return null;
      return client!.entityUpdate(entity.id, patch);
    },
    onSuccess: (r) => {
      if (!r) return;
      setTaxLoaded({ rate, sqft });
      putEntity(qc, r);
      qc.invalidateQueries({ queryKey: ["esttax", entity.id] });
      onChanged();
    },
    onError: (e) => Alert.alert("Couldn't save", errText(e)),
  });
  type VendorList = { vendors: Vendor[] };
  // the Switch is bound to the cached list: flip it up front, put it
  // back if the server refuses; needs_1099 is derived, so still refetch
  const mark = useMutation({
    // a toggle leaves the TIN out (the door keeps the one on file); only
    // the TIN field sends one, and it leaves the mark out the same way
    mutationFn: ({ merchant, reportable, tin_last4 }:
        { merchant: string; reportable?: boolean;
          tin_last4?: string | null }) =>
      client!.vendorMark(entity.id, { merchant,
        ...(reportable === undefined ? {} : { reportable }),
        ...(tin_last4 === undefined ? {} : { tin_last4 }) }),
    onMutate: async ({ merchant, reportable, tin_last4 }) => {
      setTouched((t) => t.includes(merchant) ? t : [...t, merchant]);
      await qc.cancelQueries({ queryKey: ["vendors", entity.id] });
      const key = ["vendors", entity.id, taxYear];
      const prev = qc.getQueryData<VendorList>(key);
      patchList<VendorList, Vendor>(qc, key, "vendors",
        (v) => v.merchant === merchant,
        { ...(reportable === undefined ? {} : { reportable }),
          ...(tin_last4 === undefined ? {} : { tin_last4 }) });
      return { prev, key };
    },
    onError: (e, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(ctx.key, ctx.prev);
      Alert.alert("Couldn't change", errText(e));
    },
    onSettled: () =>
      qc.invalidateQueries({ queryKey: ["vendors", entity.id] }),
  });
  const [showAllVendors, setShowAllVendors] = useState(false);
  // a row changed this visit stays on screen, so unmarking a payee under
  // the line does not make it vanish under the thumb
  const [touched, setTouched] = useState<string[]>([]);
  const [tinDraft, setTinDraft] = useState<Record<string, string>>({});
  const allVendors = vendors.data?.vendors ?? [];
  const line1099 = vendors.data?.threshold;
  // every payee carries the contractor switch, so every payee must be
  // reachable: by default each one paid at or over the 1099 line, plus any
  // already marked; the rest are one tap away
  const shownVendors = showAllVendors || line1099 == null ? allVendors
    : allVendors.filter((v) => v.paid >= line1099 || v.reportable
                               || touched.includes(v.merchant));
  const hiddenVendors = allVendors.length - shownVendors.length;
  const saveTin = (v: Vendor) => {
    const draft = tinDraft[v.merchant];
    if (draft == null || draft === (v.tin_last4 ?? "")) return;
    mark.mutate({ merchant: v.merchant, tin_last4: draft || null });
  };
  const [oTitle, setOTitle] = useState("");
  const [oDue, setODue] = useState("");
  const [oRec, setORec] = useState("yearly");
  const [oErr, setOErr] = useState<string | null>(null);
  type ObligationList = { obligations: Obligation[] };
  const addObl = useMutation({
    mutationFn: () => client!.complianceAdd(entity.id,
      { title: oTitle.trim(), due_date: oDue, recurrence: oRec }),
    onSuccess: (r, _v) => {
      // the row shows up now; the refetch brings the server's fee/url
      const row: Obligation = { id: r.id, title: oTitle.trim(), due: oDue,
        fee: null, url: null, note: null, source: "custom",
        recurrence: oRec };
      qc.setQueryData<ObligationList>(["compliance", entity.id],
        (o) => o && { ...o, obligations: [...o.obligations, row] });
      setOTitle(""); setODue("");
      qc.invalidateQueries({ queryKey: ["compliance", entity.id] });
    },
    onError: (e) => Alert.alert("Couldn't add", errText(e)),
  });
  const addOblOnce = useSingleFlight(addObl);
  const delObl = useMutation({
    mutationFn: (oblId: string) => client!.complianceDelete(entity.id, oblId),
    onSuccess: (_r, oblId) => {
      removeFromList<ObligationList, Obligation>(qc,
        ["compliance", entity.id], "obligations", (o) => o.id === oblId);
      qc.invalidateQueries({ queryKey: ["compliance", entity.id] });
    },
    onError: (e) => Alert.alert("Couldn't remove", errText(e)),
  });
  const e0 = est.data;
  // every tax of the line is $0 so far: said as "no tax", not "$0 → $0"
  const noTax = !!e0 && e0.se_tax === 0 && !e0.income_tax
    && e0.total_estimated === 0;
  // Every figure on the set-aside card is the server's
  // (selfemploy.tax_set_aside), on the estimate's footing, as on the web:
  // "Covered by" is the printed cash less the printed still to pay. An
  // older server sends none, and the card prints the estimate alone.
  const sa = e0?.set_aside;
  const share = e0?.covers === "household" && e0.household
    ? e0.household.ownership_pct : null;
  const reserve = sa?.account ?? null;
  const ringFenced = !!reserve;
  return (
    <>
      {/* a failed estimate keeps the card's place */}
      {!e0 && est.isError && (
        <Card>
          <H>Set aside for tax</H>
          <FailedLine q={est} what="the tax set-aside" />
        </Card>
      )}
      {e0 && (
        <Card>
          <H>Set aside for tax</H>
          <KV k={`Estimated for ${e0.year}`}
              v={m$(e0.total_estimated)} />
          {sa?.rate_of_profit != null && (
            <Text style={s.mut}>
              {sa.rate_of_profit}% of
              {share != null ? " your share of" : ""} profit
            </Text>
          )}
          {sa && sa.paid > 0 && (
            <Text style={s.mut}>
              {m$(sa.paid)} paid, {m$(sa.still_due)} still to pay (a
              prior-year balance paid in April counts as paid here)
            </Text>
          )}
          {sa && (
            <>
              <KV k={share != null
                       ? `Your ${share}% of ${ringFenced ? "the tax account"
                                                         : "business cash"}`
                       : ringFenced ? "In the tax account" : "Business cash"}
                  v={m$(sa.held)} />
              {reserve && (
                <Text style={s.mut}>
                  {reserve.name}
                  {reserve.mask ? ` ····${reserve.mask}` : ""}
                </Text>
              )}
              {/* a $0 estimate: the cash is not "covering" anything, so
                  it is said as what it is, in the neutral colour; the
                  claim that no tax is due is the server's alone
                  (older-server path: stands in for nothing_owed — no
                  claim either way) */}
              {e0.total_estimated === 0 ? (
                <Text style={{ color: C.text, fontSize: 13 }}>
                  {m$(sa.covered)} set aside
                  {sa.nothing_owed ? ` — ${sa.nothing_owed}` : ""}
                </Text>
              ) : (
                <KV k={sa.covered >= 0 ? "Covered by" : "Short by"}
                    v={m$(Math.abs(sa.covered))}
                    tone={sa.covered >= 0 ? "good" : "warn"} />
              )}
            </>
          )}
          {/* the estimate counts loan payments whole */}
          {e0.principal_note
            ? <Text style={s.mut}>{e0.principal_note}</Text> : null}
          {sa?.stale && (
            <Text style={{ color: C.warn, fontSize: 12 }}>
              The account nominated as this business&apos;s tax reserve
              is no longer assigned to it, so this is showing all
              business cash instead. Pick one again under Settings →
              Tax reserve.
            </Text>
          )}
          <Text style={s.mut}>
            {ringFenced
              ? "“Saved” is the balance of the account you nominated "
                + "as this business's tax reserve, so this answers "
                + "“is it ring-fenced”."
              : "“Saved” here is all business cash, so this answers "
                + "“is the money there”, not “is it ring-fenced”. "
                + "Nominate a tax account under Settings."}
            {/* the percentage is spoken of only where one is printed */}
            {sa?.rate_of_profit != null
              ? " The percentage is computed from your actual profit and "
                + "SE tax, not a flat rule of thumb." : ""}
            {" Not tax advice."}
          </Text>
        </Card>
      )}
      <Card>
        <H>Estimated taxes</H>
        {e0 && (
          <Text style={{ color: C.text, fontSize: 13, lineHeight: 19 }}>
            On <B>{m$(e0.net_profit)}</B> net
            {/* the standard mileage rate replaces the actual car costs
                the books already deducted, so those come back in first */}
            {(e0.vehicle_expenses_added_back ?? 0) > 0
              ? <> + <B>{m$(e0.vehicle_expenses_added_back)}</B> car
                  costs</> : null}
            {e0.mileage_deduction > 0
              ? <> − <B>{m$(e0.mileage_deduction)}</B> mileage</> : null}
            {e0.home_office_deduction > 0
              ? <> − <B>{m$(e0.home_office_deduction)}</B> home
                  office</> : null}
            {/* the server names what the deduction is (an older server
                does not: it read "start-up" there) */}
            {e0.startup_deduction > 0
              ? <> − <B>{m$(e0.startup_deduction)}</B>{" "}
                  {e0.startup_label ?? "start-up"}</> : null}
            {/* a loss is said as one: the sum is not "$0" (as on the
                web) */}
            {(e0.profit_before_floor ?? 0) < 0 && e0.taxable_profit === 0
              ? <>{" = "}a loss of <B>{m$(-(e0.profit_before_floor ?? 0))}</B>,
                  so <B>{m$(0)}</B> taxable ·{" "}</>
              : <>{" = "}<B>{m$(e0.taxable_profit)}</B> taxable ·{" "}</>}
            {/* an S-corp owes no SE tax: a bare $0 line would read as a
                bug, and so would "SE tax $0 → $0" */}
            {e0.se_tax_applies === false
              ? <>no self-employment tax</>
              : noTax ? <>no tax</>
              : <>SE tax <B>{m$(e0.se_tax)}</B></>}
            {!noTax && e0.income_tax != null
              ? <> + income tax <B>{m$(e0.income_tax)}</B></> : null}
            {/* the year in progress: the total is on profit so far and the
                quarterly figure is a quarter of the projected year, so
                each is labelled for what it is, as on the web */}
            {e0.annualized && e0.annualized_total != null
              ? <>{noTax ? " " : <>{" → "}<B>{m$(e0.total_estimated)}</B>
                  {" "}</>}so far this
                  year; {e0.basis === "prior_year"
                    ? "on last year's tax of " : "projected "}
                  <B>{m$(e0.annualized_total)}</B>
                  {e0.basis === "prior_year" ? "" : " for the year"},{" "}
                  <B>{m$(e0.quarterly)}</B> per quarter.</>
              : noTax ? <> for the year.</>
              : <>{" → "}<B>{m$(e0.total_estimated)}</B>/yr,{" "}
                  <B>{m$(e0.quarterly)}</B> per quarter.</>}
          </Text>
        )}
        {/* a loss: whose return it lands on, in the server's words */}
        {e0?.loss_note ? <Text style={s.mut}>{e0.loss_note}</Text> : null}
        {/* loan payments counted whole, in the server's sentence */}
        {e0?.principal_note
          ? <Text style={s.mut}>{e0.principal_note}</Text> : null}
        {/* which W-2 wages the SE tax's Social Security part starts
            after, in the server's words, as on the web (an older server
            sends none) */}
        {e0?.ss_wages_note
          ? <Text style={s.mut}>{e0.ss_wages_note}</Text> : null}
        {/* the counted wages by person, in the server's words (an older
            server sends none) */}
        {e0?.wages_by_person
          ? <Text style={s.mut}>
              Wages by person: {e0.wages_by_person.text}</Text> : null}
        {/* this year's paycheck series and whether each is job pay with
            Social Security withheld, as on the web (an older server sends
            none) */}
        {!ro && (e0?.paycheck_series ?? []).length > 0
          ? <WithheldPay series={e0?.paycheck_series ?? []} /> : null}
        <Text style={s.mut}>
          Estimate — set aside quarterly; confirm with your CPA.
          {/* the two car methods exclude each other; naming the one
              taken explains why the other figure is missing */}
          {e0?.vehicle_method === "standard_mileage"
            ? " Car costs: standard mileage." : ""}
          {e0?.vehicle_method === "actual"
            ? ((e0.mileage_logged ?? 0) > 0
                ? ` Car costs: actual costs, larger than ${m$(e0.mileage_logged ?? 0)} of logged mileage.`
                : " Car costs: actual costs.") : ""}
          {e0?.se_tax_applies === false
            ? " An S-corp's Social Security and Medicare go through payroll."
            : ""}
          {e0?.covers === "all_members"
            ? ` Covers every member of the business, not one member's share${
                bizHouseholdHint(e0.household_unavailable)}.`
            : ""}
          {e0?.covers === "household" && e0.household
            ? ` Your ${e0.household.ownership_pct}% share as ${e0.household.member_name}; the business as a whole owes ${m$(e0.business_total ?? 0)}.`
            : ""}
          {e0?.income_tax == null
            ? " Set an income-tax rate below to include income tax." : ""}
        </Text>
        {/* the year-end package moved to its own card below — this
            card is the estimate, that one is the deliverable */}
        {!ro && (
          <View style={{ flexDirection: "row", gap: 6, marginTop: 6 }}>
            <TextInput {...fieldA11y("Income-tax rate %")} style={[s.input, { flex: 1 }]}
                       placeholder="income-tax rate %"
                       placeholderTextColor={C.mut}
                       keyboardType="decimal-pad" value={rate}
                       onChangeText={setRate} />
            <TextInput {...fieldA11y("Home-office sq ft")} style={[s.input, { flex: 1 }]}
                       placeholder="home-office sq ft"
                       placeholderTextColor={C.mut}
                       keyboardType="number-pad" value={sqft}
                       onChangeText={setSqft} />
            <Pressable accessibilityRole="button" style={[s.btn, saveTax.isPending
                         && { opacity: 0.5 }]}
                       disabled={saveTax.isPending}
                       onPress={() => saveTax.mutate()}>
              <Text style={s.btnText}>save</Text>
            </Pressable>
          </View>
        )}
      </Card>
      <Card>
        <View style={{ flexDirection: "row", alignItems: "center",
                       gap: 6, flexWrap: "wrap" }}>
          <H>Year-end package</H>
          <View style={{ flexDirection: "row", gap: 4,
                         marginLeft: "auto" }}>
            {taxYears.map((y) => (
              <Pressable accessibilityRole="button" key={y}
                         style={[s.chip, taxYear === y && s.chipOn]}
                         onPress={() => setTaxYear(y)}>
                <Text style={{ color: taxYear === y ? C.text : C.mut,
                               fontSize: 11 }}>
                  {y}
                </Text>
              </Pressable>
            ))}
          </View>
        </View>
        <Text style={s.mut}>
          P&amp;L, ledger with Schedule C lines, balance sheet, 1099
          vendor totals and the mileage log — one zip for your
          accountant{owner ? "." : ", downloaded by the owner."}
        </Text>
        {/* the whole books as a file are the owner's to take: the door
            refuses a member or a viewer, so neither gets the button. The
            year chips stay — they also drive the 1099 list (web: isOwner) */}
        {owner && (
          <DownloadButton
            path={`/api/business/entities/${entity.id}/package.zip?year=${
              taxYear}`}
            filename={`year-end-${taxYear}.zip`}
            label={`Download ${taxYear} package`} />
        )}
      </Card>
      <Card>
        <H>1099 contractors · {taxYear}</H>
        <Text style={s.mut}>
          Mark who&apos;s a contractor — those paid{" "}
          {vendors.data?.threshold != null
            ? `${m$(vendors.data.threshold)}+` : "over the threshold"}{" "}
          in {taxYear} need a 1099-NEC.
          {vendors.data !== undefined && vendors.data.vendors.length === 0
            ? " No business payees yet — assign an account or "
              + "transactions to this entity first." : ""}
        </Text>
        {vendors.data === undefined && vendors.isError && (
          <FailedLine q={vendors} what="the 1099 payees" />)}
        {shownVendors.map((v) => (
          <View key={v.merchant} style={{ marginBottom: 2 }}>
          <View style={s.row}>
            <Text style={{ color: C.text, fontSize: 13, flex: 1 }}
                  numberOfLines={1}>{v.merchant}</Text>
            <Text style={{ color: C.mut, fontSize: 12 }}>
              {m$(v.paid)}
              {v.paid_by_card > 0 ? ` +${m$(v.paid_by_card)} by card` : ""}
            </Text>
            {v.needs_1099 && <Pill text="1099" tone="warn" />}
            <Switch value={v.reportable}
                    disabled={ro || (mark.isPending
                      && mark.variables?.merchant === v.merchant)}
                    accessibilityLabel={`${v.merchant} is reportable`}
                    onValueChange={(on) => mark.mutate(
                      { merchant: v.merchant, reportable: on })}
                    trackColor={{ true: C.accent, false: C.hover }}
                    thumbColor={C.text} />
          </View>
          {v.reportable && (
            <TextInput style={[s.input, { width: 120, alignSelf: "flex-end" }]}
                       accessibilityLabel={`TIN last 4 for ${v.merchant}`}
                       placeholder="TIN last 4" placeholderTextColor={C.mut}
                       keyboardType="number-pad"
                       editable={!ro}
                       value={tinDraft[v.merchant] ?? v.tin_last4 ?? ""}
                       onChangeText={(t) => setTinDraft({ ...tinDraft,
                         // a pasted full TIN keeps its LAST four digits
                         [v.merchant]: t.replace(/\D/g, "").slice(-4) })}
                       onEndEditing={() => saveTin(v)} />
          )}
          </View>
        ))}
        {allVendors.length > 0 && shownVendors.length === 0 && (
          <Text style={s.mut}>No payee is at the 1099 line yet.</Text>
        )}
        {(hiddenVendors > 0 || (showAllVendors && line1099 != null)) && (
          <Pressable accessibilityRole="button" onPress={() => setShowAllVendors(!showAllVendors)}>
            <Text style={{ color: C.accent, fontSize: 13, marginTop: 6 }}>
              {hiddenVendors > 0
                ? `${hiddenVendors} more paid under ${m$(line1099!)} · ` : ""}
              {showAllVendors ? "Show fewer"
                : `Show all (${allVendors.length})`}
            </Text>
          </Pressable>
        )}
      </Card>
      <Card>
        <H>Compliance calendar</H>
        {compliance.data === undefined ? (
          compliance.isError
            ? <FailedLine q={compliance} what="the filing deadlines" />
            : <Text style={s.mut}>Loading…</Text>
        ) : compliance.data.obligations.length === 0 ? (
          <Text style={s.mut}>
            No obligations tracked — add a filing deadline below.
          </Text>
        ) : (
          <DownloadButton
            path={`/api/business/entities/${entity.id}/compliance.ics`}
            filename="compliance.ics" label="Add to calendar (.ics)" />
        )}
        {(compliance.data?.obligations ?? []).map((o, i) => (
          <View key={o.id ?? i} style={s.row}>
            <Text style={[s.mut, { width: 60 }]}>{mmddyy(o.due)}</Text>
            <Text style={{ color: C.text, fontSize: 13, flex: 1 }}>
              {/* the URL renders only under the same https? guard the
                  web applies — the server's write guard's client half */}
              {o.url && /^https?:\/\//.test(o.url) ? (
                <Text style={{ color: C.accent }}
                      onPress={() => Linking.openURL(o.url!)}>
                  {o.title} ↗
                </Text>
              ) : o.title}
              {o.fee === 0 ? <Text style={s.mut}> · free</Text>
                : o.fee ? <Text style={s.mut}> · {money(o.fee)}</Text>
                : null}
            </Text>
            {!ro && o.id && (
              <Text style={{ color: C.mut, fontSize: 14, padding: 4,
                             opacity: delObl.isPending
                               && delObl.variables === o.id ? 0.5 : 1 }}
                    accessibilityRole="button" accessibilityLabel="Remove this deadline"
                    onPress={() => !delObl.isPending
                      && Alert.alert("Remove obligation",
                      `Remove "${o.title}" from the compliance `
                      + "calendar?",
                      [{ text: "Remove", style: "destructive",
                         onPress: () => delObl.mutate(o.id!) },
                       { text: "Cancel", style: "cancel" }])}>
                ✕
              </Text>
            )}
          </View>
        ))}
        {!ro && (
          <View style={{ gap: 6, marginTop: 6 }}>
            <TextInput {...fieldA11y("Obligation (e.g. franchise tax)")} style={s.input}
                       placeholder="obligation (e.g. franchise tax)"
                       placeholderTextColor={C.mut} value={oTitle}
                       onChangeText={setOTitle} />
            <View style={{ flexDirection: "row", gap: 6 }}>
              <TextInput {...fieldA11y("Obligation due (YYYY-MM-DD)")}
                         style={[s.input, { flex: 1 }]}
                         placeholder="due (YYYY-MM-DD)"
                         placeholderTextColor={C.mut} value={oDue}
                         autoCapitalize="none" onChangeText={setODue} />
              {(["yearly", "once"] as const).map((r) => (
                <Pressable accessibilityRole="button"
                           key={r} style={[s.chip, oRec === r && s.chipOn,
                             { alignSelf: "center" }]}
                           onPress={() => setORec(r)}>
                  <Text style={{ color: oRec === r ? C.text : C.mut,
                                 fontSize: 11 }}>
                    {r === "yearly" ? "every year" : "one-time"}
                  </Text>
                </Pressable>
              ))}
              <Pressable accessibilityRole="button" style={[s.btn,
                           (!oTitle.trim() || !oDue || addObl.isPending)
                             && { opacity: 0.5 }]}
                         disabled={!oTitle.trim() || !oDue
                                   || addObl.isPending}
                         onPress={() => {
                           if (!isValidYmd(oDue)) {
                             setOErr(DATE_ERR);
                             return;
                           }
                           setOErr(null);
                           addOblOnce();
                         }}>
                <Text style={s.btnText}>add</Text>
              </Pressable>
            </View>
            {oErr && (
              <Note bad style={{ color: C.bad, fontSize: 12 }}>{oErr}</Note>
            )}
          </View>
        )}
      </Card>
    </>
  );
}

// ---- receipts tab: mileage + itemized expenses ----

// IRS mileage rates are quoted in cents (72.5¢), and a year can carry two of
// them (2026 changed on Jul 1), so the summary names each rate that applied
// rather than a rounded blend that matches no trip.
const cents = (r: number) =>
  `${(r * 100).toFixed(1).replace(/\.0$/, "")}¢`;
function mileageRateLabel(s: { rate: number;
                               rates?: { rate: number; miles: number }[] }) {
  const rs = s.rates ?? [];
  if (rs.length > 1)
    return `(${rs.map((x) => `${x.miles} mi at ${cents(x.rate)}`).join(", ")})`;
  return `× ${cents(s.rate)}/mi`;
}

function ReceiptsTab({ entity, ro }: { entity: Entity; ro: boolean }) {
  const owner = useOwner();
  const { client } = useSession();
  const qc = useQueryClient();
  const mileage = useQuery({ queryKey: ["mileage", entity.id],
    queryFn: () => client!.mileageList(entity.id), enabled: !!client });
  const day = useHouseholdDay();
  const [mDate, setMDate] = useState(ymd(day));
  const [mMiles, setMMiles] = useState("");
  const [mPurpose, setMPurpose] = useState("");
  const [mErr, setMErr] = useState<string | null>(null);
  const addTrip = useMutation({
    mutationFn: () => client!.mileageAdd(entity.id,
      { date: mDate, miles: numberDraft(mMiles) as number,
        purpose: mPurpose || undefined }),
    onSuccess: () => {
      setMMiles(""); setMPurpose("");
      qc.invalidateQueries({ queryKey: ["mileage", entity.id] });
      // the estimate deducts the miles, so it moves with every trip
      qc.invalidateQueries({ queryKey: ["esttax", entity.id] });
    },
    onError: (e) => Alert.alert("Couldn't log", errText(e)),
  });
  const addTripOnce = useSingleFlight(addTrip);
  type MileageView = NonNullable<typeof mileage.data>;
  const delTrip = useMutation({
    mutationFn: (tripId: string) => client!.mileageDelete(entity.id, tripId),
    onSuccess: (_r, tripId) => {
      removeFromList<MileageView, MileageView["trips"][number]>(qc,
        ["mileage", entity.id], "trips", (x) => x.id === tripId);
      // the deduction summary and the estimate are recomputed server-side
      qc.invalidateQueries({ queryKey: ["mileage", entity.id] });
      qc.invalidateQueries({ queryKey: ["esttax", entity.id] });
    },
    onError: (e) => Alert.alert("Couldn't delete", errText(e)),
  });
  const now = day;
  const [tagText, setTagText] = useState("business");
  // the report is keyed on the tag; a fetch per keystroke janks the
  // card and spams the server, so the key follows the input on a delay
  const [tag, setTag] = useState("business");
  useEffect(() => {
    const id = setTimeout(() => setTag(tagText.trim()), 300);
    return () => clearTimeout(id);
  }, [tagText]);
  const [rm, setRm] = useState({ y: now.getFullYear(),
                                 m: now.getMonth() + 1 });
  const report = useQuery({
    queryKey: ["receipt-report", tag, rm.y, rm.m],
    queryFn: () => client!.receiptReport(tag, rm.y, rm.m),
    enabled: !!client,
    // keep the last rows up while the next MONTH of the same tag loads;
    // a different tag is a different report, so it starts from empty
    placeholderData: (prev, q) => q?.queryKey[1] === tag ? prev : undefined,
  });
  const shiftRm = (dir: -1 | 1) => setRm(({ y, m }) => {
    const next = m + dir;
    return next < 1 ? { y: y - 1, m: 12 }
      : next > 12 ? { y: y + 1, m: 1 } : { y, m: next };
  });
  const sum = mileage.data?.summary;
  // every trip carries a delete, so every trip must be reachable: the
  // newest few by default, the whole log one tap away
  const [showAllTrips, setShowAllTrips] = useState(false);
  const allTrips = mileage.data?.trips ?? [];
  const trips = showAllTrips ? allTrips : allTrips.slice(0, 6);
  return (
    <>
      <Card>
        <H>Mileage log</H>
        {mileage.data === undefined && mileage.isError && (
          <FailedLine q={mileage} what="the mileage log" />)}
        {sum && (
          <Text style={{ color: C.text, fontSize: 13 }}>
            {sum.miles} mi {mileageRateLabel(sum)} ={" "}
            <B>{m$(sum.deduction)}</B> deduction
            {sum.year ? ` (${sum.year})` : ""}.
          </Text>
        )}
        {trips.map((t) => (
          <View key={t.id} style={s.row}>
            <Text style={[s.mut, { width: 60 }]}>
              {t.date ? mmddyy(t.date) : "·"}
            </Text>
            <Text style={{ color: C.text, fontSize: 13, flex: 1 }}>
              {t.miles} mi{t.purpose ? ` · ${t.purpose}` : ""}
            </Text>
            {!ro && (
              <Text style={{ color: C.mut, fontSize: 14, padding: 4,
                             opacity: delTrip.isPending
                               && delTrip.variables === t.id ? 0.5 : 1 }}
                    accessibilityRole="button" accessibilityLabel="Delete this trip"
                    onPress={() => !delTrip.isPending
                      && Alert.alert("Delete trip",
                      "Delete this mileage trip?",
                      [{ text: "Delete", style: "destructive",
                         onPress: () => delTrip.mutate(t.id) },
                       { text: "Cancel", style: "cancel" }])}>
                ✕
              </Text>
            )}
          </View>
        ))}
        {allTrips.length > 6 && (
          <Pressable accessibilityRole="button" onPress={() => setShowAllTrips(!showAllTrips)}>
            <Text style={s.mut}>
              {showAllTrips ? `all ${allTrips.length} trips`
                : `the 6 most recent of ${allTrips.length} trips`}
              {" (the deduction total covers all of this year's). "}
              <Text style={{ color: C.accent }}>
                {showAllTrips ? "Show fewer" : `Show all (${allTrips.length})`}
              </Text>
            </Text>
          </Pressable>
        )}
        {!ro && (
          <View style={{ gap: 6, marginTop: 6 }}>
            <View style={{ flexDirection: "row", gap: 6 }}>
              <TextInput {...fieldA11y("Mileage date (YYYY-MM-DD)")} style={[s.input, { flex: 1 }]}
                         placeholder="YYYY-MM-DD"
                         placeholderTextColor={C.mut} value={mDate}
                         autoCapitalize="none" onChangeText={setMDate} />
              <TextInput {...fieldA11y("Miles")} style={[s.input, { width: 80 }]}
                         placeholder="miles" placeholderTextColor={C.mut}
                         keyboardType="decimal-pad" value={mMiles}
                         onChangeText={setMMiles} />
            </View>
            <View style={{ flexDirection: "row", gap: 6 }}>
              <TextInput {...fieldA11y("Trip purpose")} style={[s.input, { flex: 1 }]}
                         placeholder="purpose"
                         placeholderTextColor={C.mut} value={mPurpose}
                         onChangeText={setMPurpose} />
              <Pressable accessibilityRole="button" style={[s.btn,
                           (!mMiles || addTrip.isPending)
                             && { opacity: 0.5 }]}
                         disabled={!mMiles || addTrip.isPending}
                         onPress={() => {
                           if (!isValidYmd(mDate)) {
                             setMErr(DATE_ERR);
                             return;
                           }
                           if (numberDraft(mMiles) == null) {
                             setMErr("The miles are not a number");
                             return;
                           }
                           setMErr(null);
                           addTripOnce();
                         }}>
                <Text style={s.btnText}>log trip</Text>
              </Pressable>
            </View>
            {mErr && (
              <Note bad style={{ color: C.bad, fontSize: 12 }}>{mErr}</Note>
            )}
          </View>
        )}
      </Card>
      <Card>
        <H>Itemized expenses (receipt line items)</H>
        <Text style={s.mut}>
          Line items tagged on receipts — the itemized Schedule-C
          companion to the transaction-level list.
        </Text>
        <View style={{ flexDirection: "row", gap: 6, marginTop: 6,
                       alignItems: "center" }}>
          <TextInput {...fieldA11y("Tag for itemized expenses")} style={[s.input, { flex: 1 }]}
                     placeholder="tag" placeholderTextColor={C.mut}
                     autoCapitalize="none"
                     value={tagText} onChangeText={setTagText} />
          <Text style={{ color: C.accent, fontSize: 18, padding: 4 }}
                accessibilityRole="button" accessibilityLabel="Previous month"
                onPress={() => shiftRm(-1)}>‹</Text>
          <Text style={{ color: C.text, fontSize: 13 }}>
            {rm.m}/{rm.y}
          </Text>
          <Text style={{ color: C.accent, fontSize: 18, padding: 4 }}
                accessibilityRole="button" accessibilityLabel="Next month"
                onPress={() => shiftRm(1)}>›</Text>
        </View>
        {report.data && report.data.count === 0 && (
          <Text style={s.mut}>
            No “{tag}” line items in {rm.m}/{rm.y}.
          </Text>
        )}
        {(report.data?.rows ?? []).slice(0, 25).map((r, i) => (
          <View key={`${r.receipt_id}-${i}`}
                style={report.isPlaceholderData && { opacity: 0.5 }}>
            <View style={s.row}>
              <Text style={[s.mut, { width: 60 }]}>{mmddyy(r.date)}</Text>
              <Text style={{ color: C.text, fontSize: 13, flex: 1 }}
                    numberOfLines={1}>
                {r.payee} · {r.description}
              </Text>
              <Text style={{ color: C.text, fontSize: 13,
                             fontVariant: ["tabular-nums"] }}>
                ${r.amount.toFixed(2)}
              </Text>
            </View>
            {/* the server's words when the line may be counted twice */}
            {r.note ? (
              <Text style={[s.mut, { fontSize: 12 }]}>{r.note}</Text>
            ) : null}
          </View>
        ))}
        {report.data && report.data.count > 0 && (
          <>
            <Text style={{ color: C.text, fontSize: 13, marginTop: 4 }}>
              <B>Total: ${report.data.total.toFixed(2)}</B>
              <Text style={s.mut}> across {report.data.count} items</Text>
            </Text>
            {report.data.note ? (
              <Text style={[s.mut, { marginTop: 2 }]}>{report.data.note}</Text>
            ) : null}
            {/* the expense file is a download of the books: the door refuses
                a member or a viewer, so neither gets the button (web: isOwner) */}
            {owner && (
            <DownloadButton
              path={`/api/receipts/report?tag=${encodeURIComponent(tag)
                }&y=${rm.y}&m=${rm.m}&format=csv`}
              filename="itemized-expenses.csv" label="Download CSV" />
            )}
          </>
        )}
      </Card>
    </>
  );
}

// ---- settings tab ----
function SettingsTab({ entity, ro, onChanged, onSelect }: {
  entity: Entity; ro: boolean; onChanged: () => void;
  onSelect: (id: string) => void;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  const viewer = useViewer();
  // deleting an entity forever is the ACCOUNT's decision — owner only,
  // as on the web (the server refuses a member; the button must too)
  const owner = useOwner();
  const [editing, setEditing] = useState(false);
  const [addingEntity, setAddingEntity] = useState(false);
  const [picking, setPicking] = useState(false);
  // delete-forever confirm open (typed-name gate lives in the confirm)
  const [nuke, setNuke] = useState(false);
  const accounts = useQuery({ queryKey: ["accounts"],
    queryFn: () => client!.accounts(), enabled: !!client });
  // the summary rows carry no members — only the entity detail does
  // (the web reads the same ["entity", id] for its Members list)
  const full = useQuery({ queryKey: ["entity", entity.id],
    queryFn: () => client!.entityGet(entity.id), enabled: !!client });
  type AccountList = { accounts: Account[] };
  // assigning moves every transaction in the account between the two
  // sides, so the entity's books AND the personal aggregates refresh;
  // the "✓ assigned" / mine list flips from the patched accounts first
  const assign = useMutation({
    mutationFn: ({ id, on }: { id: string; on: boolean }) =>
      client!.accountAssignEntity(id, on ? entity.id : null),
    onSuccess: (_r, v) => {
      patchList<AccountList, Account>(qc, ["accounts"], "accounts",
        (a) => a.id === v.id, { entity_id: v.on ? entity.id : null });
      invalidateAll(qc, [["accounts"], ["biz-summary"],
                         ...bizKeys(entity.id), ...personalKeys]);
    },
    onError: (e) => Alert.alert("Couldn't change", errText(e)),
  });
  const assignBusy = (id: string) =>
    assign.isPending && assign.variables?.id === id;
  const setReserve = useMutation({
    mutationFn: (id: string | null) =>
      client!.entityUpdate(entity.id, { tax_reserve_account_id: id }),
    onSuccess: (r) => {
      putEntity(qc, r); onChanged();
      // the set-aside card's held figure is the estimate reply's
      qc.invalidateQueries({ queryKey: ["esttax", entity.id] });
    },
    onError: (e) => Alert.alert("Couldn't nominate", errText(e)),
  });
  // archive / restore return the updated Entity — the pill, the
  // read-only state and this button's label follow it at once
  const lifecycle = useMutation({
    mutationFn: (action: "archive" | "restore") => action === "archive"
      ? client!.entityArchive(entity.id) : client!.entityRestore(entity.id),
    onSuccess: (r) => { putEntity(qc, r); onChanged(); },
    onError: (e, action) => Alert.alert(
      action === "archive" ? "Couldn't archive" : "Couldn't restore",
      errText(e)),
  });
  const [memberName, setMemberName] = useState("");
  const [memberPct, setMemberPct] = useState("");
  const [memberManager, setMemberManager] = useState(false);
  const [memberHousehold, setMemberHousehold] = useState(false);
  const addMember = useMutation({
    mutationFn: () => {
      const pct = percentDraft(memberPct);
      if (pct === undefined)
        throw new Error("The ownership share is not a number");
      return client!.entityAddMember(entity.id,
        { member_name: memberName.trim(), is_manager: memberManager,
          is_household: memberHousehold,
          ...(pct !== null ? { ownership_pct: pct } : {}) });
    },
    onSuccess: (r) => {
      // every field resets, the household mark too: left on, the next
      // member added would quietly take it from this one
      setMemberName(""); setMemberPct(""); setMemberManager(false);
      setMemberHousehold(false);
      // the reply is the member row — it joins the list now
      const m0 = r as unknown as Member;
      if (m0 && typeof m0.id === "string")
        qc.setQueryData<Entity>(["entity", entity.id], (o) => o && {
          ...o, members: [...(o.members ?? []), m0] });
      bizMembersChanged(qc, entity.id);
    },
    onError: (e) => Alert.alert("Couldn't add", errText(e)),
  });
  const addMemberOnce = useSingleFlight(addMember);
  const mine = (accounts.data?.accounts ?? [])
    .filter((a) => a.entity_id === entity.id);
  const eligible = mine.filter((a) => kindIs(a, "depository"));
  const [pickQ, setPickQ] = useState("");
  const [showAll, setShowAll] = useState(false);
  const pickable = (accounts.data?.accounts ?? [])
    .filter((a) => showAll
      || (a.status !== "archived" && a.balance_current != null))
    .filter((a) => (a.name + " " + a.institution_name).toLowerCase()
      .includes(pickQ.trim().toLowerCase()))
    .sort((a, b) => (a.institution_name + a.name)
      .localeCompare(b.institution_name + b.name));
  const confirmAssign = (a: Account, on: boolean) => Alert.alert(
    on ? "Assign account" : "Unassign account",
    on
      ? `Assign ${a.name} to ${entity.name}? All its transactions `
        + "become business money and leave your personal budget."
      : `Unassign ${a.name}? Its transactions return to personal.`,
    [{ text: on ? "Assign" : "Unassign",
       onPress: () => assign.mutate({ id: a.id, on }) },
     { text: "Cancel", style: "cancel" }]);
  return (
    <>
      <Card>
        {!viewer && (
        <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
          {!ro && (
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                       onPress={() => setEditing((x) => !x)}>
              <Text style={[s.btnText, { color: C.accent }]}>
                {editing ? "Close" : "Edit details"}
              </Text>
            </Pressable>
          )}
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                       lifecycle.isPending && { opacity: 0.5 }]}
                     disabled={lifecycle.isPending}
                     onPress={() => {
                       if (entity.status === "active") {
                         // reversible, but say what it means before it
                         // happens — the point is that nothing is lost
                         Alert.alert("Archive " + entity.name + "?",
                           "Every record is kept — books, equity, "
                           + "mileage, compliance stay readable. You "
                           + "can restore any time.",
                           [{ text: "Archive",
                              onPress: () => lifecycle.mutate("archive") },
                            { text: "Cancel", style: "cancel" }]);
                       } else {
                         lifecycle.mutate("restore");
                       }
                     }}>
            <Text style={[s.btnText, { color: C.warn }]}>
              {entity.status === "active" ? "Archive" : "Restore"}
            </Text>
          </Pressable>
          {owner && (
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                     onPress={() => setNuke((x) => !x)}>
            <Text style={[s.btnText, { color: C.bad }]}>
              Delete forever…
            </Text>
          </Pressable>
          )}
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                     onPress={() => setAddingEntity((x) => !x)}>
            <Text style={[s.btnText, { color: C.mut }]}>
              + Add business
            </Text>
          </Pressable>
        </View>
        )}
        {!viewer && entity.status === "active" && (
          <Text style={[s.mut, { marginTop: 4 }]}>
            Archive keeps every record — books, equity, mileage,
            compliance stay readable, and you can restore any time.
            Delete forever is only for a business created by mistake.
          </Text>
        )}
        {nuke && owner && (
          <DeleteForeverConfirm entity={entity}
            onDone={() => { setNuke(false); onChanged(); }}
            onCancel={() => setNuke(false)} />
        )}
        {editing && !ro && (
          <EntityForm entity={entity}
                      onDone={() => { setEditing(false); onChanged(); }} />
        )}
        {addingEntity && (
          <EntityForm onDone={(created) => { setAddingEntity(false);
                                             onChanged();
                                             if (created) onSelect(created.id);
                                           }} />
        )}
      </Card>

      <Card>
        <H>Accounts</H>
        {/* unread accounts are not "No accounts yet" */}
        {accounts.data === undefined && accounts.isError && (
          <FailedLine q={accounts} what="the accounts" />)}
        {accounts.data !== undefined && <Text style={s.mut}>
          {mine.length > 0
            ? "Everything in these accounts is this business's money — "
              + "out of your personal budget."
            : "No accounts yet. Assign one and all its transactions "
              + "become this business's money."}
        </Text>}
        {mine.map((a) => (
          <View key={a.id} style={s.row}>
            <Text style={{ color: C.text, fontSize: 13, flex: 1 }}
                  numberOfLines={1}>
              {a.name} <Text style={s.mut}>{a.kind}</Text>
            </Text>
            <Text style={{ color: C.mut, fontSize: 12 }}>
              {a.balance_current != null
                ? m$(a.balance_current) : "—"}
            </Text>
            {!ro && (
              <Text style={{ color: C.mut, fontSize: 12, padding: 4,
                             opacity: assignBusy(a.id) ? 0.5 : 1 }}
                    onPress={() => !assignBusy(a.id)
                      && confirmAssign(a, false)}>
                unassign
              </Text>
            )}
          </View>
        ))}
        {!ro && (
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                       { alignSelf: "flex-start", marginTop: 6 }]}
                     onPress={() => setPicking((x) => !x)}>
            <Text style={[s.btnText, { color: C.accent }]}>
              {picking ? "Done" : "Assign an account…"}
            </Text>
          </Pressable>
        )}
        {picking && !ro && (
          <>
            <Text style={[s.mut, { marginTop: 6 }]}>
              Pick an account the business owns. All of its
              transactions — past and future — become business money
              and leave your personal budget.
            </Text>
            <TextInput {...fieldA11y("Search accounts")} style={[s.input, { marginTop: 6 }]}
                       placeholder="search accounts"
                       placeholderTextColor={C.mut} autoCapitalize="none"
                       value={pickQ} onChangeText={setPickQ} />
            <Text style={{ color: C.accent, fontSize: 12, marginTop: 4 }}
                  onPress={() => setShowAll((x) => !x)}>
              {showAll ? "hide" : "show"} closed/archived
            </Text>
            {pickable.map((a) => {
              const minea = a.entity_id === entity.id;
              const other = !!a.entity_id && !minea;
              return (
                <View key={a.id} style={s.row}>
                  <Text style={{ color: C.text, fontSize: 13, flex: 1 }}
                        numberOfLines={1}>
                    {accountLabel(a)}
                    <Text style={s.mut}>
                      {" "}{kindWords(a.kind)}
                      {a.balance_current != null
                        ? ` · ${m$(a.balance_current)}` : ""}
                    </Text>
                  </Text>
                  {other ? (
                    <Text style={s.mut}>other business</Text>
                  ) : (
                    <Text style={{ color: minea ? C.good : C.accent,
                                   fontSize: 12, padding: 4,
                                   opacity: assignBusy(a.id) ? 0.5 : 1 }}
                          onPress={() => !assignBusy(a.id)
                            && confirmAssign(a, !minea)}>
                      {minea ? "✓ assigned" : "assign"}
                    </Text>
                  )}
                </View>
              );
            })}
          </>
        )}
        <Text style={s.mut}>
          For a one-off business cost on a personal card, use the
          business flag on any transaction.
        </Text>
      </Card>

      <Card>
        <H>Tax reserve</H>
        {eligible.length === 0 ? (
          <Text style={s.mut}>
            Assign a bank account to this business first — then you can
            nominate one of them as the account its tax money sits in.
          </Text>
        ) : (
          <>
            <Text style={s.mut}>
              Nominate the account you keep this business&apos;s tax
              money in. The set-aside card then measures THAT balance
              against what you owe, instead of all business cash.
            </Text>
            {/* the web's dangling-nomination state: a reserve that is
                no longer assigned here needs re-picking, and the picker
                must say so, not just the set-aside card */}
            {entity.tax_reserve_account_id
              && !eligible.some(
                (a) => a.id === entity.tax_reserve_account_id) && (
              <Text style={{ color: C.warn, fontSize: 12 }}>
                The nominated account is no longer assigned to this
                business — re-assign that account, or pick another
                below.
              </Text>
            )}
            <View style={{ flexDirection: "row", flexWrap: "wrap",
                           gap: 6, marginTop: 6 }}>
              <Pressable accessibilityRole="button" style={[s.chip,
                           !entity.tax_reserve_account_id && s.chipOn]}
                         disabled={ro || setReserve.isPending}
                         onPress={() => setReserve.mutate(null)}>
                <Text style={{ color: C.mut, fontSize: 11 }}>
                  none — measure all business cash
                </Text>
              </Pressable>
              {eligible.map((a) => (
                <Pressable accessibilityRole="button" key={a.id}
                           style={[s.chip,
                             entity.tax_reserve_account_id === a.id
                               && s.chipOn]}
                           disabled={ro || setReserve.isPending}
                           onPress={() => setReserve.mutate(a.id)}>
                  <Text style={{ color:
                    entity.tax_reserve_account_id === a.id
                      ? C.text : C.mut, fontSize: 11 }}>
                    {a.name}
                    {a.mask ? ` ····${a.mask}` : ""}
                    {a.balance_current != null
                      ? ` — ${m$(a.balance_current)}` : ""}
                  </Text>
                </Pressable>
              ))}
            </View>
          </>
        )}
      </Card>

      <Card>
        <H>Members</H>
        {/* unread members are not "none" */}
        {full.data === undefined && full.isError && (
          <FailedLine q={full} what="the members" />)}
        <MemberList entityId={entity.id}
                    members={full.data?.members ?? []}
                    editable={!ro && owner} />
        {/* ownership shares split the tax estimate, so adding a member is
            the owner's call, like editing or removing one */}
        {!ro && owner && (<>
          <View style={{ flexDirection: "row", gap: 6, marginTop: 6,
                         alignItems: "center" }}>
            <TextInput {...fieldA11y("Member name")} style={[s.input, { flex: 1 }]}
                       placeholder="member name"
                       placeholderTextColor={C.mut} value={memberName}
                       onChangeText={setMemberName} />
            <TextInput {...fieldA11y("Member share %")} style={[s.input, { width: 60 }]}
                       placeholder="%" placeholderTextColor={C.mut}
                       keyboardType="decimal-pad" value={memberPct}
                       onChangeText={setMemberPct} />
            <Text style={s.mut}>manager</Text>
            <Switch value={memberManager}
                    accessibilityLabel="Manager"
                    onValueChange={setMemberManager} />
          </View>
          <View style={{ flexDirection: "row", alignItems: "center",
                         justifyContent: "space-between", marginTop: 6 }}>
            <Text style={s.mut}>this is us</Text>
            <Switch value={memberHousehold}
                    accessibilityLabel="This is us"
                    onValueChange={setMemberHousehold} />
            <Pressable accessibilityRole="button" style={[s.btn,
                         (!memberName.trim() || addMember.isPending)
                           && { opacity: 0.5 }]}
                       disabled={!memberName.trim()
                                 || addMember.isPending}
                       onPress={() => addMemberOnce()}>
              <Text style={s.btnText}>add</Text>
            </Pressable>
          </View>
        </>)}
      </Card>
    </>
  );
}

type Member = NonNullable<Entity["members"]>[number];

// The ownership shares drive the multi-member estimate, so a typo or a
// partner who left has to be correctable without deleting the business.
// An older server has no edit or remove door; the first refusal that says
// so hides the controls instead of failing every tap. As on the web.
function MemberList({ entityId, members, editable }: {
  entityId: string; members: Member[]; editable: boolean;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  const key = ["entity", entityId];
  const [missing, setMissing] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [pct, setPct] = useState("");
  const [manager, setManager] = useState(false);
  const [household, setHousehold] = useState(false);
  // what the fields held when the edit opened: only one changed is sent
  const [opened, setOpened] = useState(
    { name, pct, manager, household });
  const refused = (title: string, e: unknown) => {
    const st = e instanceof ApiError ? e.status : undefined;
    if (bizMemberDoorMissing(st, e instanceof ApiError ? e.detail : null)) {
      setMissing(true); setEditing(null);
      Alert.alert(title, "This server can't edit members yet.");
      return;
    }
    // already gone elsewhere: the list catches up
    if (st === 404) qc.invalidateQueries({ queryKey: key });
    Alert.alert(title, errText(e));
  };
  const afterChange = () => bizMembersChanged(qc, entityId);
  const save = useMutation({
    mutationFn: async (id: string) => {
      const patch = memberPatch({ name, pct, manager, household }, opened);
      return Object.keys(patch).length
        ? client!.entityUpdateMember(entityId, id, patch) : null;
    },
    onSuccess: (saved, id) => {
      if (!saved) { setEditing(null); return; }      // nothing was changed
      qc.setQueryData<Entity>(key, (o) => o && { ...o,
        members: (o.members ?? []).map((x) =>
          x.id === id ? { ...x, ...saved } : x) });
      setEditing(null);
      afterChange();
    },
    onError: (e) => refused("Couldn't save", e),
  });
  const remove = useMutation({
    mutationFn: (id: string) => client!.entityRemoveMember(entityId, id),
    onSuccess: (_r, id) => {
      qc.setQueryData<Entity>(key, (o) => o && { ...o,
        members: (o.members ?? []).filter((x) => x.id !== id) });
      afterChange();
    },
    onError: (e) => refused("Couldn't remove", e),
  });
  const busy = save.isPending || remove.isPending;
  const controls = editable && !missing;
  return (
    <>
      {members.map((m0) => editing === m0.id ? (
        <View key={m0.id} style={{ gap: 6, marginVertical: 4 }}>
          <View style={{ flexDirection: "row", gap: 6,
                         alignItems: "center" }}>
            <TextInput {...fieldA11y("Member name")} style={[s.input, { flex: 1 }]} value={name}
                       placeholder="member name"
                       placeholderTextColor={C.mut} onChangeText={setName} />
            <TextInput {...fieldA11y(`${name || "Member"} share %`)}
                       style={[s.input, { width: 60 }]} value={pct}
                       placeholder="%" placeholderTextColor={C.mut}
                       keyboardType="decimal-pad" onChangeText={setPct} />
          </View>
          <View style={{ flexDirection: "row", gap: 6,
                         alignItems: "center" }}>
            <Text style={s.mut}>manager</Text>
            <Switch value={manager}
                    accessibilityLabel="Manager"
                    onValueChange={setManager} />
          </View>
          <View style={{ flexDirection: "row", alignItems: "center",
                         justifyContent: "space-between", marginTop: 6 }}>
            <Text style={s.mut}>this is us</Text>
            <Switch value={household}
                    accessibilityLabel="This is us"
                    onValueChange={setHousehold} />
            <Pressable accessibilityRole="button" style={[s.btn, { marginLeft: "auto" },
                               busy && { opacity: 0.5 }]}
                       disabled={busy} onPress={() => save.mutate(m0.id)}>
              <Text style={s.btnText}>save</Text>
            </Pressable>
            <Text style={{ color: C.mut, fontSize: 12, padding: 4 }}
                  onPress={() => setEditing(null)}>cancel</Text>
          </View>
        </View>
      ) : (
        <View key={m0.id} style={{ flexDirection: "row",
                                   alignItems: "center",
                                   paddingVertical: 2 }}>
          <Text style={[s.mut, { flex: 1 }]}>
            {m0.member_name}
            {m0.ownership_pct != null ? ` — ${m0.ownership_pct}%` : ""}
            {m0.is_manager ? " · manager" : ""}
            {m0.is_household ? " · us" : ""}
          </Text>
          {controls && (
            <>
              <Text style={{ color: C.accent, fontSize: 12, padding: 4 }}
                    onPress={busy ? undefined : () => {
                      const now = { name: m0.member_name,
                        pct: m0.ownership_pct != null
                          ? String(m0.ownership_pct) : "",
                        manager: !!m0.is_manager,
                        household: !!m0.is_household };
                      setEditing(m0.id); setOpened(now);
                      setName(now.name); setPct(now.pct);
                      setManager(now.manager);
                      setHousehold(now.household); }}>
                edit
              </Text>
              <Text style={{ color: C.mut, fontSize: 14, padding: 4,
                             opacity: busy ? 0.5 : 1 }}
                    accessibilityRole="button" accessibilityLabel={`Remove ${m0.member_name}`}
                    onPress={busy ? undefined : () => Alert.alert(
                      "Remove member",
                      `Remove ${m0.member_name} from this business? Their `
                      + "ownership share comes out of the tax estimate.",
                      [{ text: "Remove", style: "destructive",
                         onPress: () => remove.mutate(m0.id) },
                       { text: "Cancel", style: "cancel" }])}>
                ✕
              </Text>
            </>
          )}
        </View>
      ))}
    </>
  );
}

// create / edit an entity — name, structure, dates, EIN (write-only:
// only ein_last4 comes back; blank keeps the stored one)
function EntityForm({ entity, onDone }: {
  entity?: Entity; onDone: (created?: Entity) => void;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  // what the fields held when the form opened: only one changed since is
  // sent, so a save never undoes a change made elsewhere meanwhile
  const [loaded] = useState({
    name: entity?.name ?? "",
    structure: entity?.structure ?? "single_member_llc",
    state: entity?.state ?? "",
    formation_date: entity?.formation_date ?? "",
    business_start_date: entity?.business_start_date ?? "",
    owner: entity?.owner ?? "unknown" });
  const [name, setName] = useState(loaded.name);
  const [structure, setStructure] = useState(loaded.structure);
  const [state, setState] = useState(loaded.state);
  const [ein, setEin] = useState("");
  const [started, setStarted] = useState(loaded.business_start_date);
  const [formed, setFormed] = useState(loaded.formation_date);
  // whose business it is, with the server's labels, as on the web's Edit
  // details; an older server sends no choices: nothing drawn or sent
  const owners = entity?.owner_options ?? [];
  const [owner, setOwner] = useState(loaded.owner);
  const [err, setErr] = useState<string | null>(null);
  // the web's STRUCTURES, verbatim — order and labels
  const STRUCTURES: [string, string][] = [
    ["single_member_llc", "Single-member LLC"],
    ["multi_member_llc", "Multi-member LLC"],
    ["sole_prop", "Sole proprietorship"],
    ["s_corp", "S-corp"]];
  const save = useMutation({
    mutationFn: async () => {
      if (entity) {
        // the EIN is write-only and opens blank: it goes out only when typed
        const body = changedText({ name, structure, state,
          formation_date: formed, business_start_date: started, owner },
          loaded);
        if (ein.trim()) body.ein = ein.trim();
        return Object.keys(body).length
          ? client!.entityUpdate(entity.id, body) : null;
      }
      return client!.entityCreate({ name: name.trim(), structure,
          ...(state.trim() ? { state: state.trim() } : {}),
          ...(formed.trim() ? { formation_date: formed.trim() } : {}),
          ...(started.trim()
            ? { business_start_date: started.trim() } : {}),
          ...(ein.trim() ? { ein: ein.trim() } : {}) });
    },
    onSuccess: (r) => {
      if (!r) { onDone(); return; }          // nothing was changed
      // the reply is the Entity: an edit lands on the summary row it
      // renders from, a new business joins the switcher before the
      // summary comes back
      if (entity) {
        putEntity(qc, r);
        // whose business it is moves the estimate
        qc.invalidateQueries({ queryKey: ["esttax", entity.id] });
      }
      else qc.setQueryData<{ entities: Entity[] }>(["biz-summary"],
        (o) => o && { ...o, entities: [...o.entities, r] });
      // the Business door elsewhere keys on me.has_business
      qc.invalidateQueries({ queryKey: ["me"] });
      onDone(entity ? undefined : r);
    },
    onError: (e) => setErr(errText(e)),
  });
  return (
    <View style={{ marginTop: 8, gap: 6 }}>
      {!entity && (
        <Text style={{ color: C.text, fontSize: 14, fontWeight: "700" }}>
          Set up a business
        </Text>
      )}
      <TextInput {...fieldA11y("Business name")} style={s.input} placeholder="business name"
                 placeholderTextColor={C.mut}
                 value={name} onChangeText={setName} />
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
        {STRUCTURES.map(([v, l]) => (
          <Pressable accessibilityRole="button"
                     key={v} style={[s.chip, structure === v && s.chipOn]}
                     onPress={() => setStructure(v)}>
            <Text style={{ color: structure === v ? C.text : C.mut,
                           fontSize: 12 }}>{l}</Text>
          </Pressable>
        ))}
      </View>
      <View style={{ flexDirection: "row", gap: 6 }}>
        <TextInput {...fieldA11y("State")} style={[s.input, { width: 70 }]}
                   placeholder="state" placeholderTextColor={C.mut}
                   maxLength={2} autoCapitalize="characters"
                   value={state} onChangeText={setState} />
        <TextInput {...fieldA11y("Business start date (YYYY-MM-DD)")} style={[s.input, { flex: 1 }]}
                   placeholder="business start date (YYYY-MM-DD)"
                   placeholderTextColor={C.mut} autoCapitalize="none"
                   value={started} onChangeText={setStarted} />
      </View>
      <TextInput {...fieldA11y("Formation date (YYYY-MM-DD, optional)")} style={s.input}
                 placeholder="formation date (YYYY-MM-DD, optional)"
                 placeholderTextColor={C.mut} autoCapitalize="none"
                 value={formed} onChangeText={setFormed} />
      <TextInput {...fieldA11y("EIN (optional, stored encrypted)")} style={s.input}
                 placeholder={entity?.ein_last4
                   ? `EIN •••••${entity.ein_last4} (unchanged)`
                   : "EIN (optional, stored encrypted)"}
                 placeholderTextColor={C.mut} keyboardType="number-pad"
                 value={ein} onChangeText={setEin} />
      <Text style={s.mut}>
        The EIN is encrypted at rest — only its last 4 digits are shown
        back.
      </Text>
      {owners.length > 0 && (
        <>
          <Text style={s.mut}>
            Whose business — whose W-2 wages the self-employment tax counts
            against the Social Security wage base.
          </Text>
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
            {owners.map((o) => (
              <Pressable accessibilityRole="button"
                         key={o.value}
                         style={[s.chip, owner === o.value && s.chipOn]}
                         onPress={() => setOwner(o.value)}>
                <Text style={{ color: owner === o.value ? C.text : C.mut,
                               fontSize: 12 }}>{o.label}</Text>
              </Pressable>
            ))}
          </View>
        </>
      )}
      {err ? (
        <Note bad style={{ color: C.bad, fontSize: 12 }}
              onPress={() => setErr(null)}>{err}</Note>
      ) : null}
      <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start" },
                   (!name.trim() || save.isPending) && { opacity: 0.5 }]}
                 disabled={!name.trim() || save.isPending}
                 onPress={() => {
                   // both dates are optional, but a typed one must be a
                   // date that exists before it reaches the books
                   if (started.trim() && !isValidYmd(started.trim())) {
                     setErr(`Business start date: ${DATE_ERR}`);
                     return;
                   }
                   if (formed.trim() && !isValidYmd(formed.trim())) {
                     setErr(`Formation date: ${DATE_ERR}`);
                     return;
                   }
                   setErr(null);
                   save.mutate();
                 }}>
        <Text style={s.btnText}>
          {save.isPending ? "saving…" : entity ? "Save" : "Create"}
        </Text>
      </Pressable>
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  // one answer of a pay series' question, a full-width row of the sheet
  answerRow: { paddingVertical: 12, paddingHorizontal: 4, minHeight: 44,
               justifyContent: "center", borderTopColor: C.border,
               borderTopWidth: StyleSheet.hairlineWidth },
  center: { color: C.mut, textAlign: "center", padding: 20 },
  mut: { color: C.mut, fontSize: 12, lineHeight: 17 },
  row: { flexDirection: "row", alignItems: "center", gap: 8,
         borderTopColor: C.border,
         borderTopWidth: StyleSheet.hairlineWidth,
         paddingVertical: 7 },
  rowLine: { flexDirection: "row", alignItems: "center", gap: 8 },
  chip: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
          borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  chipOn: { borderColor: C.accent, backgroundColor: C.hover },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 14, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
  sBtn: { backgroundColor: C.btn, borderRadius: 8,
          paddingHorizontal: 12, paddingVertical: 6 },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14,
           paddingHorizontal: 10, paddingVertical: 8 },
});
