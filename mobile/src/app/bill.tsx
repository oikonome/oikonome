// One bill's configuration — rename, amount, cadence, next due,
// occurrence cap, envelope category, pin-to-Today, enable/disable,
// archive, delete forever. Same fields the web edit expander saves.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocalSearchParams, useRouter } from "expo-router";
import { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Pressable, ScrollView, StyleSheet, Switch, Text,
         TextInput, View } from "react-native";

import { EmptyState, FailedLine } from "../components/loaded";
import { OfflineNote, useOffline } from "../components/offline";
import { Card, H, Skeleton, Note } from "../components/ui";
import type { Bill, BillDetail, BillsData, BillsHistoryData } from "../lib/api";
import { patchList, patchQuery } from "../lib/cache";
import { TWICE_A_MONTH, cadencePick, changedTerms, fitDaysFor, withSeveralDays } from "../lib/monthdays";
import { useSession } from "../lib/session";
import { useViewer } from "../lib/viewer";
import { C } from "../lib/theme";
import { billToggleNote, cadenceChoices, catLabel, missedBillPill, parseMoneyDraft,
         categoryPickerGroups, OWN_CATEGORIES, envelopeCategoryBody,
         envelopeCategoryChoices, envelopeCategoryIsFood,
         ENVELOPE_FOOD_WARNING }
  from "../lib/pure";
import { ApiError, errText, takeBillPrefill } from "../lib/api";
import { fieldA11y } from "../components/field";
import { BillPerson, useBillPerson } from "../components/person-rules";
import { billRefusedWords, billSavePlan } from "../lib/person-rules";

// the server refuses a fee's words past this length (POST /api/bills/save)
const FEE_WORDS_MAX = 80;

/** The bill's own fields, as the form holds them. */
interface BillForm {
  name: string; amount: string; cadence: string;
  // the days the cadence picker's several-days option stands for
  days: number[] | null;
  nextDue: string; cap: string; category: string;
  matchCat: boolean; showToday: boolean; txnCat: string;
  fees: { tokens: string; amount: string; window_days: string }[];
  merchants: string[]; loan: string; part: string;
}

/** The fields in one fixed order: the one Save compares them with the
 *  seeded bill's to know whether the bill itself changed. */
const fieldsOf = (f: BillForm) =>
  [f.name, f.amount, f.cadence, f.nextDue, f.cap, f.category, f.matchCat,
   f.showToday, f.txnCat, f.fees, f.merchants, f.loan, f.part];

