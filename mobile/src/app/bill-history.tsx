// Per-payee recurring history — the web BillsHistory page, native: bill
// status header, ledger fit ("edit with these values", hint dismiss/
// restore), add-as-bill with ✨ suggest-from-history, merchant-wide
// recategorize (preview → confirm-with-count → apply → undo),
// payee-scoped proposals, lifetime totals, the ledger over the site-wide
// timeframe chips (All by default), monthly totals.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocalSearchParams, useNavigation, useRouter } from "expo-router";
import { useEffect, useMemo, useState } from "react";
import { Alert, Pressable, ScrollView, StyleSheet, Text, TextInput,
         View } from "react-native";

import { EmptyState, FailedLine, StaleLine } from "../components/loaded";
import Sheet from "../components/sheet";
import TxnRow from "../components/txn-row";
import { Card, H, KV, Pill, Note } from "../components/ui";
import { ApiError, billHintShown, errText, setBillPrefill, setHandedOffTxn, type Bill, type BillsData, type BillsHistoryData,
         PICKER_ROWS, type Proposal } from "../lib/api";
import { patchDismissedHint, patchList, patchQueries, patchQuery,
         removeFromList } from "../lib/cache";
import { cadenceFields, cadencePick, fitDaysFor, onSeveralDays, severalDaysWords,
         withSeveralDays } from "../lib/monthdays";
import { useSession } from "../lib/session";
import { useDemo, useViewer } from "../lib/viewer";
import { C, mmddyy, money } from "../lib/theme";
import MerchantAvatar from "../components/merchant-avatar";
import { ADD_CADENCES, CATEGORY_MAX, CUSTOM_UNITS, cadenceChoices, cadenceWords, cardPaymentsNote,
         catLabel,
         dominantCategory, billHistoryTitle, categoryPickerGroups, OWN_CATEGORIES,
         foodFirstCategories,
         customCadence, customMax, filterCategories, missedBillPill,
         proposalSuperseded, rangeCaption, routeText, TREND_RANGES, type TrendRange, EMPTY_LINES }
  from "../lib/pure";
import { RangePicker } from "../components/segmented-control";
import { fieldA11y } from "../components/field";

// the web page's health pill wording
const HEALTH_LABEL: Record<string, { text: string;
                                     tone?: "good" | "warn" | "bad" }> = {
  ok: { text: "matching", tone: "good" },
  drifting: { text: "drifting", tone: "warn" },
  stale: { text: "stale", tone: "bad" },
  mismatch: { text: "amounts differ", tone: "warn" },
  misdated: { text: "misdated", tone: "warn" },
  // the missed cycle WAS charged; the bank feed took the charge back — the
  // date is spelled out under the header (missedBillPill)
  withdrawn: { text: "withdrawn", tone: "warn" },
};
// any unknown health falls through to off-ledger, like the web's hpill
const healthPill = (h: string) =>
  HEALTH_LABEL[h] ?? { text: "off-ledger" as const, tone: undefined };


export default function BillHistory() {
  const sp = useLocalSearchParams<{ payee: string; window?: string }>();
  const payee = routeText(sp.payee);
  const linked = routeText(sp.window);
  // the header names whose history this is, the web page's heading;
  // without a payee it keeps the page's own name
  const navigation = useNavigation();
  useEffect(() => {
    navigation.setOptions({ title: billHistoryTitle(payee) });
  }, [navigation, payee]);
  const { client } = useSession();
  const router = useRouter();
  const viewer = useViewer();
  // the demo instance refuses merchant-wide category writes (its login is
  // shared) — the app hides the card there rather than offering a picker
  // that 403s after the confirm
  const demo = useDemo();
  const qc = useQueryClient();
  // ledger rows render in pages (a category-pool envelope is hundreds)
  const [shownTxns, setShownTxns] = useState(60);
  // the ledger's window; the lifetime card is lifetime either way. A link
  // may name the window it was read in (?window=, as on the web); anything
  // else opens on the whole history.
  const [span, setSpan] = useState<TrendRange>(
    TREND_RANGES.includes(linked as TrendRange) ? linked as TrendRange : "all");
  const histKey = ["payee-history", payee, span];
  const q = useQuery({
    queryKey: histKey,
    queryFn: () => client!.billsHistory(String(payee), span),
    enabled: !!client && !!payee,
    // a new range keeps the screen (the list dimmed) until it answers
    placeholderData: (prev) => prev,
  });
  // The last answer: a range that fails keeps the screen, its range picker
  // included, with the failed line where the list sits (the web's rule).
  // The lifetime card is lifetime either way, so it stands.
  const [lastGood, setLastGood] = useState<typeof q.data>();
  if (q.data && !q.isPlaceholderData && q.data !== lastGood)
    setLastGood(q.data);
  const refetch = () => {
    qc.invalidateQueries({ queryKey: ["payee-history", payee] });
    qc.invalidateQueries({ queryKey: ["bills"], refetchType: "none" });
  };
  // a new bill reaches the calendar and Today's numbers
  const afterBillWrite = () => {
    refetch();
    qc.invalidateQueries({ queryKey: ["calendar"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["today"], refetchType: "none" });
  };
  // a merchant-wide recategorize (and its undo) moves rows in the ledger,
  // the verdict and the month/year lenses, and the Merchants detail sheet
  // shows the category + rule it writes
  const afterRecategorize = () => {
    refetch();
    qc.invalidateQueries({ queryKey: ["merchant-detail"] });
    qc.invalidateQueries({ queryKey: ["transactions"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["today"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["lens"] });
  };
  const hint = useMutation({
    // the 💡 hint this hides is the Bills list's fit, held here as
    // health.fit: a dismissal sends it as read, so the one kept is the
    // one on screen at the press
    mutationFn: (action: "dismiss" | "restore") =>
      client!.billsHint(String(payee), action, "fit", action === "dismiss"
        ? billHintShown((q.data ?? lastGood)?.health, "fit") : undefined),
    onSuccess: (r) => {
      // Dismiss ↔ Restore swap the moment the reply lands, here, on the
      // Bills row, and (via the settings patch) Budget's tweak count —
      // both already patched, so only ["bills"] needs a confirming
      // refetch (this screen's own query was just patched above)
      patchQuery<BillsHistoryData>(qc, histKey,
        { hint_dismissed: r.dismissed });
      patchList<BillsData, Bill>(qc, ["bills"], "bills",
        (b) => b.payee === payee, { hint_dismissed: r.dismissed });
      patchDismissedHint(qc, String(payee), r.dismissed);
      qc.invalidateQueries({ queryKey: ["bills"], refetchType: "none" });
    },
    onError: (e) => {
      Alert.alert("Couldn't update the flag", errText(e));
      // no bill holds this name any more (renamed or deleted elsewhere):
      // reload both lists so the screen stops offering it
      if (e instanceof ApiError && e.status === 404) {
        qc.invalidateQueries({ queryKey: ["payee-history", payee] });
        qc.invalidateQueries({ queryKey: ["bills"] });
      }
    },
  });
  // a decided proposal leaves both lists now (the server has committed
  // it); approving writes a bill, rejecting writes none — only the list
  // and the budgets prefill (which reads pending income) can move then
  const proposal = useMutation({
    mutationFn: ({ pid, action }:
        { pid: string; action: "approve" | "reject" }) =>
      client!.billsProposal(pid, action),
    onSuccess: (r, v) => {
      const gone = proposalSuperseded(r);
      if (gone) Alert.alert("Already tracked",
        `${r.payee} is already tracked — the offer was withdrawn.`);
      // the approve changed something the person set (a pin cleared)
      else if (r.note) Alert.alert("Approved", `${r.payee} — ${r.note}`);
      removeFromList<BillsHistoryData, Proposal>(qc, histKey,
        "proposals", (p) => p.id === v.pid);
      removeFromList<BillsData, Proposal>(qc, ["bills"], "proposals",
        (p) => p.id === v.pid);
      if (v.action === "approve" && !gone) afterBillWrite(); else refetch();
      qc.invalidateQueries({ queryKey: ["budgets-suggest"] });
    },
    onError: (e, v) => {
      Alert.alert("Couldn't decide the proposal", errText(e));
      // an offer for a bill already tracked is withdrawn by the server as
      // it refuses: the card could neither be approved nor dismissed
      if (proposalSuperseded(e)) {
        removeFromList<BillsHistoryData, Proposal>(qc, histKey,
          "proposals", (p) => p.id === v.pid);
        removeFromList<BillsData, Proposal>(qc, ["bills"], "proposals",
          (p) => p.id === v.pid);
        refetch();
      }
    },
  });
  const d = q.data ?? lastGood;
  // the transaction list answers the range on view, or says it failed
  const rangeFailed = q.data === undefined && q.isError;
  const bill = d?.bill;
  const fit = d?.fit;
  const cadLabel = (v: string) =>
    d?.cadences.find(([cv]) => cv === v)?.[1] ?? cadenceWords(v);
  const health = d?.health ? healthPill(d.health.health) : null;
  const showDismiss = !!d?.health
    && (["mismatch", "stale", "misdated"].includes(d.health.health)
        || !!d.health.fit_diverges);

  return (
    <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 24 }}>
      <StaleLine query={q} />
      {/* reached with no bill named: nothing to load, so no spinner */}
      {!payee && <EmptyState title="Pick a bill on Bills & Income."
                             to="/bills" action="Bills & Income" />}
      {!!payee && q.isPending && <Text style={s.center}>Loading…</Text>}
      {q.isError && !d && (
        <FailedLine q={q} what="this bill's history" />)}
      {d && (
        <>
          <Card>
            <View style={{ flexDirection: "row", alignItems: "center",
                           gap: 6, flexWrap: "wrap" }}>
              <MerchantAvatar name={d.payee} logo={d.logo} size={26} />
              <H>{d.payee}</H>
              {health && <Pill text={health.text} tone={health.tone} />}
              {bill && <Pill text={bill.bill_type} />}
              {bill?.income && <Pill text="income" tone="good" />}
            </View>
            {/* the server's words for what this screen lists (web same);
                an older server sends none */}
            {d.scope_line ? (
              <Text style={[s.mut, { fontSize: 12, marginTop: 2 }]}>
                {d.scope_line}</Text>
            ) : null}
            {d.health?.health === "withdrawn"
              && missedBillPill(d.health.withdrawn_on).note ? (
              <Text style={{ color: C.warn, fontSize: 12, marginTop: 4 }}>
                {missedBillPill(d.health.withdrawn_on).note}
              </Text>
            ) : null}
            <Text style={s.mut}>
              {bill ? (
                <>
                  Configured: {money(bill.amount)} {onSeveralDays(bill.by_month_day)
                    ? severalDaysWords(bill.by_month_day) : cadLabel(bill.cadence)}
                  {bill.due_on ? ` · next due ${mmddyy(bill.due_on)}` : ""}
                  {" · source "}{bill.source}
                </>
              ) : d.covered_by ? (
                <>
                  Already tracked by bill{" "}
                  <Text style={{ color: C.accent }}
                        onPress={() => router.push({
                          pathname: "/bill-history",
                          params: { payee: d.covered_by! } } as never)}>
                    {d.covered_by}
                  </Text>.
                </>
              ) : (
                "Not an active bill."
              )}
              {d.health?.last_match
                ? ` · last matched ${mmddyy(d.health.last_match)}${
                    d.health.matched != null
                      ? ` (${d.health.matched} matches)` : ""}`
                : ""}
            </Text>
            {fit && (
              <Text style={[s.mut, { marginTop: 4 }]}>
                <Text style={{ color: C.text, fontWeight: "700" }}>
                  Ledger says:{" "}
                </Text>
                {fit.label}
              </Text>
            )}
            <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8,
                           marginTop: 8 }}>
              {bill && !viewer && (
                <Pressable accessibilityRole="button" style={s.btn}
                           onPress={() => router.push({ pathname: "/bill",
                             params: { payee: d.payee } } as never)}>
                  <Text style={s.btnText}>Edit bill</Text>
                </Pressable>
              )}
              {/* only where the ledger's values differ from the bill's
                  (the server's fit_diverges), as on the web */}
              {bill && !viewer && fit && !!d.health?.fit_diverges && (
                <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                           onPress={() => {
                             setBillPrefill(d.payee, {
                               amount: fit.amount.toFixed(2),
                               cadence: fit.cadence,
                               next_due: fit.next_due ?? "",
                               by_month_day: fit.by_month_day ?? null });
                             router.push({ pathname: "/bill",
                               params: { payee: d.payee } } as never); }}>
                  <Text style={[s.btnText, { color: C.accent }]}>
                    Edit with these values
                  </Text>
                </Pressable>
              )}
              {bill && !viewer && fit && d.hint_dismissed ? (
                <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                           disabled={hint.isPending}
                           onPress={() => hint.mutate("restore")}>
                  <Text style={[s.btnText, { color: C.mut }]}>
                    Restore hint
                  </Text>
                </Pressable>
              ) : bill && !viewer && fit && showDismiss ? (
                <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                           disabled={hint.isPending}
                           onPress={() => hint.mutate("dismiss")}>
                  <Text style={[s.btnText, { color: C.mut }]}>
                    Dismiss hint
                  </Text>
                </Pressable>
              ) : null}
            </View>
            {/* an archived bill under this payee is restored, not added
                again — a save here would edit that archived row */}
            {!bill && !d.covered_by && !viewer && (d.bill_archived ? (
              <RestoreArchived payee={d.payee} onDone={afterBillWrite} />
            ) : (
              <AddAsBill payee={d.payee} fit={fit ?? null}
                         inflow={!!d.inflow} onDone={afterBillWrite} />
            ))}
            {/* hidden on the demo instance, whose rename door refuses;
                keyed by payee so the target's screen starts closed */}
            {!viewer && !demo && (
              <MergeInto key={d.payee} payee={d.payee} inUse={d.merchant_in_use} />
            )}
          </Card>

          {!viewer && !demo && (
            <MerchantCategory payee={d.payee} current={dominantCategory(d.txns)}
                              onDone={afterRecategorize} />
          )}

          {d.proposals.length > 0 && (
            <Card>
              <H>Pending proposals</H>
              {d.proposals.map((p) => {
                // this row's own decision in flight — never the whole list
                const busy = proposal.isPending
                  && proposal.variables?.pid === p.id;
                return (
                <View key={p.id} style={s.propRow}>
                  <View style={{ flex: 1 }}>
                    <View style={{ flexDirection: "row",
                                   alignItems: "center", gap: 6 }}>
                      <Pill text={catLabel(p.kind)}
                            tone={p.kind === "remove" ? "bad"
                              : p.kind === "add" ? "good" : "warn"} />
                      {p.bill_type === "envelope" && <Pill text="envelope" />}
                      <Text style={{ color: C.text, fontWeight: "700",
                                     fontSize: 14 }}>
                        {money(p.amount)}
                      </Text>
                    </View>
                    <Text style={s.mut}>{p.summary}</Text>
                  </View>
                  <Pressable accessibilityRole="button" style={[s.btn, busy && { opacity: 0.5 }]}
                             disabled={busy}
                             onPress={() => proposal.mutate({
                               pid: p.id, action: "approve" })}>
                    <Text style={s.btnText}>Approve</Text>
                  </Pressable>
                  <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                                     busy && { opacity: 0.5 }]}
                             disabled={busy}
                             onPress={() => proposal.mutate({
                               pid: p.id, action: "reject" })}>
                    <Text style={[s.btnText, { color: C.mut }]}>Reject</Text>
                  </Pressable>
                </View>
                );
              })}
              {proposal.isError ? (
                <Text style={{ color: C.bad, fontSize: 12 }}>
                  {errText(proposal.error)}
                </Text>
              ) : null}
            </Card>
          )}

          {d.lifetime.count > 0 && (
            <Card>
              <H>Lifetime total</H>
              <Text style={{ marginTop: 2 }}>
                <Text style={{ color: d.inflow ? C.good : C.text,
                               fontSize: 24, fontWeight: "700" }}>
                  {money(d.lifetime.total, false)}
                </Text>
                <Text style={s.mut}>
                  {"  "}{d.inflow ? "received" : "spent"} all-time ·{" "}
                  {d.lifetime.count} charge
                  {d.lifetime.count === 1 ? "" : "s"}
                </Text>
              </Text>
              {d.lifetime.active_months > 0 && (
                <KV k="Avg / active month"
                    v={`${money(d.lifetime.avg_monthly_active, false)} · ${
                        d.lifetime.active_months} active month${
                        d.lifetime.active_months === 1 ? "" : "s"}`}
                    tone="mut" />
              )}
              {d.lifetime.first && d.lifetime.last && (
                <KV k="First / last"
                    v={`${mmddyy(d.lifetime.first)} – ${
                        mmddyy(d.lifetime.last)}`} tone="mut" />
              )}
            </Card>
          )}

          <Card>
            <H>Transactions</H>
            <RangePicker value={span} onChange={setSpan}
                         style={{ marginBottom: 8 }} />
            {rangeFailed && (
              <FailedLine q={q} what={`this bill's transactions (${
                rangeCaption(span)})`} />)}
            {!rangeFailed && (<View style={q.isPlaceholderData
                                          ? { opacity: 0.55 } : undefined}>
            {d.txns.length === 0 && (
              <Text style={s.mut}>
                {/* a narrow range's emptiness, not the bill's (the web's) */}
                {span === "all" ? "No ledger transactions match this payee."
                  : EMPTY_LINES.range}
              </Text>
            )}
            {/* the server returns EVERY match in the window and this
                ScrollView mounts each row synchronously — render in
                pages so a category-pool envelope's hundreds of rows
                stay reachable without mounting them all at once */}
            {d.txns.slice(0, shownTxns).map((t) => (
              <TxnRow key={t.txn_id ?? t.id} t={{ ...t, id: t.txn_id ?? t.id }}
                      onPress={(x) => { setHandedOffTxn(x);
                        router.push({ pathname: "/txn",
                                      params: { id: x.id } }); }} />
            ))}
            {d.txns.length > shownTxns && (
              <Pressable accessibilityRole="button" onPress={() =>
                  setShownTxns((n) => n + 120)}>
                <Text style={{ color: C.accent, fontSize: 13,
                               textAlign: "center", marginTop: 6 }}>
                  show more — {d.txns.length - shownTxns} older rows
                </Text>
              </Pressable>
            )}
            </View>)}
          </Card>

          {d.monthly.length > 0 && (
            <Card>
              <H>Monthly totals</H>
              {d.monthly.map((m) => (
                <KV key={m.month} k={mmddyy(m.month + "-01")}
                    v={`${money(m.total, false)} · ${m.count}`} tone="mut" />
              ))}
            </Card>
          )}
        </>
      )}
    </ScrollView>
  );
}