export default function BillEdit() {
  // only the payee comes from the route: a ledger fit ("edit with these
  // values" on the history screen) arrives through the in-app hand-off
  // (takeBillPrefill), never as route params an outside link could set
  const { payee } = useLocalSearchParams<{ payee: string }>();
  const { client } = useSession();
  const viewer = useViewer();
  const qc = useQueryClient();
  const router = useRouter();
  const query = useQuery({
    queryKey: ["bill", payee],
    queryFn: () => client!.billsBill(String(payee)),
    enabled: !!client && !!payee,
  });
  const d = query.data;
  // this month's state rides on the Bills list row the screen was opened
  // from; a missed bill whose charge the bank feed withdrew says so here —
  // this month's occurrence first, else the earlier cycle behind a
  // "withdrawn" health verdict (the row's amber pill)
  const listRow = qc.getQueryData<BillsData>(["bills"])?.bills
    .find((b) => b.payee === String(payee));
  const withdrawnNote = missedBillPill(
    listRow?.withdrawn_on
    || (listRow?.health === "withdrawn" ? listRow.health_withdrawn_on : null)).note;
  const [name, setName] = useState("");
  const [amount, setAmount] = useState("");
  const [cadence, setCadence] = useState("");
  // the days the picker's several-days option stands for: a ledger-fit
  // prefill speaks for itself, else the bill's own rule
  const [days, setDays] = useState<number[] | null>(null);
  // the ledger fit's own next date, when a fit filled the form
  const [fitDue, setFitDue] = useState<string | null>(null);
  const [nextDue, setNextDue] = useState("");
  const [cap, setCap] = useState("");
  const [category, setCategory] = useState("");
  const [matchCat, setMatchCat] = useState(false);
  const [showToday, setShowToday] = useState(false);
  // the fees that ride with this payment (the web's "Fees & add-ons")
  const [fees, setFees] = useState<{ tokens: string; amount: string;
                                      window_days: string }[]>([]);
  const [feesDirty, setFeesDirty] = useState(false);
  // the merchants this bill pays — its identity (the web's "Merchants"):
  // the ledger's rows under these names are the bill's charges
  const [merchants, setMerchants] = useState<string[]>([]);
  const [merchantsDirty, setMerchantsDirty] = useState(false);
  const [newMerchant, setNewMerchant] = useState("");
  const known = useQuery({ queryKey: ["merchants"],
                           queryFn: () => client!.merchants(),
                           enabled: !!client });
  const suggestions = useMemo(() => {
    const q = newMerchant.trim().toLowerCase();
    if (q.length < 2) return [] as string[];
    return (known.data?.merchants ?? [])
      .filter((m) => m.toLowerCase().includes(q) && !merchants.includes(m))
      .slice(0, 6);
  }, [newMerchant, known.data, merchants]);
  const addMerchant = (v: string) => {
    const t = v.trim();
    if (t && !merchants.includes(t) && merchants.length < 20) {
      setMerchants([...merchants, t]);
      setMerchantsDirty(true);
    }
    setNewMerchant("");
  };
  // the transaction category stamped on matched charges (web: "matched
  // charges are …") — a merchant that is several things
  const [txnCat, setTxnCat] = useState("");
  // the loan this bill pays down (web: "This bill pays down"): the Debt
  // screen walks that loan at the bill's pace. Only sent when changed.
  const [loan, setLoan] = useState("");
  // of each payment, what goes to the loan itself (web: the box beside
  // the loan); the box may start with the server's suggestion (prefill:
  // the bill's amount for a loan with no escrow, a mortgage's bill less
  // its reported escrow), stored only when this form is saved
  const [part, setPart] = useState("");
  // sent only when the person touched the picker or the box in this
  // edit: a prefill shown in the box is not a statement until then
  const [loanTouched, setLoanTouched] = useState(false);
  const isIncome = !!d?.income;
  // the picker's chips only render inside the non-income section below —
  // an income bill never shows them, so it never needs the fetch
  const cats = useQuery({ queryKey: ["categories"],
    queryFn: () => client!.categories(), enabled: !!client && !isIncome });
  // the "matched charges are categorized as" chip list — every category
  // minus the flow ones, deduped; recomputed only when the categories
  // query itself changes, not on every keystroke elsewhere on this form
  const txnCatOptions = useMemo(() => {
    const flow = new Set(cats.data?.plaid_flow ?? []);
    // the household's own names get their own labelled row of chips
    // (the web's group), so one that prints like a standard category is
    // told apart from it; no key is dropped
    return categoryPickerGroups(
      [...new Set([...(cats.data?.categories ?? []),
                   ...(cats.data?.plaid_spend ?? [])])]
        .filter((c) => !flow.has(c)),
      cats.data?.plaid_spend ?? []);
  }, [cats.data]);
  const [err, setErr] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  // seed once per payee, and never again — `d` re-renders on every
  // refetch (focusManager refetches on app-foreground), and reseeding
  // from it would silently revert whatever the user had typed since
  const seededPayee = useRef<string | null>(null);
  // the bill's own fields as stored when the form was seeded (a ledger-fit
  // prefill differs from them, so it counts as a change): the one Save
  // sends the bill only when one of them moved, and only the ones that
  // did. The seed can be an old copy and `d` refetches behind the form, so
  // a field nobody touched is left to the server: another member's edit,
  // the nightly amount update or a rolled due date stands
  const [was, setWas] = useState<BillForm | null>(null);
  useEffect(() => {
    if (!d || seededPayee.current === payee) return;
    seededPayee.current = String(payee);
    const fit = takeBillPrefill(String(payee));
    setName(d.payee);
    setAmount(fit?.amount || String(d.amount));
    const seedDays = (fit ? fit.by_month_day : d.by_month_day) ?? null;
    setDays(seedDays);
    setFitDue(fit ? fit.next_due : null);
    setCadence(cadencePick(fit?.cadence || d.cadence, seedDays));
    setNextDue(fit?.next_due || (d.next_due ?? ""));
    setCap(d.cap !== null ? String(d.cap) : "");
    setCategory(d.category ?? "");
    setMatchCat(d.match_category);
    setShowToday(d.show_today);
    setTxnCat(d.txn_category ?? "");
    setFees((d.companions ?? []).map((c) => ({ tokens: c.tokens,
      amount: String(c.amount), window_days: String(c.window_days) })));
    setFeesDirty(false);
    setMerchants(d.merchants ?? []);
    setMerchantsDirty(false);
    // older-server path: stands in for `loan_account_id` (no link)
    setLoan(d.loan_account_id ?? "");
    setLoanTouched(false);
    // older-server path: stands in for `loan_part` and `prefill` (empty)
    const seedPart = d.loan_part != null ? String(d.loan_part)
      : String((d.loans ?? []).find((l) => l.id === d.loan_account_id)?.prefill ?? "");
    setPart(seedPart);
    setWas({
      name: d.payee, amount: String(d.amount),
      cadence: cadencePick(d.cadence, d.by_month_day ?? null),
      days: d.by_month_day ?? null,
      nextDue: d.next_due ?? "", cap: d.cap !== null ? String(d.cap) : "",
      category: d.category ?? "", matchCat: d.match_category,
      showToday: d.show_today, txnCat: d.txn_category ?? "",
      fees: (d.companions ?? []).map((c) => ({ tokens: c.tokens,
        amount: String(c.amount), window_days: String(c.window_days) })),
      merchants: d.merchants ?? [], loan: d.loan_account_id ?? "",
      part: seedPart });
  }, [d, payee]);
  const form: BillForm = { name, amount, cadence, days, nextDue, cap, category,
    matchCat, showToday, txnCat, fees, merchants, loan, part };
  const billChanged = was !== null
    && JSON.stringify(fieldsOf(form)) !== JSON.stringify(fieldsOf(was));
  // whose the bill is: picked and counted here, saved by the same Save;
  // held while an unsaved field moves what a pick would name
  const bp = useBillPerson(String(payee), was !== null && d
    ? { merchants: d.merchants ?? [],
        cadence: cadencePick(d.cadence, d.by_month_day ?? null),
        matchCat: d.match_category, category: d.category ?? "" } : null,
    { merchants, cadence, matchCat, category });
  const plan = billSavePlan(billChanged, bp.counted);
  const partSaved = d?.loan_part != null ? String(d.loan_part) : "";
  const loanDirty = !!d && loanTouched;
  const pickLoan = (id: string) => {
    setLoanTouched(true);
    setLoan(id);
    // a new loan starts from its own suggestion, never the old loan's part
    setPart(id === (d?.loan_account_id ?? "") && partSaved ? partSaved
      : String((d?.loans ?? []).find((l) => l.id === id)?.prefill ?? ""));
  };
  const isEnv = cadence.startsWith("ENVELOPE");

  // every write here reaches the schedule, the calendar and Today — and
  // the two screens this one sits on: the payee's history underneath
  // (it shows the amount and health just changed) and this form's own
  // source, which a reopen within the stale window would re-seed from
  // the pre-save copy. A rename or a delete drops that copy outright.
  const refreshAround = (o: { gone?: boolean; renamedTo?: string } = {}) => {
    qc.invalidateQueries({ queryKey: ["bills"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["calendar"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["today"], refetchType: "none" });
    // a bill's loan link moves that loan's payment on the Debt screen
    qc.invalidateQueries({ queryKey: ["debt-plan"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["payee-history", payee] });
    if (o.gone || (o.renamedTo && o.renamedTo !== payee))
      qc.removeQueries({ queryKey: ["bill", payee] });
    else qc.invalidateQueries({ queryKey: ["bill", payee] });
    if (o.renamedTo && o.renamedTo !== payee)
      qc.invalidateQueries({ queryKey: ["payee-history", o.renamedTo] });
  };
  const done = (o: { gone?: boolean; renamedTo?: string } = {}) => {
    refreshAround(o);
    router.back();
  };
  // what a save sends of the fields the cached copies below also hold
  const changed = (was: BillForm) => ({
      ...changedTerms({ ...was, pinned: was.showToday },
                      { ...form, pinned: showToday, days: fitDue === null
                          ? days : fitDaysFor(days, fitDue, nextDue,
                                              { cadence: was.cadence,
                                                due: was.nextDue }) },
                      nextDue),
      ...(nextDue && nextDue !== was.nextDue ? { next_due: nextDue } : {}),
      // category + its pool flag only travel on envelope saves, so an
      // occurrence edit can never strip detection's category from the
      // row — and only when one of them was changed, so saving something
      // else never re-sends the stored value (envelopeCategoryBody)
      ...(isEnv ? envelopeCategoryBody(
        { category: was.category, match_category: was.matchCat },
        { category, matchCat }) : {}),
      ...(txnCat !== was.txnCat ? { txn_category: txnCat } : {}) });
  const saveBill = async (sent: ReturnType<typeof changed>) => {
    const body = {
      payee: name.trim() || d!.payee, orig_payee: d!.payee,
      income: d!.income, ...sent,
      // only sent when edited, so a save from elsewhere keeps the identity
      ...(merchantsDirty ? { merchants } : {}),
      ...(loanDirty ? { loan_account_id: loan,
                        ...(loan ? { loan_part: part } : {}) } : {}),
      ...(feesDirty ? { companions: fees
          .filter((f) => f.tokens.trim() && f.amount.trim())
          .map((f) => ({ tokens: f.tokens.trim(), amount: parseMoneyDraft(f.amount) ?? NaN,
                         window_days: Number(f.window_days || 3) })) } : {}) };
    try {
      return await client!.billsSave(body);
    } catch (e) {
      // older-server path: stands in for an edit without `amount`, which
      // such a server refuses before it writes anything
      if (sent.amount === undefined && e instanceof ApiError
          && e.status === 400 && e.detail.startsWith("amount must be"))
        return client!.billsSave({ ...body, amount });
      throw e;
    }
  };
  const showSaved = (r: { payee: string }, sent: ReturnType<typeof changed>) => {
      // the screens behind this one show the saved values at once; the
      // refetches that follow only confirm them
      if (r.payee === d!.payee) {
        const { amount: typed, cap: capSent, ...rest } = sent;
        const amt = typed === undefined ? NaN : Number(typed);
        patchQuery<BillDetail>(qc, ["bill", payee], {
          ...rest,
          ...(Number.isFinite(amt) ? { amount: amt } : {}),
          ...(capSent !== undefined
            ? { cap: capSent === null ? null : Number(capSent) } : {}),
          ...(loanDirty ? { loan_account_id: loan || null,
                            loan_part: loan && part !== "" ? Number(part) : null } : {}) });
        // every window of the history page holds the same bill header
        qc.setQueriesData<BillsHistoryData>({ queryKey: ["payee-history", payee] },
          (old) => old && old.bill ? { ...old, bill: { ...old.bill,
            amount: Number.isFinite(amt) ? amt : old.bill.amount,
            ...(sent.cadence ? { cadence: sent.cadence } : {}),
            ...(sent.next_due ? { due_on: sent.next_due } : {}) } } : old);
      }
  };
  // the one Save: the bill's own fields when one changed, then the
  // counted person calls — a bill refused sends no call
  const save = useMutation({
    mutationFn: async () => {
      const sent = plan.bill && was ? changed(was) : null;
      const bill = sent ? await saveBill(sent) : null;
      return { bill, sent, form, ...(await bp.send(plan.rules)),
               rulesSent: plan.rules.length > 0 };
    },
    onMutate: () => { setErr(null); setNote(null); },
    onSuccess: (r) => {
      if (r.bill && r.sent) showSaved(r.bill, r.sent);
      if (r.rulesSent) bp.saved();
      if (r.why === null) { done({ renamedTo: r.bill?.payee }); return; }
      // a person call refused: the screen stays with the one line saying
      // what was saved. The bill's own changes that went are now the
      // form's starting point, so the next Save does not send them again.
      setErr(billRefusedWords(r.why, r.saved, !!r.bill));
      if (r.bill) {
        refreshAround({ renamedTo: r.bill.payee });
        if (r.bill.payee !== payee) router.setParams({ payee: r.bill.payee });
        else setWas({ ...r.form,
          days: r.form.cadence === TWICE_A_MONTH ? r.form.days : null });
      }
    },
    onError: (e) => setErr(errText(e)),
  });
  // The button sends the state it offered, so a screen gone stale under
  // another member's change cannot flip the bill back. The person stays
  // here and sees the state the server settled on — returning to the list
  // in silence hid the outcome.
  const toggle = useMutation({
    mutationFn: (disabled: boolean) => client!.billsToggle(d!.payee, disabled),
    onMutate: () => { setErr(null); setNote(null); },
    onSuccess: (r) => {
      patchQuery<BillDetail>(qc, ["bill", payee], { disabled: r.disabled });
      patchList<BillsData, Bill>(qc, ["bills"], "bills",
        (b) => b.payee === d!.payee, { disabled: r.disabled });
      setNote(billToggleNote(r.disabled));
      refreshAround();
    },
    onError: (e) => {
      setErr(errText(e));
      // renamed or deleted elsewhere: reload the list behind this screen
      // so the stale row goes
      if (e instanceof ApiError && e.status === 404)
        qc.invalidateQueries({ queryKey: ["bills"] });
    },
  });
  const del = useMutation({
    mutationFn: (mode: "archive" | "purge") =>
      client!.billsDelete(d!.payee, mode),
    onSuccess: () => done({ gone: true }),
    onError: (e) => setErr(errText(e)),
  });
  const askPurge = () => Alert.alert("Delete forever",
    "Permanently delete this bill? No archive copy is kept (ledger "
    + "transactions are untouched).",
    [{ text: "Delete forever", style: "destructive",
       onPress: () => del.mutate("purge") },
     { text: "Cancel", style: "cancel" }]);
  // one destructive write at a time — a slow request invites a second
  // click (double purge; double toggle silently nets to no change), and a
  // save racing an archive could bring the bill straight back
  // offline, every write here is greyed with "You're offline." beside it
  const offline = useOffline();
  const busy = save.isPending || toggle.isPending || del.isPending || offline;

  return (
    <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 24 }}>
      {/* reached with no bill named: nothing to load, so no spinner */}
      {!payee && <EmptyState title="Pick a bill on Bills & Income."
                             to="/bills" action="Bills & Income" />}
      {!!payee && query.isPending && <Skeleton />}
      {query.isError && !d && (
        <FailedLine q={query} what="this bill" />)}
      {d && (
        <>
          <Card>
            <H>{d.payee}</H>
            {withdrawnNote ? (
              <Note style={{ color: C.warn, fontSize: 12, marginBottom: 6 }}>
                {withdrawnNote}
              </Note>
            ) : null}
            <Text style={s.lbl}>
              Payee (renaming changes ledger matching)
            </Text>
            <TextInput {...fieldA11y("Payee (renaming changes ledger matching)")}
                       style={s.input} value={name} onChangeText={setName} />
            <Text style={s.lbl}>Amount</Text>
            <TextInput {...fieldA11y("Amount")}
                       style={s.input} value={amount} onChangeText={setAmount}
                       keyboardType="decimal-pad" />
            <Text style={s.lbl}>Cadence</Text>
            <View style={s.cadRow}>
              {/* the bill's saved interval and a ledger-fit prefill may
                  sit outside the standard list — keep both pickable, so
                  trying another chip never loses the bill's own cadence */}
              {withSeveralDays(cadenceChoices(d.cadences, [d.cadence,
                 cadence === TWICE_A_MONTH ? null : cadence]),
                 days ?? d.by_month_day)
                .map(([key, label]) => (
                <Pressable accessibilityRole="button" key={key}
                           style={[s.cad, cadence === key && s.cadOn]}
                           onPress={() => setCadence(key)}>
                  <Text style={{ color: cadence === key ? C.text : C.mut,
                                 fontSize: 12 }}>{label}</Text>
                </Pressable>
              ))}
            </View>
            <Text style={s.lbl}>Next due (YYYY-MM-DD)</Text>
            <TextInput {...fieldA11y("Next due (YYYY-MM-DD)")} style={s.input} value={nextDue}
                       onChangeText={setNextDue} autoCapitalize="none" />
            {/* an occurrence count, not a dollar pool — envelopes have
                no occurrence cap (the amount IS their pool) */}
            {!isEnv && (<>
              <Text style={s.lbl}>
                Occurrence cap (max per month, blank = none)
              </Text>
              <TextInput {...fieldA11y("Occurrence cap (max per month, blank = none)")}
                         style={s.input} value={cap} onChangeText={setCap}
                         keyboardType="number-pad" />
            </>)}
            {isEnv && (<>
              <Text style={s.lbl}>Envelope category</Text>
              {/* a list, storing the category's own key; a value typed
                  in an earlier version stays as its own choice
                  ("Custom: …") so opening the bill never loses it */}
              <View style={s.cadRow}>
                {envelopeCategoryChoices(
                  [...txnCatOptions.standard, ...txnCatOptions.own],
                  d.category, catLabel).map((c) => (
                  <Pressable accessibilityRole="button" key={c.value}
                             accessibilityState={{ selected: category === c.value }}
                             style={[s.cad, category === c.value && s.cadOn]}
                             onPress={() => {
                               setCategory(c.value);
                               // "count all … spending" was granted for
                               // one category: another starts unticked
                               // (the web's rule)
                               setMatchCat(c.value === (d.category ?? "").trim()
                                 ? d.match_category : false);
                             }}>
                    <Text style={{ color: C.text, fontSize: 13 }}>
                      {c.label}</Text>
                  </Pressable>
                ))}
              </View>
              {envelopeCategoryIsFood(category) && (
                <Text style={{ color: C.warn, fontSize: 12, marginTop: 4 }}>
                  {ENVELOPE_FOOD_WARNING}</Text>)}
              <View style={s.switchRow}>
                <Text style={{ color: C.text, fontSize: 14, flex: 1 }}>
                  Count all {category.trim() ? catLabel(category.trim()) : "category"} spending
                  toward the pool, even when the merchant doesn&apos;t
                  match
                  {/* the envelope's own charges carry another category
                      (the list row's charges_category, as on the web) */}
                  {listRow?.charges_category && category.trim()
                    && catLabel(listRow.charges_category) !== catLabel(category.trim())
                    ? ` — its charges this month are ${catLabel(listRow.charges_category)}`
                    : ""}
                </Text>
                <Switch value={matchCat && !!category.trim()}
                        disabled={!category.trim()}
                        accessibilityLabel={`Count all ${category.trim() ? catLabel(category.trim()) : "category"} spending toward the pool`}
                        onValueChange={setMatchCat}
                        trackColor={{ true: C.accent, false: C.hover }}
                        thumbColor={C.text} />
              </View>
            </>)}
            {!d.income && (<>
              <Text style={s.lbl}>Matched charges are categorized as</Text>
              <Text style={{ color: C.mut, fontSize: 12, marginBottom: 6 }}>
                For a merchant that is several things — other charges there
                keep their own category; a category you set on a row yourself
                always wins.
              </Text>
              <View style={s.cadRow}>
                <Pressable accessibilityRole="button" style={[s.cad, !txnCat && s.cadOn]}
                           onPress={() => setTxnCat("")}>
                  <Text style={{ color: C.text, fontSize: 13 }}>
                    merchant&apos;s category</Text>
                </Pressable>
                {txnCatOptions.standard.map((c) => (
                  <Pressable accessibilityRole="button"
                             key={c} style={[s.cad, txnCat === c && s.cadOn]}
                             onPress={() => setTxnCat(c)}>
                    <Text style={{ color: C.text, fontSize: 13 }}>
                      {catLabel(c)}</Text>
                  </Pressable>
                ))}
              </View>
              {txnCatOptions.own.length > 0 && (<>
                <Text style={s.lbl}>{OWN_CATEGORIES}</Text>
                <View style={s.cadRow}>
                  {txnCatOptions.own.map((c) => (
                    <Pressable accessibilityRole="button"
                               key={c} style={[s.cad, txnCat === c && s.cadOn]}
                               onPress={() => setTxnCat(c)}>
                      <Text style={{ color: C.text, fontSize: 13 }}>
                        {catLabel(c)}</Text>
                    </Pressable>
                  ))}
                </View>
              </>)}
            </>)}
            {/* older-server path: stands in for `loans` (no picker) */}
            {!d.income && !isEnv && (d.loans ?? []).length > 0 && (<>
              <Text style={s.lbl}>This bill pays down</Text>
              <Text style={{ color: C.mut, fontSize: 12, marginBottom: 6 }}>
                The Debt page plans that loan at this bill&apos;s pace when it
                pays more than the minimum.
              </Text>
              <View style={s.cadRow}>
                <Pressable accessibilityRole="button" style={[s.cad, !loan && s.cadOn]}
                           onPress={() => pickLoan("")}>
                  <Text style={{ color: C.text, fontSize: 13 }}>none</Text>
                </Pressable>
                {(d.loans ?? []).map((l) => (
                  <Pressable accessibilityRole="button"
                             key={l.id} style={[s.cad, loan === l.id && s.cadOn]}
                             onPress={() => pickLoan(l.id)}>
                    <Text style={{ color: C.text, fontSize: 13 }}>
                      {l.name}{l.mask ? ` ···${l.mask}` : ""}</Text>
                  </Pressable>
                ))}
              </View>
              {loan !== "" && (<>
                <Text style={s.lbl}>
                  Of each payment, how much goes to this loan itself (not
                  escrow, tax, insurance or another loan)?
                </Text>
                <TextInput {...fieldA11y("Of each payment, how much goes to this loan itself")}
                           style={s.input} keyboardType="decimal-pad"
                           placeholder="$" placeholderTextColor={C.mut}
                           value={part}
                           onChangeText={(v) => { setPart(v); setLoanTouched(true); }} />
              </>)}
            </>)}
            {!d.income && (
            <View style={s.switchRow}>
              <Text style={{ color: C.text, fontSize: 14, flex: 1 }}>
                Pin to Today (its own card + daily email)
              </Text>
              <Switch value={showToday}
                      accessibilityLabel="Pin to Today"
                      onValueChange={setShowToday}
                      trackColor={{ true: C.accent, false: C.hover }}
                      thumbColor={C.text} />
            </View>
            )}
            <View style={{ marginTop: 8 }}>
              <Text style={{ color: C.mut, fontSize: 12 }}>
                Merchants — the merchants this bill pays. Its charges are
                the ledger&apos;s rows under these names, whatever the
                bank&apos;s wording; empty = match by the words of the
                bill&apos;s name.
              </Text>
              <View style={[s.cadRow, { marginTop: 6 }]}>
                {merchants.map((m) => (
                  <Pressable accessibilityRole="button" key={m} style={[s.cad, s.cadOn]}
                             onPress={() => { setMerchantsDirty(true);
                               setMerchants(merchants.filter((x) => x !== m)); }}>
                    <Text style={{ color: C.text, fontSize: 13 }}>{m}  ×</Text>
                  </Pressable>
                ))}
              </View>
              {merchants.length < 20 && (
                <View style={{ flexDirection: "row", gap: 6,
                               alignItems: "center", marginTop: 6 }}>
                  <TextInput {...fieldA11y("Add a merchant")}
                             style={[s.input, { flex: 1 }]} value={newMerchant}
                             placeholder="add a merchant"
                             placeholderTextColor={C.mut}
                             onChangeText={setNewMerchant}
                             onSubmitEditing={() => addMerchant(newMerchant)} />
                  <Pressable accessibilityRole="button" onPress={() => addMerchant(newMerchant)}>
                    <Text style={{ color: C.accent, fontSize: 13 }}>add</Text>
                  </Pressable>
                </View>
              )}
              {suggestions.length > 0 && (
                <View style={s.cadRow}>
                  {suggestions.map((m) => (
                    <Pressable accessibilityRole="button"
                               key={m} style={s.cad} onPress={() => addMerchant(m)}>
                      <Text style={{ color: C.text, fontSize: 13 }}>{m}</Text>
                    </Pressable>
                  ))}
                </View>
              )}
            </View>
            {!d.income && !isEnv && (
            <View style={{ marginTop: 8 }}>
              <Text style={{ color: C.mut, fontSize: 12 }}>
                Fees &amp; add-ons — a fee that rides with this payment
                (a processor&apos;s convenience fee) counts with the bill
                when it lands within the window of the main charge.
              </Text>
              {fees.map((f, i) => (
                <View key={i} style={{ flexDirection: "row", gap: 6,
                                       alignItems: "center", marginTop: 6 }}>
                  <TextInput {...fieldA11y(`Fee ${i + 1}, words on the charge`)}
                             style={[s.input, { flex: 2 }]} value={f.tokens}
                             placeholder="words on the charge"
                             maxLength={FEE_WORDS_MAX}
                             placeholderTextColor={C.mut}
                             onChangeText={(v) => { setFeesDirty(true);
                               setFees(fees.map((x, j) =>
                                 j === i ? { ...x, tokens: v } : x)); }} />
                  <TextInput {...fieldA11y(`Fee ${i + 1}, amount`)}
                             style={[s.input, { width: 64 }]} value={f.amount}
                             placeholder="$" keyboardType="decimal-pad"
                             placeholderTextColor={C.mut}
                             onChangeText={(v) => { setFeesDirty(true);
                               setFees(fees.map((x, j) =>
                                 j === i ? { ...x, amount: v } : x)); }} />
                  <TextInput {...fieldA11y(`Fee ${i + 1}, window in days`)}
                             style={[s.input, { width: 44 }]}
                             value={f.window_days} keyboardType="number-pad"
                             placeholderTextColor={C.mut}
                             onChangeText={(v) => { setFeesDirty(true);
                               setFees(fees.map((x, j) =>
                                 j === i ? { ...x, window_days: v } : x)); }} />
                  <Text style={{ color: C.mut, fontSize: 12 }}>d</Text>
                  <Pressable accessibilityRole="button" onPress={() => { setFeesDirty(true);
                               setFees(fees.filter((_, j) => j !== i)); }}>
                    <Text style={{ color: C.bad, fontSize: 12 }}>remove</Text>
                  </Pressable>
                </View>
              ))}
              {fees.length < 8 && (
                <Pressable accessibilityRole="button" onPress={() => { setFeesDirty(true);
                             setFees([...fees, { tokens: "", amount: "",
                                                 window_days: "3" }]); }}
                           style={{ marginTop: 6 }}>
                  <Text style={{ color: C.accent, fontSize: 13 }}>
                    + add a fee</Text>
                </Pressable>
              )}
            </View>
            )}
            {!viewer && <BillPerson bp={bp} busy={busy} />}
            {!viewer && (<>
            <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8,
                           marginTop: 12 }}>
              <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                           busy && { opacity: 0.5 }]}
                         disabled={busy}
                         onPress={() => toggle.mutate(!d.disabled)}>
                <Text style={[s.btnText, { color: d.disabled
                                ? C.good : C.warn }]}>
                  {d.disabled ? "Enable" : "Disable"}
                </Text>
              </Pressable>
              <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                           busy && { opacity: 0.5 }]}
                         disabled={busy}
                         onPress={() => del.mutate("archive")}>
                <Text style={[s.btnText, { color: C.warn }]}>Archive</Text>
              </Pressable>
              <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                           busy && { opacity: 0.5 }]}
                         disabled={busy}
                         onPress={askPurge}>
                <Text style={[s.btnText, { color: C.bad }]}>
                  Delete forever
                </Text>
              </Pressable>
            </View>
            <Text style={[s.footer, { textAlign: "left", marginTop: 8 }]}>
              Disable excludes the bill from the budget while keeping it
              here. Archive keeps a restorable copy under Bills.
            </Text>
            </>)}
            {err ? (
              <Note bad style={{ color: C.bad, fontSize: 12, marginTop: 8 }}
                    onPress={() => setErr(null)}>{err}</Note>
            ) : null}
            {note ? (
              <Note style={{ color: C.mut, fontSize: 12, marginTop: 8 }}
                    onPress={() => setNote(null)}>{note}</Note>
            ) : null}
            {/* the screen's one Save — the bill and its person — last, at
                the right */}
            {!viewer && (<>
            <OfflineNote />
            <View style={{ flexDirection: "row", justifyContent: "flex-end",
                           marginTop: 12 }}>
              <Pressable accessibilityRole="button"
                         style={[s.btn, (busy || !plan.ready) && { opacity: 0.5 }]}
                         disabled={busy || !plan.ready}
                         onPress={() => save.mutate()}>
                <Text style={s.btnText}>Save</Text>
              </Pressable>
            </View>
            </>)}
          </Card>
        </>
      )}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  center: { color: C.mut, textAlign: "center", padding: 20 },
  lbl: { color: C.mut, fontSize: 12, marginTop: 10, marginBottom: 4 },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 15,
           paddingHorizontal: 10, paddingVertical: 8 },
  cadRow: { flexDirection: "row", flexWrap: "wrap", gap: 6 },
  cad: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
         borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  cadOn: { borderColor: C.accent, backgroundColor: C.hover },
  switchRow: { flexDirection: "row", alignItems: "center", gap: 8,
               marginTop: 12 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 18, paddingVertical: 9 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 14, fontWeight: "600" },
  footer: { color: C.mut, fontSize: 12, textAlign: "center", marginTop: 12 },
});