// The automatic resolver sometimes gives a renamed feed string its own
// merchant ("Northwind" arriving later as "Northwind Supply"). This is the
// Merchants screen's merge, offered where the duplicate is noticed: the
// same journalled rename, undone the same way from the Merchants list. The
// picker searches the catalog, so the target always exists — a typo cannot
// fork a third merchant.
function MergeInto({ payee, inUse }: { payee: string; inUse?: boolean }) {
  const { client } = useSession();
  const router = useRouter();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [pick, setPick] = useState("");
  const [pickQ, setPickQ] = useState("");
  const [target, setTarget] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const id = setTimeout(() => setPickQ(pick.trim()), 250);
    return () => clearTimeout(id);
  }, [pick]);
  const cands = useQuery({ queryKey: ["merchants", pickQ, "count"],
                           queryFn: () => client!.merchantCatalog(pickQ, "count",
                             { limit: PICKER_ROWS, picker: true }),
                           enabled: !!client && open && pickQ.length > 0,
                           placeholderData: (prev) => prev });
  const options = (cands.data?.merchants ?? [])
    .filter((m) => m.display !== payee).slice(0, PICKER_ROWS - 1);
  // The merge renames what ledger rows display. A bill can carry a name of
  // its own that no row shows, and the rename door has nothing to move for
  // it, so the control only appears for a name the ledger displays. A
  // server that does not say so is asked through the catalog instead.
  const known = useQuery({ queryKey: ["merchants", payee, "count"],
                           queryFn: () => client!.merchantCatalog(payee, "count"),
                           enabled: !!client && inUse === undefined && !!payee });
  const isMerchant = inUse ?? !!known.data?.merchants.some((m) => m.display === payee);
  const close = () => { setOpen(false); setPick(""); setTarget(null); setErr(null); };
  const merge = useMutation({
    mutationFn: (to: string) => client!.merchantRename(payee, to),
    onMutate: () => setErr(null),
    onSuccess: (_r, to) => {
      // the source name is gone from every merchant list the moment the
      // server answers — both the catalog shape and the bill picker's flat
      // list live under ["merchants"]
      patchQueries<{ merchants: (string | { display: string })[] }>(
        qc, ["merchants"], (old) => Array.isArray(old.merchants)
          ? { ...old, merchants: old.merchants.filter((m) =>
              (typeof m === "string" ? m : m.display) !== payee) }
          : old);
      // what the merge moved: the target's counts and detail, every ledger
      // row that printed the old name, the bill that followed it
      qc.invalidateQueries({ queryKey: ["merchants"] });
      qc.invalidateQueries({ queryKey: ["merchant-detail"] });
      qc.invalidateQueries({ queryKey: ["transactions"], refetchType: "none" });
      qc.invalidateQueries({ queryKey: ["bills"], refetchType: "none" });
      qc.invalidateQueries({ queryKey: ["payee-history", to] });
      qc.invalidateQueries({ queryKey: ["today"], refetchType: "none" });
      // replace, not push: back must not land on a merchant that is gone
      router.replace({ pathname: "/bill-history",
                       params: { payee: to } } as never);
      // the source's history names a merchant that no longer exists
      qc.removeQueries({ queryKey: ["payee-history", payee] });
    },
    onError: (e) => setErr(errText(e)),
  });
  if (!isMerchant && !open) return null;
  if (!open) return (
    <Pressable accessibilityRole="button"
               style={[s.btn, s.btnQuiet, { alignSelf: "flex-start", marginTop: 10 }]}
               onPress={() => setOpen(true)}>
      <Text style={[s.btnText, { color: C.accent }]}>Merge into…</Text>
    </Pressable>
  );
  return (
    <View style={{ marginTop: 10, gap: 8 }}>
      {target ? (
        <>
          <Text style={{ color: C.text, fontSize: 14 }}>
            Rows named <Text style={{ fontWeight: "700" }}>{payee}</Text> will
            be filed under <Text style={{ fontWeight: "700" }}>{target}</Text>;
            the bill, if any, follows.
          </Text>
          <View style={{ flexDirection: "row", gap: 8 }}>
            <Pressable accessibilityRole="button"
                       style={[s.btn, merge.isPending && { opacity: 0.5 }]}
                       disabled={merge.isPending}
                       onPress={() => merge.mutate(target)}>
              <Text style={s.btnText}>
                {merge.isPending ? "Merging…" : "Yes, merge"}</Text>
            </Pressable>
            <Pressable accessibilityRole="button"
                       style={[s.btn, s.btnQuiet]} disabled={merge.isPending}
                       onPress={() => setTarget(null)}>
              <Text style={[s.btnText, { color: C.mut }]}>Back</Text>
            </Pressable>
          </View>
        </>
      ) : (
        <>
          <TextInput {...fieldA11y("Merge into which merchant?")}
                     style={s.input} value={pick} onChangeText={setPick} autoFocus
                     placeholder="merge into which merchant?" placeholderTextColor={C.mut}
                     autoCapitalize="none" autoCorrect={false} />
          <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
            {options.map((o) => (
              <Pressable accessibilityRole="button" key={o.display} style={s.chip}
                         onPress={() => setTarget(o.display)}>
                <Text style={{ color: C.accent, fontSize: 12 }}>
                  {o.display}<Text style={{ color: C.mut }}> · {o.rows}</Text></Text>
              </Pressable>
            ))}
            {/* "no match" only from a search that answered */}
            {pickQ.length > 0 && cands.isError && (
              <FailedLine q={cands} what="the merchants" />)}
            {pickQ.length > 0 && cands.isSuccess && options.length === 0 && (
              <Text style={s.mut}>No merchant matches that.</Text>
            )}
          </View>
          <Pressable accessibilityRole="button"
                     style={[s.btn, s.btnQuiet, { alignSelf: "flex-start" }]}
                     onPress={close}>
            <Text style={[s.btnText, { color: C.mut }]}>Cancel</Text>
          </Pressable>
        </>
      )}
      {err ? (
        <Note bad style={{ color: C.bad, fontSize: 12 }}
              onPress={() => setErr(null)}>{err}</Note>
      ) : null}
    </View>
  );
}

function RestoreArchived({ payee, onDone }: {
  payee: string; onDone: () => void;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  const [err, setErr] = useState<string | null>(null);
  const restore = useMutation({
    mutationFn: () => client!.billsRestore(payee),
    onMutate: () => setErr(null),
    onSuccess: () => {
      removeFromList<BillsData, BillsData["archived"][number]>(
        qc, ["bills"], "archived", (b) => b.payee === payee);
      onDone();
    },
    onError: (e) => setErr(errText(e)),
  });
  return (
    <View style={{ marginTop: 10, gap: 8 }}>
      <Text style={s.mut}>This bill is archived.</Text>
      <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start" },
                   restore.isPending && { opacity: 0.5 }]}
                 disabled={restore.isPending}
                 onPress={() => restore.mutate()}>
        <Text style={s.btnText}>
          {restore.isPending ? "Restoring…" : "Restore"}
        </Text>
      </Pressable>
      {err ? <Note bad style={{ color: C.bad, fontSize: 12 }}>{err}</Note> : null}
    </View>
  );
}

function AddAsBill({ payee, fit, inflow, onDone }: {
  payee: string;
  // a mostly-inflow payee (a paycheck) is recurring income; saved as a
  // bill it would wait for a charge that never comes
  inflow: boolean;
  fit: { kind: string; amount: number; cadence: string;
         next_due: string; label: string;
         by_month_day?: number[] | null } | null;
  onDone: () => void;
}) {
  const { client } = useSession();
  const [amount, setAmount] = useState(fit ? fit.amount.toFixed(2) : "");
  const fitDays = fit?.by_month_day;
  const [cadence, setCadence] = useState(
    cadencePick(fit?.cadence ?? "MONTHLY:1", fitDays));
  const [nextDue, setNextDue] = useState(fit?.next_due ?? "");
  const [customN, setCustomN] = useState("2");
  const [customUnit, setCustomUnit] = useState("YEARLY");
  const [suggested, setSuggested] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const effCadence = cadence === "CUSTOM"
    ? customCadence(customUnit, customN) : cadence;
  const add = useMutation({
    mutationFn: () => client!.billsSave({
      payee, amount, ...cadenceFields(effCadence, null,
        fitDaysFor(fitDays, fit?.next_due, nextDue), nextDue),
      next_due: nextDue || undefined,
      income: inflow }),
    onSuccess: onDone,
    onError: (e) => setErr(errText(e)),
  });
  // a ledger suggestion may be an unusual cadence not in the short list —
  // keep it selectable/visible rather than silently mis-showing
  const options: [string, string][] = [
    ...withSeveralDays(cadenceChoices(ADD_CADENCES, [fit?.cadence]), fitDays),
    ["CUSTOM", "custom interval…"],
  ];
  return (
    <View style={{ marginTop: 10, gap: 8 }}>
      <Text style={{ color: C.text, fontSize: 14, fontWeight: "700" }}>
        {inflow ? "Add as recurring income" : "Add as recurring bill"}
      </Text>
      <TextInput {...fieldA11y("Amount")} style={s.input} placeholder="amount"
                 placeholderTextColor={C.mut} value={amount}
                 onChangeText={setAmount} keyboardType="decimal-pad" />
      <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 6 }}>
        {options.map(([v, l]) => (
          <Pressable accessibilityRole="button" key={v} style={[s.chip, cadence === v && s.chipOn]}
                     onPress={() => setCadence(v)}>
            <Text style={{ color: cadence === v ? C.text : C.mut,
                           fontSize: 12 }}>{l}</Text>
          </Pressable>
        ))}
      </View>
      {cadence === "CUSTOM" && (
        <View style={{ flexDirection: "row", alignItems: "center", gap: 6,
                       flexWrap: "wrap" }}>
          <Text style={s.mut}>every</Text>
          {/* the cap depends on the unit (about 20 years of it), so the
              field clamps as it is typed rather than at a fixed length */}
          <TextInput {...fieldA11y("Repeats every")} style={[s.input, { minWidth: 60, flex: 0 }]}
                     keyboardType="number-pad" value={customN} maxLength={4}
                     onChangeText={(t) => setCustomN(
                       Number(t) > customMax(customUnit)
                         ? String(customMax(customUnit)) : t)} />
          {CUSTOM_UNITS.map(([u, label]) => (
            <Pressable accessibilityRole="button"
                       key={u} style={[s.chip, customUnit === u && s.chipOn]}
                       onPress={() => setCustomUnit(u)}>
              <Text style={{ color: customUnit === u ? C.text : C.mut,
                             fontSize: 12 }}>
                {label}
              </Text>
            </Pressable>
          ))}
        </View>
      )}
      <TextInput {...fieldA11y("Next due (YYYY-MM-DD, optional)")} style={s.input}
                 placeholder="next due (YYYY-MM-DD, optional)"
                 placeholderTextColor={C.mut} value={nextDue}
                 onChangeText={setNextDue} autoCapitalize="none" />
      <View style={{ flexDirection: "row", gap: 8, flexWrap: "wrap" }}>
        <Pressable accessibilityRole="button" style={[s.btn, (!amount || add.isPending)
                     && { opacity: 0.5 }]}
                   disabled={!amount || add.isPending}
                   onPress={() => add.mutate()}>
          <Text style={s.btnText}>Add</Text>
        </Pressable>
        {fit ? (
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                     onPress={() => { setAmount(fit.amount.toFixed(2));
                                      setCadence(cadencePick(fit.cadence, fitDays));
                                      setNextDue(fit.next_due ?? "");
                                      setSuggested(true); }}>
            <Text style={[s.btnText, { color: C.accent }]}>
              ✨ Suggest from history
            </Text>
          </Pressable>
        ) : (
          // the fit needs ≥3 charges and a provable cycle — be honest
          // about why there's no button
          <Text style={[s.mut, { alignSelf: "center", flexShrink: 1 }]}>
            ✨ no suggestion — not enough charge history yet
          </Text>
        )}
      </View>
      {suggested && fit && (
        <Text style={s.mut}>
          Ledger says: {fit.label}
          {fit.kind === "envelope"
            ? " — saves as an envelope (monthly pool) bill" : ""}
        </Text>
      )}
      {err ? (
        <Note bad style={{ color: C.bad, fontSize: 12 }}
              onPress={() => setErr(null)}>{err}</Note>
      ) : null}
    </View>
  );
}

// bulk category override for the whole (canonical) merchant — the count
// is the TRUE merchant-wide scope, so the user consents before the write.
// The picker is the transaction screen's: it rests on the current
// category, and the filter doubles as a NEW custom name ("✎ Create …"), so
// a merchant that belongs under a category nobody has used yet never sends
// the person to the ledger to find a row.
function MerchantCategory({ payee, current, onDone }: {
  payee: string; current: string | null; onDone: () => void;
}) {
  const { client } = useSession();
  const [picking, setPicking] = useState(false);
  const [filter, setFilter] = useState("");
  const [cat, setCat] = useState("");
  const [confirm, setConfirm] = useState<{
    merchant: string; count: number; variants?: string[];
    flow_rows?: number; skipped_override?: number;
    card_payments?: number } | null>(null);
  const [undo, setUndo] = useState<{ count: number; merchant: string;
                                     undo: unknown } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const cats = useQuery({
    queryKey: ["categories"],
    queryFn: () => client!.categories(),
    enabled: !!client && picking,
  });
  // no flow categories: a merchant rule cannot make a merchant a
  // transfer — the server refuses that write — so listing them would only
  // produce an error after the confirm (the web picker leaves them out
  // too). Tenant categories that ARE flow names are filtered too.
  // re-filtered on every keystroke of `filter` — memoized so a tenant
  // with hundreds of categories doesn't re-run the dedupe+filter chain
  // (and re-render the whole unvirtualized picker list) per character
  const flow = useMemo(() => new Set(cats.data?.plaid_flow ?? []), [cats.data]);
  const catList = useMemo(() => {
    // filterCategories matches the typed text against each option's
    // DISPLAY label, which is what the rows below render — matching the
    // raw constant instead, typing "general services" exactly as shown
    // would find nothing
    return filterCategories([...new Set([
      ...(cats.data?.plaid_spend ?? []),
      ...(cats.data?.categories ?? []),
    ])].filter((c) => !flow.has(c)), filter);
  }, [cats.data, flow, filter]);
  // the household's own names under their own heading (the web's group):
  // one that prints like a standard category is told apart from it, and
  // every key stays pickable
  const catGroups = useMemo(() => categoryPickerGroups(
    catList, cats.data?.plaid_spend ?? []), [catList, cats.data]);
  // a typed name that is no listed option (and no flow name, which the
  // server refuses for a merchant rule) is offered as a new category
  const typed = filter.trim();
  const foodFirst = useMemo(() => foodFirstCategories(
    filter, cats.data?.categories ?? []), [filter, cats.data]);
  const creatable = typed.length > 1
    && !flow.has(typed.replace(/\s+/g, "_").toUpperCase())
    && !catList.some((c) => catLabel(c).toLowerCase() === typed.toLowerCase());

  const preview = async (c: string) => {
    setErr(null); setBusy(true); setCat(c); setPicking(false);
    try { setConfirm(await client!.merchantCategoryPreview(payee, c)); }
    catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };
  const apply = async () => {
    setErr(null); setBusy(true);
    try {
      const r = await client!.merchantCategorySet(payee, cat);
      setUndo({ count: r.count, merchant: r.merchant, undo: r.undo });
      setConfirm(null); setCat(""); onDone();
    } catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };
  const doUndo = async () => {
    if (!undo) return;
    setBusy(true);
    try { await client!.merchantCategoryUndo(undo.undo);
          setUndo(null); onDone(); }
    catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };

  return (
    <Card>
      <H>Categorize this merchant</H>
      <Text style={s.mut}>
        One category for every past and future transaction of this
        merchant.
      </Text>
      {/* the resting label is the current category, like the ledger
          row's chip; tapping opens the picker */}
      <Pressable accessibilityRole="button" style={[s.chip, { alignSelf: "flex-start", marginTop: 8,
                                   flexDirection: "row", gap: 6 },
                         busy && { opacity: 0.5 }]}
                 disabled={busy}
                 accessibilityLabel={`category: ${catLabel(current)} — change for the whole merchant`}
                 onPress={() => setPicking(true)}>
        <Text style={{ color: C.mut, fontSize: 13 }}>filed under</Text>
        <Text style={{ color: C.text, fontSize: 13, fontWeight: "600" }}>
          {busy ? "checking…" : catLabel(current)}</Text>
        <Text style={{ color: C.mut, fontSize: 13 }}>▾</Text>
      </Pressable>
      {confirm && (
        <View style={{ marginTop: 8, gap: 6 }}>
          <Text style={{ color: C.text, fontSize: 14 }}>
            {confirm.count > 0 ? (
              <>
                Move{" "}
                <Text style={{ fontWeight: "700" }}>{confirm.count}</Text>
                {" past transaction"}{confirm.count === 1 ? "" : "s"} to{" "}
                <Text style={{ fontWeight: "700" }}>
                  {catLabel(cat)}
                </Text>
              </>
            ) : (
              <>
                Every matched charge is already{" "}
                <Text style={{ fontWeight: "700" }}>
                  {catLabel(cat)}
                </Text>
              </>
            )}
            {" — and keep future charges there."}
          </Text>
          {/* what this write does to bank-labelled transfers — without
              this line "apply to all" would look broken */}
          {!!confirm.flow_rows && (
            <Text style={s.mut}>
              {confirm.flow_rows} of these row
              {confirm.flow_rows === 1 ? " is" : "s are"} labelled by your
              bank as a transfer, income or loan payment and WILL move too —
              your merchant rule outranks that label. They start counting as
              spending.
            </Text>
          )}
          {!!confirm.card_payments && (
            <Text style={s.mut}>{cardPaymentsNote(confirm.card_payments)}</Text>
          )}
          {!!confirm.skipped_override && (
            <Text style={s.mut}>
              {confirm.skipped_override} row
              {confirm.skipped_override === 1 ? " has" : "s have"} a
              category you set by hand and will be left alone.
            </Text>
          )}
          {(confirm.variants?.length ?? 0) > 1 && (
            <Text style={s.mut}>
              Covers every name this page matches:{" "}
              {confirm.variants!.slice(0, 6).join(" · ")}
              {confirm.variants!.length > 6
                ? ` · +${confirm.variants!.length - 6} more` : ""}
            </Text>
          )}
          <View style={{ flexDirection: "row", gap: 8 }}>
            <Pressable accessibilityRole="button" style={s.btn} disabled={busy} onPress={apply}>
              <Text style={s.btnText}>Yes, recategorize</Text>
            </Pressable>
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]} disabled={busy}
                       onPress={() => setConfirm(null)}>
              <Text style={[s.btnText, { color: C.mut }]}>Cancel</Text>
            </Pressable>
          </View>
        </View>
      )}
      {undo && (
        <Text style={[s.mut, { marginTop: 8 }]}>
          Recategorized {undo.count} transaction
          {undo.count === 1 ? "" : "s"} for {undo.merchant}.{"  "}
          {/* guarded like Apply above it — unguarded, a double tap on a
              slow connection would send the undo twice against rows
              already reverted by the first */}
          <Text style={[{ color: C.accent }, busy && { opacity: 0.5 }]}
                onPress={() => !busy && doUndo()}>Undo</Text>
        </Text>
      )}
      {err ? (
        <Note bad style={{ color: C.bad, fontSize: 12, marginTop: 6 }}
              onPress={() => setErr(null)}>{err}</Note>
      ) : null}

      <Sheet visible={picking} onClose={() => setPicking(false)}
             title={`Category for ${payee}`}
             footer={
               <Pressable accessibilityRole="button"
                          style={[s.btn, s.btnQuiet, { alignSelf: "center",
                                                       marginTop: 10 }]}
                          onPress={() => setPicking(false)}>
                 <Text style={[s.btnText, { color: C.mut }]}>Close</Text>
               </Pressable>}>
            {/* the filter doubles as a new custom name ("✎ Create …") */}
            <TextInput {...fieldA11y("Filter, or type a new category")}
                       style={s.input} placeholder="filter, or type a new category…"
                       placeholderTextColor={C.mut} autoCapitalize="none"
                       maxLength={CATEGORY_MAX}
                       value={filter} onChangeText={setFilter} />
            <ScrollView style={{ maxHeight: 420 }}>
              {cats.isPending && <Text style={s.mut}>Loading…</Text>}
              {/* typed text that means food lists Food and Drink first,
                  above Create (foodFirstCategories) */}
              {foodFirst.map((c) => (
                <Pressable accessibilityRole="button" key={`first ${c}`}
                           style={s.catRow} onPress={() => preview(c)}>
                  <Text style={{ color: C.text, fontSize: 15 }}>
                    {catLabel(c)}</Text>
                </Pressable>
              ))}
              {creatable && (
                <Pressable accessibilityRole="button"
                           style={s.catRow} onPress={() => preview(typed)}>
                  <Text style={{ color: C.accent, fontSize: 15 }}>
                    ✎ Create “{typed}”
                  </Text>
                </Pressable>
              )}
              {[...catGroups.standard.filter((c) => !foodFirst.includes(c)),
                ...(catGroups.own.some((c) => !foodFirst.includes(c))
                  ? [null] : []),
                ...catGroups.own.filter((c) => !foodFirst.includes(c)),
              ].map((c) => c === null ? (
                <Text key=" own" accessibilityRole="header"
                      style={[s.catRow, { color: C.mut, fontSize: 12,
                                          fontWeight: "700" }]}>
                  {OWN_CATEGORIES}</Text>
              ) : (
                <Pressable accessibilityRole="button" key={c} style={s.catRow}
                           onPress={() => preview(c)}>
                  <Text style={{ color: catLabel(c) === catLabel(current)
                                   ? C.accent : C.text, fontSize: 15 }}>
                    {catLabel(c)}
                  </Text>
                </Pressable>
              ))}
            </ScrollView>
      </Sheet>
    </Card>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  center: { color: C.mut, textAlign: "center", padding: 20 },
  mut: { color: C.mut, fontSize: 12, lineHeight: 17 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 14, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" },
  propRow: { flexDirection: "row", alignItems: "center", gap: 8,
             borderTopColor: C.border,
             borderTopWidth: StyleSheet.hairlineWidth,
             paddingVertical: 8 },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 15,
           paddingHorizontal: 10, paddingVertical: 8 },
  chip: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
          borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  chipOn: { borderColor: C.accent, backgroundColor: C.hover },
  catRow: { paddingVertical: 9, borderTopColor: C.border,
            borderTopWidth: StyleSheet.hairlineWidth },
});
