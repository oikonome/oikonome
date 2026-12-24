// Import & sync — the web Import page, native: sync-now, file imports
// (bulk analyze → plan review → run), CSV column mapping with live
// preview, tax & income documents (SSA/1040/W-2), and undoable recent
// batches. One intake door: a single tax-named file routes to the tax
// pipeline; everything else goes through the bulk plan.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as DocumentPicker from "expo-document-picker";
import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Linking, Modal, Pressable, ScrollView, StyleSheet, Text,
         TextInput, View } from "react-native";
import PullRefresh from "../components/pull-refresh";

import { FailedLine, StaleLine } from "../components/loaded";
import { Card, H, HelpLink, KV, Pill, Note } from "../components/ui";
import { AccountChoice, discardPicked, errText, Batch, ColumnMappingNeeded, ImportOutcome,
         ImportResult, MappingNeeded, PickedFile, PlanFile, SyncStatus,
         ApiError, StoredDoc, TaxdocPlan, W2Match, TaxdocRow, YnabAccountsNeeded,
         YnabDestination }
  from "../lib/api";
import { BulkJob, BulkJobStatus, bulkJobHeadline, bulkJobLive, bulkJobPoll,
         choiceDetail, describedChoiceOptions, importCountText,
         keptRowsNote, keptRowsQuestion, money, parseMoneyDraft,
         planUnplaced, YNAB_SEVERAL, ynabAllAnswered, EMPTY_LINES,
         connectionStateWords }
  from "../lib/pure";
import { invalidateAfterRestore, patchQuery, removeFromList } from "../lib/cache";
import { analyzeFailed, analyzeSucceeded, handOffs, nextId, patchRow,
         photoRows, planKey, pressRead, readable, restoreAlone, routeDrop,
         runCapture, runFailed, runSettled, runStarted, startDrop, PHOTO_NAME_RE, type Drop,
         type Planned, type RunCapture } from "../lib/importDrop";
import { useSession } from "../lib/session";
import { useOwner, useSharedLock, useViewer } from "../lib/viewer";
import { C, mmddyy } from "../lib/theme";
import { checkbox, useSheetAnimation } from "../lib/a11y";
import { HistoryChoice } from "../components/wizard-history";
import { HISTORY_CHOICES, historyMonthsOf } from "../components/wizard-logic";
import { fieldA11y } from "../components/field";

// A whole-ledger restore runs as a background job on the server — a big
// archive takes minutes, longer than any request should be held open — so
// the screen polls it to the end. Same words the web app uses.
// The restore this app last refreshed after, by its start time: the server
// keeps reporting a finished job, and coming back to this screen must not
// throw the cache away again for the same one.
let refreshedRestore: string | null = null;

function RestoreProgressLine({ onDone }: { onDone: () => void }) {
  const { client } = useSession();
  const q = useQuery({
    queryKey: ["restore-progress"],
    queryFn: () => client!.restoreProgress(),
    enabled: !!client,
    refetchInterval: (query) =>
      query.state.data && query.state.data.state !== "running" ? false : 1500,
  });
  const st = q.data;
  // once per settled job, as the web's card: done or failed part-way, the
  // household's data is no longer what the screens hold. An older server
  // sends no start time; then once per visit, as before.
  const seenHere = useRef(false);
  useEffect(() => {
    if (!st || (st.state !== "done" && st.state !== "error")) return;
    const key = st.started_at ?? null;
    if (key === null ? seenHere.current : refreshedRestore === key) return;
    seenHere.current = true;
    if (key !== null) refreshedRestore = key;
    onDone();
  }, [st, onDone]);
  if (!st || st.state === "idle") return null;
  if (st.state === "error")
    return <Text style={{ color: C.bad, fontSize: 12 }}>
      {st.progress.error ?? "the restore failed"}</Text>;
  if (st.state === "done") {
    const r = st.progress.result;
    // rows the restore could not read are said apart from the result and
    // above it, as the web does; an older server sends no `skipped`, and
    // then nothing is shown for it
    const skipped = r?.skipped ?? [];
    const said = new Set(skipped.map((k) => k.sentence));
    const warnings = (r?.warnings ?? []).filter((w) => !said.has(w));
    return <View>
      {skipped.length > 0 && (
        <View style={{ marginBottom: 6 }} accessibilityLiveRegion="polite">
          <Text style={{ color: C.warn, fontWeight: "600" }}>
            Some rows could not be read and were left out</Text>
          {skipped.map((k) => (
            <Text key={k.table} style={{ color: C.warn }}>{k.sentence}</Text>
          ))}
        </View>
      )}
      <Text style={{ color: C.mut, fontSize: 12 }}>
        Restored {r?.imported ?? 0} transactions.
        {warnings.map((w) => ` ${w}.`).join("")}</Text>
    </View>;
  }
  const p = st.progress ?? {};
  return (
    <Text style={{ color: C.mut, fontSize: 12 }}>
      Restoring your export — this can take a few minutes, and it keeps
      going if you leave this screen.
      {p.table ? ` (${String(p.table).replace(/\.csv$/, "")}` +
        (p.rows ? ` · ${p.rows.toLocaleString()} rows)` : ")") : ""}
    </Text>
  );
}

// A folder import runs as a background job on the server: the submit
// answers at once and this card follows the job file by file until it
// settles, with a way to cancel the rest. Mounted unconditionally, like
// the restore line: the job outlives the screen, and coming back (or
// another device) finds it again through /jobs/current.
// a folder-import file's warnings and corrected rows, as the job status
// carries them per file
type FileChecks = { warnings?: string[]; corrected?: number;
                    skipped_older?: number };

// Rows older than the household's history window never reach the ledger,
// so an import that dropped some says how many and where the window is
// widened — otherwise a short count reads as a misread file. The web
// Import page's words, except where the window is widened: on the phone
// that is this screen's own history choice, not the Accounts page. The
// window is the owner's to change, so anyone else is pointed at them.
function OlderRowsNote({ n }: { n?: number }) {
  const { client } = useSession();
  const owner = useOwner();
  const settings = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client });
  if (!n || n <= 0) return null;
  const months = historyMonthsOf(settings.data?.history_months);
  const win = HISTORY_CHOICES.find(([v]) => v === months)?.[1];
  return (
    <Text style={s.mut}>
      {n} older row{n === 1 ? "" : "s"} left out
      {win ? ` — the history window is ${win}` : ""}; {owner
        ? "widen it on this screen or in the wizard"
        : "the household owner can widen it"} to bring{" "}
      {n === 1 ? "it" : "them"} in.
    </Text>
  );
}

function BulkJobCard({ onSettled }: { onSettled: (j: BulkJob) => void }) {
  const { client } = useSession();
  const qc = useQueryClient();
  // jobs this screen watched while they ran: only their settling
  // refreshes the ledger and hands a stuck CSV to the mapping step
  const watched = useRef(new Set<string>());
  const q = useQuery<BulkJobStatus>({
    queryKey: ["bulk-import-job"],
    queryFn: () => client!.bulkJob(),
    enabled: !!client,
    refetchInterval: (query) => bulkJobPoll(query.state.data),
  });
  const cancel = useMutation({
    mutationFn: (id: string) => client!.bulkCancel(id),
    onSuccess: (j) => qc.setQueryData(["bulk-import-job"], j),
    onError: (e) => Alert.alert("Could not cancel", errText(e)),
  });
  const job = q.data && q.data.state !== "idle" ? q.data as BulkJob : null;
  useEffect(() => {
    if (!job) return;
    if (bulkJobLive(job)) { watched.current.add(job.job_id); return; }
    if (watched.current.delete(job.job_id)) onSettled(job);
  }, [job, onSettled]);
  if (!job) return null;
  const live = bulkJobLive(job);
  return (
    <Card>
      <Text style={{ color: C.text, fontSize: 14, fontWeight: "700" }}>
        {bulkJobHeadline(job)}
      </Text>
      {live && (
        <Text style={s.mut}>
          {job.waiting ? "Waiting for the server to pick it up… " : ""}
          It keeps going if you leave this screen.
        </Text>
      )}
      {job.files.filter((f) => f.state !== "pending").map((f) => {
        // what the file's import asks the person to check, and the rows
        // it corrected: the same two the single-file outcome shows
        const n = f as typeof f & FileChecks;
        return (
          <View key={f.index}>
            <Text style={{ color: f.ok || f.state === "running" ? C.mut
                                                                : C.bad,
                           fontSize: 12 }}>
              • {f.name}: {f.state === "running" ? "importing…"
                : f.ok ? (f.restore_started ? "restoring…"
                          : importCountText(f, "file")
                            + (n.corrected
                              ? ` · corrected ${n.corrected} an earlier `
                                + "import read differently (sign or year)"
                              : ""))
                  : f.error}
            </Text>
            {f.ok ? <OlderRowsNote n={n.skipped_older} /> : null}
            {f.ok ? (n.warnings ?? []).map((w, i) => (
              <Text key={i} style={{ color: C.warn, fontSize: 12,
                                     marginLeft: 12 }}>
                ◦ {w}
              </Text>
            )) : null}
          </View>
        );
      })}
      {live && (
        <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet,
                           { alignSelf: "flex-start", marginTop: 8 },
                           (cancel.isPending || job.state === "cancelling")
                             && { opacity: 0.5 }]}
                   disabled={cancel.isPending || job.state === "cancelling"}
                   onPress={() => cancel.mutate(job.job_id)}>
          <Text style={[s.btnText, { color: C.text }]}>
            {job.state === "cancelling" ? "stopping after this file…"
              : "Cancel the rest"}
          </Text>
        </Pressable>
      )}
      {!live && (
        <Text style={s.mut}>
          Wrong file? Every import is a batch — undo it under Recent
          imports below.
        </Text>
      )}
    </Card>
  );
}

// A file whose name looks like a tax document goes to the tax pipeline.
// "_" counts as a separator, as file names use it ("W2_2023.pdf",
// "2023_TaxReturn.pdf"); an XML file is always an income record — the
// statement importer reads none, and ssa.gov hands earnings out as XML.
const TAXDOC_RE =
  /(?:^|[^a-z0-9])(w-?2|1040|ssa|earnings|transcript|tax[-_ ]?return)(?=[^a-z0-9]|$)/i;
// A photo never goes by its name: a camera file such as "IMG_1040.JPG"
// is not a tax form. Photos get a row of their own and wait for their
// button (PHOTO_NAME_RE, lib/importDrop).
const isTaxDoc = (f: PickedFile) => !PHOTO_NAME_RE.test(f.name)
  && (TAXDOC_RE.test(f.name) || /\.xml$/i.test(f.name) || /\bxml\b/i.test(f.mime ?? ""));
// A single export ZIP goes straight to the restore door, which streams it
// to disk under the restore cap; the plan's analyze step reads each file
// into memory under the much smaller statement cap.
const isArchive = (f: PickedFile) => /\.zip$/i.test(f.name);
// an export ZIP the analyze step could not read in full (the server then
// names the restore door on its row)
const isRestoreRow = (f: PlanFile) => f.kind === "Oikonome export ZIP"
  && (!!f.oversized || !!f.restore_door);

// What an undo says beyond "done": the overlap warning, and the rows it
// kept because the bank feed relies on them. A server that folds the
// kept-rows note into the warning is not repeated.
const undoNote = (r: { warning: string | null; note?: string | null }) => {
  const parts = r.warning ? [r.warning] : [];
  if (r.note && !(r.warning ?? "").includes(r.note)) parts.push(r.note);
  return parts.length ? parts.join(" ") : null;
};

// an import leaves out rows older than the STORED history window, so one
// pressed while a new choice is still saving would drop the very rows the
// person just asked for: every button that sends rows waits (the web's
// useHistorySaving, in its words)
const HISTORY_SAVING = "saving your history choice…";

// amount-convention choices, the web's exact labels
const SIGNS: [string, string][] = [
  ["bank", "bank CSV (negative = money out — most banks)"],
  ["plaid", "CSV positive = money out"],
  ["statement", "bank / checking statement (PDF)"],
  ["card", "credit-card statement (PDF — payments are credits)"],
  ["investment", "investment / brokerage statement (PDF or activity CSV)"],
];

/** Bottom-sheet single-select — the app's <select>. */
function AccountChoices({ choices, busy, onPick }: {
  choices: AccountChoice[]; busy?: boolean; onPick: (id: string) => void;
}) {
  return (
    <View style={{ marginTop: 6 }}>
      {choices.map((c) => (
        <View key={c.id} style={{ marginTop: 6 }}>
          <Pressable accessibilityRole="button"
                     style={[s.btn, s.btnQuiet, { alignSelf: "flex-start" },
                             busy && { opacity: 0.5 }]}
                     disabled={busy} onPress={() => onPick(c.id)}>
            <Text style={s.btnText}>
              {c.name}{c.mask ? ` …${c.mask}` : ""}
            </Text>
          </Pressable>
          <Text style={s.mut}>{choiceDetail(c)}</Text>
        </View>
      ))}
    </View>
  );
}

function OptionSheet({ title, open, options, onPick, onClose }: {
  title: string; open: boolean;
  options: [string, string][];
  onPick: (v: string) => void; onClose: () => void;
}) {
  const sheetAnim = useSheetAnimation();
  return (
    <Modal visible={open} animationType={sheetAnim} transparent
           onRequestClose={onClose}>
      <View style={s.sheetWrap}>
        <View style={s.sheet}>
          <Text style={s.sheetTitle}>{title}</Text>
          <ScrollView style={{ maxHeight: 420 }}>
            {options.map(([v, l], i) => (
              // index-qualified keys: duplicate column names are common
              // in bank exports and collide otherwise
              <Pressable accessibilityRole="button" key={`${i}-${v}`} style={s.optRow}
                         onPress={() => { onPick(v); onClose(); }}>
                <Text style={{ color: C.text, fontSize: 15 }}>{l}</Text>
              </Pressable>
            ))}
          </ScrollView>
          <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet, { alignSelf: "center" }]}
                     onPress={onClose}>
            <Text style={[s.btnText, { color: C.mut }]}>Close</Text>
          </Pressable>
        </View>
      </View>
    </Modal>
  );
}

export default function Imports() {
  const { client } = useSession();
  const viewer = useViewer();
  // restoring a whole export over this household is the owner's — a
  // member imports statements and files
  const owner = useOwner();
  // a restore lands the archive's mail relay and AI endpoints, which the
  // shared demonstration login may not point anywhere new — so the card
  // does not offer it one
  const lockGrant = useSharedLock("grant");
  const mayRestore = owner && !lockGrant;
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  const demo = !!me.data?.demo;
  const status = useQuery({
    queryKey: ["sync-status"],
    queryFn: () => client!.syncStatus(),
    enabled: !!client,
    refetchInterval: (q) =>
      q.state.data?.state === "running" ? 2500 : false,
  });
  const start = useMutation({
    mutationFn: () => client!.syncStart(),
    onSuccess: (r) => {
      // "Syncing…" shows now; the status poll takes over from here
      if (r.started)
        patchQuery<SyncStatus>(qc, ["sync-status"], { state: "running" });
      status.refetch();
    },
  });
  // per-connection outcome after a run — the web Maintenance card names
  // each connection's result instead of a bare "finished"
  const conns = useQuery({ queryKey: ["connections"],
    queryFn: () => client!.connections(), enabled: !!client,
    refetchInterval: () =>
      status.data?.state === "running" ? 4000 : false,
  });
  const batches = useQuery({
    queryKey: ["import-batches"],
    queryFn: () => client!.importBatches(),
    enabled: !!client,
  });
  const st = status.data?.state;
  // a finished sync means fresh numbers — but only on the running→done
  // edge; "done" persists and render-time invalidation loops
  const prevState = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (prevState.current === "running" && st === "done") {
      qc.invalidateQueries({ queryKey: ["today"], refetchType: "none" });
      qc.invalidateQueries({ queryKey: ["transactions"], refetchType: "none" });
    }
    prevState.current = st;
  }, [st, qc]);
  const refresh = () => {
    for (const k of ["import-batches", "today", "transactions", "accounts"])
      qc.invalidateQueries({ queryKey: [k] });
  };
  const restoreSettled = useCallback(() => invalidateAfterRestore(qc), [qc]);
  // undo is a mutation so a second tap while the rollback runs is
  // ignored rather than firing a second rollback, and the batch leaves
  // the list the moment the server confirms
  const undo = useMutation({
    mutationFn: ({ id, force }: { id: string; force?: boolean }) =>
      client!.importRollback(id, force),
    onSuccess: (r, { id }) => {
      removeFromList<{ batches: Batch[] }, Batch>(
        qc, ["import-batches"], "batches", (b) => b.id === id);
      refresh();
      const note = undoNote(r);
      if (note) Alert.alert("Undone with a note", note);
    },
    onError: (e, { id }) => {
      // rows only a note naming no feed account would keep: the server
      // asks the owner before deleting them, and the answer re-sends the
      // undo. A member is told why and offered nothing — deleting them
      // anyway is the owner's call.
      const q = keptRowsQuestion(e);
      const note = keptRowsNote(e) ?? (owner ? null : q);
      if (note !== null) { Alert.alert("Not undone", note); return; }
      if (q === null) { Alert.alert("Undo failed", errText(e)); return; }
      Alert.alert("Undo this import?", q, [
        { text: "Cancel", style: "cancel" },
        { text: "Undo anyway", style: "destructive",
          onPress: () => undo.mutate({ id, force: true }) },
      ]);
    },
  });

  // ---- the one intake door ----
  const [drop, setDrop] = useState<Drop<PickedFile> | null>(null);
  // each tax card under a hand-off id of its own
  const [taxFiles, setTaxFiles] =
    useState<{ id: number; file: PickedFile }[]>([]);
  const [outcome, setOutcome] = useState<ImportOutcome | null>(null);
  const [mapping, setMapping] = useState<MappingNeeded | null>(null);
  const [historyBusy, setHistoryBusy] = useState(false);
  const pick = async () => {
    const res = await DocumentPicker.getDocumentAsync(
      { multiple: true, copyToCacheDirectory: true });
    if (res.canceled || !res.assets.length) return;
    const files = res.assets.map((a) => (
      { uri: a.uri, name: a.name, mime: a.mimeType ?? undefined }));
    // the files this pick replaces (statements, a tax form) leave the
    // picker's cache folder now rather than at sign-out — but not those of
    // an import still running, which may come back to be mapped
    // (bulkSettled lets go of them)
    // — read now, after the picker closed: an import can start or settle
    // while it is open
    const running = new Set([...(submitted.current?.files ?? []),
                             ...inUse.current].map((f) => f.uri));
    for (const f of [...(drop?.uploaded ?? []), ...(drop?.photos ?? []),
                     ...taxFiles.map((t) => t.file),
                     ...(escalate.variables ? [escalate.variables.f] : [])])
      if (!running.has(f.uri)) void discardPicked(f.uri);
    setOutcome(null); setMapping(null);
    if (files.length === 1 && isArchive(files[0]) && mayRestore) {
      setTaxFiles([]); setDrop(null); restore.mutate(files[0]);
      return;
    }
    const d = routeDrop(nextId(), files, isTaxDoc);
    setTaxFiles(handOffs(d.nameTax));
    setDrop(d);
  };
  const restore = useMutation({
    mutationFn: (f: PickedFile) => client!.restoreArchive(f),
    onSuccess: (r) => {
      setOutcome(r.result?.restore_started ? null : r);
      qc.invalidateQueries({ queryKey: ["restore-progress"] });
      refresh();
    },
    onError: (e) => setOutcome(
      { result: { error: errText(e) }, mapping_needed: null }),
    // the archive is the whole ledger; the server has read the body by the
    // time it answers, so the picker's copy goes either way
    onSettled: (_r, _e, f) => { void discardPicked(f.uri); },
  });
  // a bulk row whose CSV columns defeated the detector escalates into
  // the single-file mapping flow, carrying the plan's decisions
  const escalate = useMutation({
    mutationFn: ({ f, accountId, sign, newName }:
        { f: PickedFile; accountId: string; sign: string;
          newName: string }) =>
      client!.importFile(f, accountId, sign, newName || undefined),
    onSuccess: (r) => {
      setOutcome(r);
      setMapping(r.mapping_needed);
      if (r.result) refresh();
    },
    // a failed re-submit must land in the red note, not vanish
    onError: (e) => setOutcome(
      { result: { error: errText(e) }, mapping_needed: null }),
    onSettled: () => { inUse.current = []; },
  });

  // Files on their way to the server now: the folder whose import is
  // starting (from the press until the server names its job), or the one
  // being sent alone for its mapping.
  const inUse = useRef<PickedFile[]>([]);

  // The folder this screen submitted, kept until its job settles: a CSV
  // whose columns the detector could not read comes back "import it alone
  // to map them", and the plan already chose its destination and
  // convention, so it escalates into the single-file mapping flow with
  // those.
  const submitted = useRef<{ jobId: string; decided: PlanFile[];
                             files: PickedFile[] } | null>(null);
  const bulkSettled = (job: BulkJob) => {
    const mine = submitted.current?.jobId === job.job_id
      ? submitted.current : null;
    submitted.current = null;
    // a CSV whose columns need mapping, or a YNAB register of several
    // accounts: both are finished one file at a time, on their own card
    const stuck = job.files.find(
      (x) => !x.ok && (String(x.error ?? "").includes("map them")
                       || YNAB_SEVERAL.test(String(x.error ?? ""))));
    const decided = stuck
      ? mine?.decided.find((f) => f.index === stuck.index) : undefined;
    const file = stuck ? mine?.files[stuck.index] : undefined;
    if (decided && file) {
      inUse.current = [file];
      escalate.mutate({ f: file, accountId: decided.account_id ?? "",
                        sign: decided.amount_sign,
                        newName: decided.new_account_name ?? "" });
    }
    // files a later pick replaced while this ran, now read for good
    const shown = new Set([...(drop?.uploaded ?? []),
                           ...taxFiles.map((t) => t.file)].map((f) => f.uri));
    for (const f of mine?.files ?? [])
      if (f !== file && !shown.has(f.uri)) void discardPicked(f.uri);
    // the ledger keys, and what an import can really have changed — a
    // background restore to watch, the wizard's progress, bills detected
    // from the new rows (and so the calendar's next-due dates), and the
    // reports and lenses the new history feeds
    refresh();
    if (job.restore_started)
      qc.invalidateQueries({ queryKey: ["restore-progress"] });
    qc.invalidateQueries({ queryKey: ["onboarding"] });
    qc.invalidateQueries({ queryKey: ["bills"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["calendar"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["report"] });
    qc.invalidateQueries({ queryKey: ["lens"] });
  };

  const res = outcome?.result;

  return (
    <ScrollView style={s.wrap} contentContainerStyle={{ paddingBottom: 24 }}
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                                      progressBackgroundColor={C.card}
                                      onRefresh={() => Promise.all([
                                        batches.refetch(), status.refetch()])} />}>
      <StaleLine query={batches} />
      <Card>
        <H>Sync</H>
        <Text style={s.mut}>
          {st === "running" ? "Pulling from your connected banks…"
            : st === "error"
              ? `Last sync failed: ${status.data?.progress.error ?? "unknown"}`
              : st === "done" ? "Last sync finished."
                : demo ? "Not available on the demo instance — synthetic data only."
                  : "Pull from your connected banks now."}
        </Text>
        {!viewer && !demo && (
        <View style={{ flexDirection: "row", marginTop: 8 }}>
          <Pressable accessibilityRole="button"
            style={[s.btn, (st === "running" || start.isPending)
                     && { opacity: 0.5 }]}
            disabled={st === "running" || start.isPending}
            onPress={() => start.mutate()}>
            <Text style={s.btnText}>
              {st === "running" ? "Syncing…" : "Sync now"}
            </Text>
          </Pressable>
        </View>
        )}
        {start.data && !start.data.started && (
          <Text style={{ color: C.warn, fontSize: 12, marginTop: 6 }}>
            {start.data.reason === "already running"
              ? "A sync is already running."
              : "Could not start a sync just now — try again shortly."}
          </Text>
        )}
        {start.isError && (
          <Text style={{ color: C.warn, fontSize: 12, marginTop: 6 }}>
            {errText(start.error)}
          </Text>
        )}
        {/* which connection ended how — the web Maintenance card's
            per-connection line, from the same status the dots read */}
        {st === "done" && (conns.data?.connections ?? []).length > 0 && (
          <Text style={{ color: (conns.data!.connections.some(
                           (c) => c.status && c.status !== "ok"))
                           ? C.warn : C.mut,
                         fontSize: 12, marginTop: 6 }}>
            {/* each connection's state in the words its Accounts row
                uses, never the raw status string */}
            {conns.data!.connections.map((c) =>
              `${c.institution_name ?? c.id}: ${connectionStateWords(c)}`)
              .join(" · ")}
          </Text>
        )}
      </Card>

      {viewer ? (
        <Text style={[s.mut, { textAlign: "center", padding: 12 }]}>
          View-only access — the instance owner manages imports.
        </Text>
      ) : (
        <>
          {demo && (
            <Text style={{ color: C.warn, fontSize: 12,
                           textAlign: "center" }}>
              Not available on the demo instance — synthetic data only.
            </Text>
          )}
          <Card>
            <H>Import files</H>
            <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start" },
                         (demo || historyBusy || escalate.isPending
                          || restore.isPending) && { opacity: 0.5 }]}
                       disabled={demo || historyBusy || escalate.isPending
                                 || restore.isPending}
                       onPress={pick}>
              <Text style={s.btnText}>
                {escalate.isPending || restore.isPending
                  ? "Reading…"
                  : historyBusy ? HISTORY_SAVING : "Choose files"}
              </Text>
            </Pressable>
            <Text style={[s.mut, { marginTop: 8 }]}>
              CSV · OFX/QFX · Quicken QIF · a text-layer PDF statement ·
              Mint / YNAB / Monarch / Copilot / Simplifi exports ·
              {mayRestore ? " an Oikonome export ZIP to restore ·" : ""} W-2,
              1040 and ssa.gov earnings records.
            </Text>
            {!owner && (
              <Text style={s.mut}>
                Restoring an Oikonome export over this household is the
                account owner's — ask them.
              </Text>
            )}
            <Text style={s.mut}>
              Formats are detected, categories mapped, rows your bank
              connection already covers skipped — and every import is
              undoable.
            </Text>
          </Card>

          {/* the household's history reach — the same setting the
              wizard's Connect step writes; a file's rows older than it are
              left out, and this is where the older-rows note sends people
              to widen it */}
          <Card>
            <HistoryChoice footnote={false} onBusy={setHistoryBusy}
                           style={{ marginTop: 0, paddingTop: 0,
                                    borderTopWidth: 0 }} />
          </Card>

          {res && (
            <Card>
              {res.error ? (
                <>
                  <Note bad style={{ color: C.bad, fontSize: 13 }}>
                    {res.error}
                  </Note>
                  {/* the file goes to the card picked; the YNAB card asks
                      on its own row */}
                  {!!res.choices?.length && !mapping && escalate.variables && (
                    <AccountChoices choices={res.choices}
                      busy={escalate.isPending || historyBusy}
                      onPick={(id) => escalate.mutate(
                        { ...escalate.variables!, accountId: id })} />
                  )}
                </>
              ) : (
                <>
                  <Note style={{ color: C.good, fontSize: 13,
                                 lineHeight: 19 }}>
                    {res.source ? (
                      <Text style={{ fontWeight: "700" }}>
                        {res.source} —{" "}
                      </Text>
                    ) : null}
                    {importCountText(res)}
                    {res.corrected
                      ? ` · corrected ${res.corrected} an earlier import `
                        + "read differently (sign or year)"
                      : ""}.
                  </Note>
                  <OlderRowsNote n={res.skipped_older} />
                  {res.note ? <Text style={s.mut}>{res.note}</Text> : null}
                  {res.kept_annotated ? (
                    <Text style={s.mut}>
                      Kept {res.kept_annotated} earlier row
                      {res.kept_annotated === 1 ? "" : "s"} on the picked
                      account: you had added notes, receipts or other
                      changes to {res.kept_annotated === 1 ? "it" : "them"}.
                    </Text>
                  ) : null}
                  {res.foreign_left ? (
                    <Text style={s.mut}>
                      Left {res.foreign_left} row
                      {res.foreign_left === 1 ? "" : "s"} on the picked
                      account that name one of these YNAB accounts but came
                      from another export — undo that import below if they
                      do not belong there.
                    </Text>
                  ) : null}
                  {Object.entries(res.split_accounts ?? {}).map(([n, c]) => (
                    <Text key={n} style={s.mut}>• {n}: {c} transactions</Text>
                  ))}
                  {(res.warnings ?? []).map((w, i) => (
                    <Text key={i} style={{ color: C.warn, fontSize: 12 }}>
                      • {w}
                    </Text>
                  ))}
                </>
              )}
            </Card>
          )}

          {mapping && mapping.kind === "ynab_accounts" && (
            <YnabAccountsCard key={mapping.token} need={mapping}
              saving={historyBusy}
              onDone={(r) => {
                // the same refusal contract as the column card below
                if (!r.error || r.expired) setMapping(null);
                setOutcome({ result: r, mapping_needed: null });
                refresh(); }} />
          )}
          {mapping && mapping.kind !== "ynab_accounts" && (
            <MappingCard key={mapping.token} need={mapping}
              saving={historyBusy}
              onDone={(r) => {
                // A refusal normally keeps the card up so the person can
                // fix the one column that was wrong instead of re-uploading
                // — the server hands back a fresh claim token when
                // correcting is still possible. `expired` says it is not:
                // the upload is gone, and a card that cannot submit must
                // not stay on screen, so close it and let the message send
                // them back to the file picker.
                if (!r.error || r.expired) setMapping(null);
                setOutcome({ result: r, mapping_needed: null });
                refresh(); }} />
          )}

          {/* Unconditional, and NOT gated on having just uploaded: the
              restore is a background job that outlives this screen, and
              the line's own copy promises exactly that. A person who
              navigates away and back must still see the job running, not
              learn it by picking the same archive again and being refused.
              It renders null when idle, so
              there is nothing to gate. Same shape as the web page. */}
          <RestoreProgressLine onDone={restoreSettled} />

          <BulkJobCard onSettled={bulkSettled} />

          {drop && (drop.uploaded.length > 0 || drop.photos.length > 0) && (
            <PlanReview drop={drop} saving={historyBusy}
              onStarting={(files) => { inUse.current = files; }}
              onRefused={(files) => {
                inUse.current = [];
                // files a later pick replaced meanwhile
                const shown = new Set([...drop.uploaded,
                  ...taxFiles.map((t) => t.file)].map((f) => f.uri));
                for (const f of files)
                  if (!shown.has(f.uri)) void discardPicked(f.uri);
              }}
              onSubmitted={(job, decided, files) => {
                inUse.current = [];
                submitted.current = { jobId: job.job_id, decided, files };
                if (job.restore_started)
                  qc.invalidateQueries({ queryKey: ["restore-progress"] });
                // a plan with nothing left to run (an archive alone) is
                // settled in the submit's own answer
                if (!bulkJobLive(job)) bulkSettled(job);
              }}
              onTaxDocs={(fs) => setTaxFiles((t) => [...t, ...handOffs(fs)])}
              onRestore={mayRestore ? (f) => {
                setDrop(null); restore.mutate(f);
              } : undefined} />
          )}

          {taxFiles.map((t) => (
            <TaxDocsCard key={t.id} file={t.file} />
          ))}
          <StoredDocuments readOnly={viewer || demo} />
        </>
      )}

      <Card>
        <H>Recent imports</H>
        {batches.isPending && <Text style={s.mut}>Loading…</Text>}
        {/* a failed read is not "no imports": no undo, and it says so */}
        {batches.data === undefined && batches.isError && (
          <FailedLine q={batches} what="the recent imports" />)}
        {(batches.data?.batches ?? []).slice(0, 15).map((b) => (
          <View key={b.id} style={{ flexDirection: "row",
                                    alignItems: "center", gap: 8 }}>
            <View style={{ flex: 1 }}>
              {/* source ALWAYS shows (the web's Source pill) — a
                  filename alone hides which importer wrote the rows */}
              <KV k={`${mmddyy(b.created_at)} · ${
                      b.filename ? `${b.filename} · ` : ""}${b.source}`}
                  v={b.row_count !== null ? `${b.row_count} rows` : "—"}
                  tone="mut" />
            </View>
            {!viewer && !demo && (
              <Text style={[{ color: C.accent, fontSize: 12, padding: 4 },
                            undo.isPending && undo.variables?.id === b.id
                              && { opacity: 0.4 }]}
                    onPress={() => !undo.isPending && Alert.alert("Undo import",
                      `Remove all ${b.row_count ?? 0} rows from this import?`
                      + (b.annotations ? ` ${b.annotations} receipt${b.annotations === 1 ? "" : "s"}/note${b.annotations === 1 ? "" : "s"}/pairing${b.annotations === 1 ? "" : "s"} added to these rows since will be lost too.` : ""),
                      [{ text: "Undo", style: "destructive",
                         onPress: () => undo.mutate({ id: b.id }) },
                       { text: "Cancel", style: "cancel" }])}>
                {undo.isPending && undo.variables?.id === b.id ? "undoing…" : "undo"}
              </Text>
            )}
          </View>
        ))}
        {(batches.data?.batches.length ?? 0) > 15 && (
          <Text style={s.mut}>
            showing 15 of {batches.data!.batches.length} imports
          </Text>
        )}
        {batches.data && batches.data.batches.length === 0 && (
          <Text style={s.mut}>{EMPTY_LINES.imports}</Text>
        )}
        {/* accounts filled from files no batch here imported: the
            server's words (web same) */}
        {batches.data && batches.data.batches.length === 0
          && batches.data.older_imports_line ? (
          <Text style={[s.mut, { fontSize: 12 }]}>
            {batches.data.older_imports_line}</Text>
        ) : null}
      </Card>
      <HelpLink topic="import-history" />
    </ScrollView>
  );
}

// ---- bulk analyze → review → run ----
function PlanReview({ drop, saving, onStarting, onRefused, onSubmitted,
                      onTaxDocs, onRestore }: {
  // the latest pick: its plan rows index into drop.uploaded, its photo
  // rows into drop.photos (lib/importDrop, the web's twin)
  drop: Drop<PickedFile>;
  // a history choice is still being saved (HISTORY_SAVING)
  saving: boolean;
  // Import was pressed: the files the server is about to be asked for...
  onStarting: (files: PickedFile[]) => void;
  // ...and the server would not start it
  onRefused: (files: PickedFile[]) => void;
  // the plan as it was submitted, with the job the server made of it and
  // the files its rows index into
  onSubmitted: (job: BulkJob, decided: PlanFile[], files: PickedFile[]) => void;
  // a row pressed "Read as tax document" goes to the tax card; an archive
  // the server says belongs on the restore door goes there
  onTaxDocs: (fs: PickedFile[]) => void;
  onRestore?: (f: PickedFile) => void;
}) {
  const { client } = useSession();
  const qc = useQueryClient();
  type Plan = { token: string; files: PlanFile[]; restore_door?: string | null };
  // Every answer and press below acts only for the pick it was made for,
  // and only while that pick is the latest (specs/tax-documents.md).
  const latest = useRef(0);
  latest.current = drop.id;
  const [planned, setPlannedState] = useState<Planned<Plan> | null>(null);
  // presses read the state as it is now, not as the last render saw it,
  // so a double press is one read
  const plannedRef = useRef(planned);
  const setPlanned = (p: Planned<Plan> | null) => {
    plannedRef.current = p; setPlannedState(p);
  };
  const [err, setErr] = useState<{ dropId: number; text: string } | null>(null);
  const [signFor, setSignFor] = useState<number | null>(null);
  const [destFor, setDestFor] = useState<number | null>(null);
  const readAsTax = (rowDropId: number, key: string) => {
    const r = pressRead(plannedRef.current, latest.current, rowDropId,
                        drop, key);
    if (!r.file) return;
    setPlanned(r.planned);
    onTaxDocs([r.file]);
  };
  const accounts = useQuery({ queryKey: ["accounts"],
    queryFn: () => client!.accounts(), enabled: !!client });
  const analyze = useMutation({
    mutationFn: (d: Drop<PickedFile>) => client!.bulkAnalyze(d.uploaded),
    onSuccess: (p, d) => {
      if (d.id !== latest.current) return;
      setErr(null);
      // one export ZIP and nothing else: the restore door takes it,
      // whatever its size (p.restore_door at the top, or its row's)
      const big = restoreAlone(d, p, isRestoreRow);
      if (big && onRestore) { setPlanned(null); onRestore(big); return; }
      setPlanned(analyzeSucceeded(plannedRef.current, latest.current, d, p));
    },
    onError: (e, d) => {
      if (!analyzeFailed(d, latest.current)) return;
      // one archive too large for this door: the refusal names the
      // restore door, which streams it to disk under a far larger cap
      const body = (e as { body?: { restore_door?: string } }).body;
      if (body?.restore_door && d.uploaded.length === 1 && !d.photos.length
          && onRestore) {
        setPlanned(null); onRestore(d.uploaded[0]); return;
      }
      setErr({ dropId: d.id, text: errText(e) });
    },
  });
  const analyzeRef = useRef(analyze.mutate);
  analyzeRef.current = analyze.mutate;
  // a new pick starts with its own rows; only its non-photo files go to
  // the plan door, and nothing goes when it holds none. Drop identity IS
  // the trigger.
  useEffect(() => {
    setErr(null);
    const st = startDrop<PickedFile, Plan>(drop);
    setPlanned(st.planned);
    if (st.analyze) analyzeRef.current(drop);
  }, [drop]);
  const view = planned && planned.dropId === drop.id ? planned : null;
  const plan = view?.plan ?? null;
  const viewId = view?.dropId ?? 0;
  const photos = view ? photoRows(drop) : [];
  const shownErr = err && err.dropId === drop.id ? err.text : null;
  const reading = analyze.isPending && analyze.variables?.id === drop.id;
  const patch = (i: number, p: Partial<PlanFile>) =>
    setPlanned(patchRow(plannedRef.current, viewId, i, p));
  const run = useMutation({
    // the WHOLE edited plan array is posted back — skip is expressed by
    // action, not by omission
    mutationFn: (c: RunCapture<PickedFile, Plan>) =>
      client!.bulkRun(c.token, c.files),
    onMutate: (c) => onStarting(c.uploaded),
    onSuccess: (job, c) => {
      // the files import in the background from here: the job card takes
      // over, and the plan's decisions go with it for the mapping step
      qc.setQueryData(["bulk-import-job"], job);
      onSubmitted(job, c.files, c.uploaded);
      setPlanned(runSettled(plannedRef.current, c));
    },
    onError: (e, c) => {
      onRefused(c.uploaded);
      setPlanned(runFailed(plannedRef.current, c));
      if (c.dropId === latest.current)
        setErr({ dropId: c.dropId, text: errText(e) });
    },
  });

  // once submitted, the job card shows the outcome; this one has only an
  // analyze in flight, a plan to review, or an error to say
  if (!view && !reading && !shownErr) return null;
  // the button, or where the file went: one press is one read
  const readLine = (key: string) => view!.read.has(key) ? (
    <Text style={s.mut}>Opened under Tax & income document below.</Text>
  ) : (
    <Text accessibilityRole="button"
          style={{ color: C.accent, fontSize: 12 }}
          onPress={() => readAsTax(viewId, key)}>
      Read as tax document
    </Text>
  );
  const importable = (plan?.files ?? []).filter(
    (f) => f.action === "import");
  // a row the server could not place (cards sharing their last four)
  // waits for a pick; the server would refuse the whole plan without one
  const unplaced = planUnplaced(plan?.files ?? []).length > 0;
  const acctName = (f: PlanFile) => {
    if (f.choices?.length)
      return describedChoiceOptions(f.choices).find(([id]) =>
        id === f.account_id)?.[1] ?? "choose one…";
    return f.account_id === null ? "new account…"
      : accounts.data?.accounts.find((a) => a.id === f.account_id)?.name
        ?? f.account_id;
  };
  const destRow = plan?.files.find((f) => f.index === destFor);
  return (
    <Card>
      {reading && (
        <Text style={s.mut}>
          reading {drop.uploaded.length} file{drop.uploaded.length === 1 ? "" : "s"}…
        </Text>
      )}
      {/* an analyze failure has no plan to hang the error on — say it
          here or the card renders empty */}
      {shownErr && !plan ? (
        <Text style={{ color: C.bad, fontSize: 12 }}>{shownErr}</Text>
      ) : null}
      {view && (
        <>
          <H>What we found</H>
          <Text style={s.mut}>
            Nothing is imported until you press the button — change any
            destination or convention first.
          </Text>
          {(plan?.files ?? []).map((f) => (
            <View key={f.index}
                  style={[s.planRow,
                          f.action === "skip" && { opacity: 0.45 }]}>
              <View style={{ flexDirection: "row", alignItems: "center",
                             gap: 8 }}>
                <Text style={{ color: f.action === "import"
                                 ? C.accent : C.mut, fontSize: 18 }}
                      {...checkbox(f.action === "import", `Import ${f.name}`)}
                      onPress={() => {
                        if (f.kind === "unsupported" || f.oversized
                            || f.kind === "photo"
                            || view.read.has(planKey(f.index))) return;
                        patch(f.index, { action: f.action === "import"
                                           ? "skip" : "import" });
                      }}>
                  {f.action === "import" ? "☑" : "☐"}
                </Text>
                <Text style={{ color: C.text, fontSize: 13, flex: 1,
                               fontWeight: "600" }} numberOfLines={1}>
                  {f.name}
                </Text>
                <Pill text={f.kind} />
              </View>
              {f.kind === "Oikonome export ZIP" ? (
                <Text style={s.mut}>into: whole instance</Text>
              ) : (
                <Text style={s.mut}
                      onPress={() => setDestFor(f.index)}>
                  into:{" "}
                  <Text style={{ color: C.accent }}>
                    {acctName(f)} ▾
                  </Text>
                </Text>
              )}
              {f.account_id === null && !f.choices?.length
                && f.kind !== "Oikonome export ZIP" && (
                <TextInput {...fieldA11y(`New account name for ${f.name}`)}
                           style={s.input} placeholder="new account name"
                           placeholderTextColor={C.mut}
                           value={f.new_account_name}
                           onChangeText={(v) =>
                             patch(f.index, { new_account_name: v })} />
              )}
              <Text style={s.mut} onPress={() => setSignFor(f.index)}>
                if amounts look backwards:{" "}
                <Text style={{ color: f.sign_certain ? C.accent : C.warn }}>
                  {SIGNS.find(([v]) => v === f.amount_sign)?.[1]
                    ?? f.amount_sign} ▾
                </Text>
                {!f.sign_certain ? "  ⚠ unsure — verify" : ""}
              </Text>
              {f.note ? <Text style={s.mut}>{f.note}</Text> : null}
              {readable(f) && drop.uploaded[f.index]
                ? readLine(planKey(f.index)) : null}
              {isRestoreRow(f) && onRestore && drop.uploaded[f.index] ? (
                <Text style={{ color: C.accent, fontSize: 12 }}
                      onPress={() => onRestore(drop.uploaded[f.index])}>
                  restore it on its own
                </Text>
              ) : null}
            </View>
          ))}
          {/* a photo is never sent for the plan: its row is drawn here,
              greyed and unticked, and read only on a press */}
          {photos.map((r) => (
            <View key={r.key} style={[s.planRow, { opacity: 0.45 }]}>
              <View style={{ flexDirection: "row", alignItems: "center",
                             gap: 8 }}>
                <Text style={{ color: C.mut, fontSize: 18 }}
                      {...checkbox(false, `Import ${r.name}`)}>☐</Text>
                <Text style={{ color: C.text, fontSize: 13, flex: 1,
                               fontWeight: "600" }} numberOfLines={1}>
                  {r.name}
                </Text>
                <Pill text={r.kind} />
              </View>
              <Text style={s.mut}>{r.note}</Text>
              {readLine(r.key)}
            </View>
          ))}
          {shownErr && plan ? (
            <Note bad style={{ color: C.bad, fontSize: 12 }}>{shownErr}</Note>
          ) : null}
          {/* photos alone have no plan to run: their rows are all */}
          {plan ? (
          <Pressable accessibilityRole="button" style={[s.btn, { alignSelf: "flex-start",
                       marginTop: 8 },
                       (saving || run.isPending || !importable.length
                        || unplaced) && { opacity: 0.5 }]}
                     disabled={saving || run.isPending || !importable.length
                               || unplaced}
                     onPress={() => {
                       // the plan as it stands at the press, for the pick it is
                       const c = runCapture(plannedRef.current,
                                            latest.current, drop);
                       if (c) {
                         setPlanned(runStarted(plannedRef.current, c));
                         run.mutate(c);
                       }
                     }}>
            <Text style={s.btnText}>
              {run.isPending ? "starting…" : saving ? HISTORY_SAVING
                : `Import ${importable.length} file${
                    importable.length === 1 ? "" : "s"}`}
            </Text>
          </Pressable>
          ) : null}
        </>
      )}
      <OptionSheet title="Amount convention" open={signFor !== null}
        options={SIGNS}
        onPick={(v) => signFor !== null
          && patch(signFor, { amount_sign: v, sign_certain: true })}
        onClose={() => setSignFor(null)} />
      <OptionSheet title="Destination account" open={destFor !== null}
        options={destRow?.choices?.length
          // only the accounts the file could mean: a new account under
          // the same number would lead back to the same question
          ? describedChoiceOptions(destRow.choices)
          : [["__new__", "new account…"],
            ...(accounts.data?.accounts ?? []).map((a) =>
              [a.id, `${a.name}${a.mask ? ` …${a.mask}` : ""}`] as
                [string, string])]}
        onPick={(v) => destFor !== null
          && patch(destFor,
                   { account_id: v === "__new__" ? null : v })}
        onClose={() => setDestFor(null)} />
    </Card>
  );
}

// ---- a YNAB register of several accounts: where each one goes ----
// A checking account and a card in one file: each goes where the person
// says — an account here, a new one, or nowhere. Nothing is matched by
// name, because a card's lines put on checking count twice. Same card as
// the web Import page.
function YnabAccountsCard({ need, saving, onDone }: {
  need: YnabAccountsNeeded;
  saving: boolean;
  onDone: (r: ImportResult) => void;
}) {
  const { client } = useSession();
  const accounts = useQuery({ queryKey: ["accounts"],
    queryFn: () => client!.accounts(), enabled: !!client });
  // a correctable refusal re-parks the file under a new token
  const [token, setToken] = useState(need.token);
  // unanswered, "skip", "__new__", or an account id
  const [dest, setDest] = useState<Record<string, string>>({});
  const [newName, setNewName] = useState<Record<string, string>>(() =>
    Object.fromEntries(need.accounts.map((a) => [a.name, a.name])));
  // removing what an earlier import left on the picked account is the
  // default when there is something to remove; the person can keep it
  const [remove, setRemove] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(need.accounts.map((a) => [a.name,
                                                 a.stored_on_pick > 0])));
  const [destFor, setDestFor] = useState<string | null>(null);
  // a new-account name that leads to several cards: the ones it could
  // mean, asked under the YNAB account it was typed for
  const [asked, setAsked] = useState<{ for: string;
                                       choices: AccountChoice[] } | null>(null);
  // the account picked from those choices, with the name typed that led
  // there: sent together, so the pick is remembered under that name
  const [picked, setPicked] = useState<Record<string, { id: string;
                                                        typed: string }>>({});
  const names = need.accounts.map((a) => a.name);
  const nameOf = (id: string) =>
    accounts.data?.accounts.find((a) => a.id === id)?.name ?? id;
  const pickName = need.pick ? nameOf(need.pick) : "the picked account";
  const shown = (v: string | undefined) =>
    !v ? "choose…" : v === "skip" ? "skip — don't import"
      : v === "__new__" ? "new account…" : nameOf(v);
  const finish = useMutation({
    mutationFn: () => {
      const answers: Record<string, YnabDestination> = {};
      const removing: Record<string, boolean> = {};
      for (const n of names) {
        answers[n] = dest[n] === "__new__"
          ? { new: (newName[n] ?? "").trim() }
          : picked[n]?.id === dest[n] ? picked[n] : dest[n];
        removing[n] = !!remove[n] && dest[n] !== need.pick;
      }
      return client!.importYnabAccounts(token, answers, removing);
    },
    onSuccess: (r) => {
      if (r.result.token) setToken(r.result.token);
      setAsked(r.result.choices?.length && r.result.choice_for !== undefined
        ? { for: r.result.choice_for, choices: r.result.choices } : null);
      onDone(r.result);
    },
    onError: (e) => onDone({ error: errText(e) }),
  });
  const ready = ynabAllAnswered(names, dest, newName);
  const removing = need.accounts.some((a) => a.stored_on_pick > 0
    && remove[a.name] && !!dest[a.name] && dest[a.name] !== need.pick);
  return (
    <Card>
      <H>Where does each YNAB account go?</H>
      <Text style={s.mut}>
        {need.filename} holds {need.accounts.length} YNAB accounts. Choose
        an account for each, or skip it — nothing is imported until every
        one has an answer.
      </Text>
      {need.accounts.map((a) => (
        <View key={a.name} style={s.planRow}>
          <Text style={{ color: C.text, fontSize: 13, fontWeight: "600" }}>
            {a.label}
          </Text>
          <Text style={s.mut}>
            {a.rows} row{a.rows === 1 ? "" : "s"} ·{" "}
            {mmddyy(a.first_date)}–{mmddyy(a.last_date)}
          </Text>
          <Text style={s.mut} onPress={() => setDestFor(a.name)}>
            into:{" "}
            <Text style={{ color: dest[a.name] ? C.accent : C.warn }}>
              {shown(dest[a.name])} ▾
            </Text>
          </Text>
          {dest[a.name] === "__new__" && (
            <TextInput {...fieldA11y(`New account name for ${a.name}`)}
                       style={s.input} placeholder="new account name"
                       placeholderTextColor={C.mut}
                       value={newName[a.name] ?? ""}
                       onChangeText={(v) =>
                         setNewName({ ...newName, [a.name]: v })} />
          )}
          {asked?.for === a.name && dest[a.name] === "__new__" && (
            <AccountChoices choices={asked.choices}
              onPick={(id) => {
                setDest({ ...dest, [a.name]: id });
                setPicked({ ...picked, [a.name]:
                  { id, typed: (newName[a.name] ?? "").trim() } });
                setAsked(null); }} />
          )}
          {a.stored_on_pick > 0 && !!dest[a.name]
            && dest[a.name] !== need.pick && (
            <Text style={s.mut}
                  {...checkbox(!!remove[a.name], `remove the ${a.stored_on_pick} row`
                    + `${a.stored_on_pick === 1 ? "" : "s"} an earlier import of `
                    + `this file put on ${pickName}`)}
                  onPress={() => setRemove({ ...remove,
                                             [a.name]: !remove[a.name] })}>
              <Text style={{ color: C.accent, fontSize: 16 }}>
                {remove[a.name] ? "☑" : "☐"}
              </Text>
              {" "}remove the {a.stored_on_pick} row
              {a.stored_on_pick === 1 ? "" : "s"} an earlier import of this
              file put on {pickName}
            </Text>
          )}
        </View>
      ))}
      {removing && (
        <Text style={s.mut}>
          Rows you have added notes, receipts or other changes to are kept.
          Undoing this import later does not bring removed rows back.
        </Text>
      )}
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 8 },
                   (saving || !ready || finish.isPending)
                     && { opacity: 0.5 }]}
                 disabled={saving || !ready || finish.isPending}
                 onPress={() => finish.mutate()}>
        <Text style={s.btnText}>
          {finish.isPending ? "importing…" : saving ? HISTORY_SAVING
            : "Import these accounts"}
        </Text>
      </Pressable>
      <OptionSheet title="Into which account" open={destFor !== null}
        options={[
          ...(accounts.data?.accounts ?? []).map((x) =>
            [x.id, `${x.name}${x.mask ? ` …${x.mask}` : ""}`] as
              [string, string]),
          ["__new__", "new account…"],
          ["skip", "skip — don't import"]]}
        onPick={(v) => destFor !== null
          && setDest((d) => ({ ...d, [destFor]: v }))}
        onClose={() => setDestFor(null)} />
    </Card>
  );
}

// ---- CSV column mapping with live preview ----
function MappingCard({ need, saving, onDone }: {
  need: ColumnMappingNeeded;
  saving: boolean;
  onDone: (r: ImportResult) => void;
}) {
  const { client } = useSession();
  const [cols, setCols] = useState<Record<string, string>>({
    date_col: "", amount_col: "", name_col: "", merchant_col: "",
    category_col: "", debit_col: "", credit_col: "" });
  const [pickFor, setPickFor] = useState<string | null>(null);
  const [dc, setDc] = useState(false);
  // The claim token can be REPLACED by a refusal. Finishing the import
  // consumes the stashed upload, and the commonest mapping mistake — the
  // wrong date column — is only caught while the rows are being parsed,
  // after that has happened. The server re-stashes the same file and
  // returns a new token; submitting the old one again would only ever
  // answer "upload expired".
  const [token, setToken] = useState(need.token);
  const finish = useMutation({
    mutationFn: () => client!.importMapped(token, cols),
    onSuccess: (r) => {
      if (r.result.token) setToken(r.result.token);
      onDone(r.result);
    },
    onError: (e) => onDone({ error: errText(e) }),
  });
  // either one signed Amount or a one-sided column unlocks import: a file
  // that only carries Withdrawals and no Deposits imports fine, so ONE of
  // the three is enough, matching what the server accepts
  const ready = !!(cols.date_col && cols.name_col
    && (cols.amount_col || cols.debit_col || cols.credit_col));
  // A column is named by its POSITION ("#3"), not its header text:
  // duplicate column names are common in bank exports, and by name the two
  // would be one choice — the preview reading the first while the import
  // read the last. The server reads "#n" as the n-th cell. Same as web.
  const colLabel = (i: number) => {
    const h = need.header[i] ?? "";
    const dup = need.header.indexOf(h) !== need.header.lastIndexOf(h);
    return dup ? `${h} (column ${i + 1})` : h;
  };
  const colIndex = (col: string) =>
    col.startsWith("#") ? Number(col.slice(1)) : -1;
  const at = (row: string[], col: string) => {
    const i = colIndex(col);
    return i >= 0 ? (row[i] ?? "—") : "—";
  };
  const FIELDS: [string, string, boolean][] = [
    ["date_col", "Date column", true],
    ["amount_col", "Amount column", false],
    ["name_col", "Description / payee column", true],
    ["merchant_col", "Merchant column (optional)", false],
    ["category_col", "Category column (optional)", false],
  ];
  return (
    <Card>
      <H>Map the columns</H>
      <Text style={s.mut}>
        Couldn&apos;t auto-detect{" "}
        <Text style={{ fontWeight: "700" }}>{need.filename}</Text> — pick
        which column is which:
      </Text>
      {FIELDS.map(([k, label]) => (
        <Text key={k} style={[s.mut, { marginTop: 4 }]}
              onPress={() => setPickFor(k)}>
          {label}:{" "}
          <Text style={{ color: C.accent }}>
            {cols[k] ? colLabel(colIndex(cols[k])) : "— pick —"} ▾
          </Text>
        </Text>
      ))}
      <Text style={{ color: C.accent, fontSize: 12, marginTop: 6 }}
            onPress={() => setDc((x) => !x)}>
        {dc ? "▾" : "▸"} No single Amount column? Map Debit and/or Credit
        instead — either one alone is fine
      </Text>
      {dc && (["debit_col", "credit_col"] as const).map((k) => (
        <Text key={k} style={[s.mut, { marginTop: 4 }]}
              onPress={() => setPickFor(k)}>
          {k === "debit_col" ? "Debit column (money out)"
                             : "Credit column (money in)"}:{" "}
          <Text style={{ color: C.accent }}>
            {cols[k] ? colLabel(colIndex(cols[k])) : "— none —"} ▾
          </Text>
        </Text>
      ))}
      {(need.sample?.length ?? 0) > 0 && (
        <>
          <Text style={[s.mut, { marginTop: 8 }]}>
            Your first rows, read the way you have mapped them:
          </Text>
          {need.sample!.length > 4 && (
            <Text style={s.mut}>
              (first 4 of {need.sample!.length} sample rows)
            </Text>
          )}
          {need.sample!.slice(0, 4).map((row, i) => (
            <Text key={i} style={s.mut} numberOfLines={1}>
              {at(row, cols.date_col)} · {at(row, cols.name_col)} ·{" "}
              {cols.amount_col ? at(row, cols.amount_col)
                : [at(row, cols.debit_col), at(row, cols.credit_col)]
                    .filter((x) => x !== "—").join(" / ") || "—"}
            </Text>
          ))}
        </>
      )}
      <Pressable accessibilityRole="button"
                 style={[s.btn, { alignSelf: "flex-start", marginTop: 8 },
                   (saving || !ready || finish.isPending)
                     && { opacity: 0.5 }]}
                 disabled={saving || !ready || finish.isPending}
                 onPress={() => finish.mutate()}>
        <Text style={s.btnText}>
          {saving ? HISTORY_SAVING : "Import with this mapping"}</Text>
      </Pressable>
      <OptionSheet title="Which column?" open={pickFor !== null}
        options={[["", pickFor === "debit_col" || pickFor === "credit_col"
                    || pickFor === "amount_col"
                    || pickFor === "merchant_col"
                    || pickFor === "category_col"
                    ? "— none —" : "— pick —"],
          ...need.header.map((_h, i) =>
            [`#${i}`, colLabel(i)] as [string, string])]}
        onPick={(v) => pickFor
          && setCols((c) => ({ ...c, [pickFor]: v }))}
        onClose={() => setPickFor(null)} />
    </Card>
  );
}

// ---- tax & income documents ----
// The W-2 rows as corrected in the preview, checked the way the commit door
// checks them, so a misread year or box 1 is fixed before it is stored
// instead of being stored wrong: a year is a whole 1900–2100, box 1 a
// finite amount inside the money bound (blank clears it), the employer
// trimmed (blank is none). Drafts are the typed TEXT, keyed "row:field".
function settleW2Rows(rows: TaxdocRow[], drafts: Record<string, string>,
                      parse: (v: string) => number | null):
    { ok: true; rows: TaxdocRow[] } | { ok: false; error: string } {
  const out = rows.map((r) => ({ ...r, boxes: { ...(r.boxes ?? {}) } }));
  for (const [k, v] of Object.entries(drafts)) {
    const cut = k.indexOf(":");
    const r = out[Number(k.slice(0, cut))];
    const f = k.slice(cut + 1);
    const t = v.trim();
    if (!r) continue;
    if (f === "year") {
      if (!/^\d{4}$/.test(t) || Number(t) < 1900 || Number(t) > 2100)
        return { ok: false, error: `"${t}" is not a tax year (1900–2100)` };
      r.year = Number(t);
    } else if (f === "employer") {
      r.employer = t ? t.slice(0, 120) : null;
    } else if (f === "box1") {
      if (t === "") { delete r.boxes["1"]; r.box1 = null; continue; }
      const n = parse(t);
      if (n === null || Math.abs(n) > 1e12)
        return { ok: false, error: `box 1: "${t}" is not an amount` };
      r.boxes["1"] = n; r.box1 = n;
    }
  }
  return { ok: true, rows: out };
}

// The stored W-2s a refused save says each row looks like (a 409 that
// carries `matches`), or null for any other failure.
function w2LookalikesOf(e: unknown): W2Match[][] | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const b = e.body as { matches?: unknown } | undefined;
  return Array.isArray(b?.matches) ? b!.matches as W2Match[][] : null;
}

// The people a W-2 can belong to are the server's (w2_people,
// taxdocs.w2_people): the primary earner, and the spouse only in a
// household that has one — as on the web.
type W2Person = "primary" | "spouse";
type W2People = { owner: W2Person; label: string }[];
function w2PeopleOf(sent: W2People | undefined): W2People {
  return sent !== undefined ? sent
    // older-server path: stands in for `w2_people`
    : [{ owner: "primary", label: "Primary earner" },
       { owner: "spouse", label: "Spouse" }];
}
const W2_WHOSE: Record<string, string> =
  { primary: "the primary earner", spouse: "the spouse",
    unassigned: "nobody yet" };

function W2PersonPicker({ value, onPick, disabled, people }: {
  value: W2Person | "unassigned"; onPick: (p: W2Person) => void;
  disabled?: boolean; people: W2People;
}) {
  return (
    <View style={{ flexDirection: "row", gap: 6, flexWrap: "wrap" }}>
      {people.map(({ owner: v, label }) => (
        <Pressable key={v} disabled={disabled || v === value}
                   accessibilityRole="radio"
                   accessibilityState={{ selected: v === value }}
                   style={[s.btn, { paddingHorizontal: 10, paddingVertical: 5 },
                           v !== value && s.btnQuiet,
                           disabled && { opacity: 0.5 }]}
                   onPress={() => onPick(v)}>
          <Text style={[s.btnText, { fontSize: 12 },
                        v !== value && { color: C.mut }]}>{label}</Text>
        </Pressable>
      ))}
    </View>
  );
}

// Every stored tax and income document: what each is, the years it wrote,
// whose, the file and when — and the way to take one away (put back for 30
// days). The words are the server's (GET /api/import/taxdoc/stored); a
// W-2 keeps its whose-picker. Other forms feed no figure and sit
// collapsed. Hidden until there is one. Web twin: StoredDocuments in
// webapp/src/pages/Import.tsx.
function StoredDocuments({ readOnly }: { readOnly: boolean }) {
  const { client } = useSession();
  const qc = useQueryClient();
  const key = ["taxdoc-stored"];
  const list = useQuery({ queryKey: key,
    queryFn: () => client!.taxdocStored(), enabled: !!client, retry: false });
  const [open, setOpen] = useState<Record<string, boolean>>({});
  // every figure the stored income feeds is read again once one moved
  const moved = () => {
    qc.invalidateQueries({ queryKey: key });
    qc.invalidateQueries({ queryKey: ["taxdoc-w2s"] });
    qc.invalidateQueries({ queryKey: ["report", "cashflow"] });
    qc.invalidateQueries({ queryKey: ["retirement"] });
    // a confirmed W-2 counts in a business's self-employment estimate
    qc.invalidateQueries({ queryKey: ["esttax"] });
  };
  const failed = (title: string) => (e: unknown) => {
    Alert.alert(title, errText(e));
    qc.invalidateQueries({ queryKey: key });
  };
  const remove = useMutation({
    mutationFn: (d: StoredDoc) => client!.taxdocStoredDelete(d),
    onSuccess: moved, onError: failed("Not removed"),
  });
  const putBack = useMutation({
    mutationFn: (d: StoredDoc) => client!.taxdocStoredRestore(d),
    onSuccess: moved, onError: failed("Not put back"),
  });
  const assign = useMutation({
    mutationFn: (v: { w: StoredDoc["w2s"][number]; owner: W2Person }) =>
      client!.taxdocW2Owner(v.w, v.owner),
    onSuccess: moved, onError: failed("Not changed"),
  });
  // the payer's name, corrected in place: no figure reads it, so no confirm
  const [naming, setNaming] = useState<{ id: number; draft: string } | null>(null);
  const rename = useMutation({
    mutationFn: (v: { d: StoredDoc; name: string }) =>
      client!.taxdocStoredPayer(v.d, v.name),
    onSuccess: () => { setNaming(null); moved(); },
    onError: failed("Not renamed"),
  });
  // the confirm says what the removal does, in the server's words
  const askRemove = async (d: StoredDoc) => {
    try {
      const fx = await client!.taxdocStoredEffect(d);
      Alert.alert(`Remove the ${d.kind_label}?`,
        `${d.years_label}\n\n${fx.effect_line}\n\nYou can put it back for 30 days.`,
        [{ text: "Remove", style: "destructive",
           onPress: () => remove.mutate(d) },
         { text: "Cancel", style: "cancel" }]);
    } catch (e) {
      failed("Not removed")(e);
    }
  };
  const docs = list.data?.documents ?? [];
  if (list.data === undefined && list.isError)
    return (
      <Card>
        <H>Stored tax & income documents</H>
        <FailedLine q={list} what="the stored documents" />
      </Card>);
  if (!docs.length) return null;
  const busy = remove.isPending || putBack.isPending || assign.isPending
    || rename.isPending;
  return (
    <Card>
      <H>Stored tax & income documents</H>
      <Text style={[s.mut, { fontSize: 12, marginBottom: 4 }]}>
        Each year uses the newest document that gives the figure. Remove one
        and the next older document's figure takes its place, or the year
        goes blank; a person's wages go back to the sum of their W-2s.
      </Text>
      {(list.data?.groups ?? []).map((g) => {
        const rows = docs.filter((d) => d.group === g.key);
        const shown = !g.collapsed || open[g.key];
        return (
          <View key={g.key} style={{ marginTop: 6 }}>
            {g.collapsed ? (
              <Text style={{ color: C.accent, fontSize: 13 }}
                    accessibilityRole="button"
                    accessibilityState={{ expanded: !!shown }}
                    onPress={() => setOpen({ ...open, [g.key]: !shown })}>
                {shown ? "▾" : "▸"} {g.label}</Text>
            ) : (
              <Text style={{ color: C.text, fontSize: 13, fontWeight: "600" }}>
                {g.label}</Text>
            )}
            {shown && rows.map((d) => (
              <View key={d.id} style={[s.planRow, d.removed && { opacity: 0.6 }]}>
                <Text style={{ color: C.text, fontSize: 14 }}>
                  {d.kind_label} · {d.years_label}
                  {d.employer_shown ? ` · ${d.employer_shown}` : ""}
                  {d.abbreviated ? " (as the IRS abbreviates it)" : ""}
                </Text>
                {naming?.id === d.id ? (
                  <View style={{ flexDirection: "row", alignItems: "center",
                                 gap: 8 }}>
                    <TextInput {...fieldA11y("Payer's name")}
                               style={[s.input, { flex: 1 }]} maxLength={120}
                               value={naming.draft} autoFocus
                               onChangeText={(t) => setNaming({ id: d.id, draft: t })} />
                    <Text style={[{ color: C.accent, fontSize: 12, padding: 4 },
                                  (busy || !naming.draft.trim()) && { opacity: 0.4 }]}
                          accessibilityRole="button"
                          onPress={() => !busy && naming.draft.trim()
                            && rename.mutate({ d, name: naming.draft.trim() })}>
                      save</Text>
                    <Text style={{ color: C.mut, fontSize: 12, padding: 4 }}
                          accessibilityRole="button"
                          onPress={() => setNaming(null)}>cancel</Text>
                  </View>
                ) : !readOnly && d.payer && d.removable ? (
                  <Text style={[{ color: C.accent, fontSize: 12, padding: 4,
                                  alignSelf: "flex-start" },
                                busy && { opacity: 0.4 }]}
                        accessibilityRole="button"
                        accessibilityLabel={`Rename the payer ${d.employer_shown ?? ""}`}
                        onPress={() => !busy && setNaming(
                          { id: d.id, draft: d.employer_shown ?? "" })}>
                    rename payer</Text>
                ) : null}
                <Text style={{ color: C.mut, fontSize: 11 }}>
                  {d.removed_label ?? d.stored_label}
                  {/* each W-2's picker names its owner on a server that
                      sends owner_note; older-server path: stands in for
                      `owner_note` — the title says whose */}
                  {d.whose_label && !d.w2s.some((w) => w.owner_note !== undefined)
                    ? ` · ${d.whose_label}` : ""}
                  {d.filename ? ` · ${d.filename}` : ""}
                </Text>
                {d.w2s.map((w) => (
                  <View key={w.id} style={{ flexDirection: "row",
                                            alignItems: "center", gap: 8,
                                            flexWrap: "wrap" }}>
                    <Text style={{ color: C.mut, fontSize: 12 }}>
                      {w.year} W-2 · box 1{" "}
                      {w.box1 == null ? "unread" : money(w.box1, false)}
                      {w.ein ? ` · EIN ${w.ein}` : ""}
                    </Text>
                    <W2PersonPicker value={w.owner} disabled={readOnly || busy}
                      people={w2PeopleOf(list.data?.w2_people)}
                      onPick={(owner) => assign.mutate({ w, owner })} />
                    {/* an owner that is not settled, in the server's
                        words: a guess nobody confirmed (left out of the
                        business tax estimate until then) or nobody named */}
                    {w.owner_note ? (
                      <Text style={{ color: C.warn, fontSize: 12 }}>
                        {w.owner_note}</Text>
                    ) : null}
                    {/* nobody has said this W-2 is this person's: its
                        wages count in no business's tax estimate until
                        confirmed. An older server sends no owner_chosen */}
                    {!readOnly && w.owner_chosen === false
                      && w.owner !== "unassigned" ? (
                      <Text style={[{ color: C.accent, fontSize: 12, padding: 4 },
                                    busy && { opacity: 0.4 }]}
                            accessibilityRole="button"
                            accessibilityLabel={`Confirm this W-2 is ${
                              w.owner === "spouse" ? "the spouse" : "the primary earner"}'s`}
                            onPress={() => !busy && assign.mutate(
                              { w, owner: w.owner as W2Person })}>
                        Confirm whose</Text>
                    ) : null}
                  </View>
                ))}
                {!readOnly && (d.removable || d.restorable) && (
                  <Text style={[{ color: C.accent, fontSize: 12, padding: 4,
                                  alignSelf: "flex-end" },
                                busy && { opacity: 0.4 }]}
                        accessibilityRole="button"
                        onPress={() => !busy && (d.removable
                          ? askRemove(d) : putBack.mutate(d))}>
                    {d.removable ? "remove" : "put back"}
                  </Text>
                )}
              </View>
            ))}
          </View>
        );
      })}
    </Card>
  );
}

function TaxDocsCard({ file }: { file: PickedFile | null }) {
  const { client } = useSession();
  const qc = useQueryClient();
  // where a document goes is the server's answer for the vision task —
  // the reader of every tax document — never assumed while it loads, and
  // asked afresh on every visit: a cached "stays here" from before a
  // Settings → Advanced → AI change is exactly the claim this line must not make
  const status = useQuery({ queryKey: ["assistant-status"],
    queryFn: () => client!.assistantStatus(), enabled: !!client,
    staleTime: 0 });
  const vision = status.isFetchedAfterMount ? status.data?.roles?.vision : undefined;
  const whereLine = !status.isFetchedAfterMount ? " Checking where documents are read…"
    : !vision ? ""
    : vision.where === "remote"
      ? ` Reading a W-2 or 1040 sends the whole document — Social Security numbers included — to ${
          vision.host || "the remote AI service this instance is configured with"}.`
      : " Everything stays on this instance.";
  const [plan, setPlan] = useState<TaxdocPlan | null>(null);
  const [rows, setRows] = useState<TaxdocRow[]>([]);
  // the TEXT of each edited cell ("row:field"), parsed only at save — a
  // per-keystroke parse erased a trailing "." and turned a leading "-"
  // (a loss year's AGI) into a stuck "NaN"
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  // A server older than the question has no stored-W-2 door: it stores
  // every W-2 as the primary earner's whatever is picked here, so the
  // choice is not offered against it
  const w2door = useQuery({ queryKey: ["taxdoc-w2s"],
    queryFn: () => client!.taxdocW2s(), enabled: !!client && !!plan,
    retry: false });
  const w2Owners = !(w2door.error instanceof ApiError
                     && w2door.error.status === 404);
  const analyze = useMutation({
    mutationFn: (f: PickedFile) => client!.taxdocAnalyze(f),
    onSuccess: (p) => {
      setMsg(null); setPlan(p); setRows(p.rows); setDrafts({});
      setPicked(new Set(p.rows.map((_, i) => i)));
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const analyzeRef = useRef(analyze.mutate);
  analyzeRef.current = analyze.mutate;
  useEffect(() => { if (file) analyzeRef.current(file); }, [file]);
  const commit = useMutation({
    mutationFn: (settled: TaxdocRow[]) => client!.taxdocCommit(plan!.token,
      settled.filter((_, i) => picked.has(i))),
    onSuccess: (r) => {
      setPlan(null); setRows([]);
      // the income spine feeds the cash-flow report and the retirement
      // projection; neither would notice for a minute otherwise
      qc.invalidateQueries({ queryKey: ["report", "cashflow"] });
      qc.invalidateQueries({ queryKey: ["retirement"] });
      if (r.kind === "w2") qc.invalidateQueries({ queryKey: ["taxdoc-w2s"] });
      // the list of stored documents on this screen, and the business tax
      // estimate a W-2's wages count in
      qc.invalidateQueries({ queryKey: ["taxdoc-stored"] });
      qc.invalidateQueries({ queryKey: ["esttax"] });
      setMsg({ bad: false,
        text: r.kind === "w2"
          ? (r.documents === 1 && r.replaced === 1
              ? "The stored W-2 was updated."
              : `Stored ${r.documents} W-2 document${
                  r.documents === 1 ? "" : "s"}.`)
          : `Income history: ${r.created} year${
              r.created === 1 ? "" : "s"} added, ${r.updated} updated.` });
    },
    onError: (e) => {
      // a lookalike the server found at the save (the person's own edit
      // made the W-2 look like a stored one, or another device stored it
      // meanwhile): its rows carry the stored W-2s back, so ask here
      const lk = w2LookalikesOf(e);
      if (lk && plan?.kind === "w2") {
        const sent = rows.map((_, i) => i).filter((i) => picked.has(i));
        setRows(rows.map((r, i) => {
          const k = sent.indexOf(i);
          return k >= 0 && lk[k]?.length
            ? { ...r, matches: lk[k], replaces: undefined } : r;
        }));
      }
      setMsg({ text: errText(e), bad: true });
    },
  });
  if (!file && !plan && !msg) return null;
  const fields: [keyof TaxdocRow, string][] = plan?.kind === "ssa"
    ? [["ss_earnings", "SS-taxed"], ["medicare_earnings", "Medicare-taxed"]]
    : [["wages", "Wages"], ["total_income", "Total income"],
       ["agi", "AGI"], ["taxable_income", "Taxable"],
       ["tax_paid", "Total tax"]];
  const setField = (i: number, f: keyof TaxdocRow, v: string) =>
    setDrafts((d) => ({ ...d, [`${i}:${String(f)}`]: v }));
  const setDraft = (i: number, f: string, v: string) =>
    setDrafts((d) => ({ ...d, [`${i}:${f}`]: v }));
  // settle the typed cells; one that is not a number stops the save and
  // names the year, instead of going out as NaN (sent as null → dropped)
  const save = () => {
    const out = rows.map((r) => ({ ...r }));
    for (const [k, v] of Object.entries(drafts)) {
      const [i, f] = [Number(k.slice(0, k.indexOf(":"))),
                      k.slice(k.indexOf(":") + 1)];
      const n = v.trim() === "" ? null : parseMoneyDraft(v);
      if (n === null && v.trim() !== "") {
        if (picked.has(i)) {
          setMsg({ text: `${out[i].year}: that amount is not a number`,
                   bad: true });
          return;
        }
        continue;
      }
      (out[i] as Record<string, unknown>)[f] = n;
    }
    commit.mutate(out);
  };
  return (
    <Card>
      <H>Tax &amp; income document</H>
      <Text style={s.mut}>
        This builds your lifetime income history — it powers the Cash
        Flow report&apos;s early years and retirement analysis, not the
        ledger. Where to get each document:{" "}
        <Text style={{ color: C.accent }}
              onPress={() => Linking.openURL(
                "https://github.com/oikonome/oikonome/blob/main/docs/"
                + "tax-documents.md")}>
          docs/tax-documents.md
        </Text>
        .
        <Text style={vision?.where === "remote"
          ? { color: C.bad, fontWeight: "600" } : undefined}>{whereLine}</Text>
      </Text>
      {msg && (
        <Note bad={msg.bad} style={{ color: msg.bad ? C.bad : C.good, fontSize: 13 }}
              onPress={() => setMsg(null)}>
          {msg.text}
        </Note>
      )}
      {analyze.isPending && file && (
        <Text style={s.mut}>reading {file.name}…</Text>
      )}
      {plan && plan.kind !== "w2" && (
        <>
          {rows.map((r, i) => (
            <View key={r.year} style={s.planRow}>
              <View style={{ flexDirection: "row", alignItems: "center",
                             gap: 8 }}>
                <Text style={{ color: picked.has(i) ? C.accent : C.mut,
                               fontSize: 18 }}
                      accessibilityRole="checkbox" accessibilityLabel={`Import ${r.year}`}
                      accessibilityState={{ checked: picked.has(i) }}
                      onPress={() => setPicked((p) => {
                        const n = new Set(p);
                        if (n.has(i)) n.delete(i); else n.add(i);
                        return n;
                      })}>
                  {picked.has(i) ? "☑" : "☐"}
                </Text>
                <Text style={{ color: C.text, fontWeight: "700",
                               fontSize: 14 }}>{r.year}</Text>
                <Pill text={r.exists ? "update" : "new"}
                      tone={r.exists ? "warn" : "good"} />
              </View>
              <View style={{ flexDirection: "row", flexWrap: "wrap",
                             gap: 6 }}>
                {fields.map(([f, label]) => (
                  <View key={String(f)} style={{ width: "47%" }}>
                    <Text style={{ color: C.mut, fontSize: 10 }}>
                      {label}
                    </Text>
                    <TextInput {...fieldA11y(String(label))}
                               style={[s.input, { paddingVertical: 4 }]}
                               keyboardType="numbers-and-punctuation"
                               value={drafts[`${i}:${String(f)}`]
                                 ?? (r[f] == null ? "" : String(r[f]))}
                               onChangeText={(v) => setField(i, f, v)} />
                  </View>
                ))}
              </View>
            </View>
          ))}
          <View style={{ flexDirection: "row", gap: 8, marginTop: 8 }}>
            <Pressable accessibilityRole="button" style={[s.btn,
                         (commit.isPending || !picked.size)
                           && { opacity: 0.5 }]}
                       disabled={commit.isPending || !picked.size}
                       onPress={save}>
              <Text style={s.btnText}>
                {commit.isPending ? "saving…"
                  : `Save ${picked.size} year${
                      picked.size === 1 ? "" : "s"}`}
              </Text>
            </Pressable>
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                       onPress={() => { setPlan(null); setRows([]); }}>
              <Text style={[s.btnText, { color: C.mut }]}>cancel</Text>
            </Pressable>
          </View>
          <Text style={s.mut}>
            only checked rows are written; existing years merge (this
            document&apos;s columns only)
          </Text>
        </>
      )}
      {plan && plan.kind === "w2" && (
        <>
          {/* what the reader saw, correctable before it is stored: a
              misread year or box 1 is otherwise stored wrong or discarded */}
          {rows.map((r, i) => {
            const cell = (f: string, shown: unknown) =>
              drafts[`${i}:${f}`] ?? (shown == null ? "" : String(shown));
            return (
              <View key={i} style={s.planRow}>
                <Text style={[s.mut, { fontSize: 13 }]}>
                  W-2{r.ein ? ` · EIN ${r.ein}` : ""}
                </Text>
                <Text style={{ color: C.mut, fontSize: 10 }}>Employer</Text>
                <TextInput {...fieldA11y("Employer")} style={[s.input, { paddingVertical: 4 }]}
                           placeholder="unknown employer"
                           placeholderTextColor={C.mut}
                           value={cell("employer", r.employer)}
                           onChangeText={(v) => setDraft(i, "employer", v)} />
                <View style={{ flexDirection: "row", gap: 6 }}>
                  <View style={{ width: "40%" }}>
                    <Text style={{ color: C.mut, fontSize: 10 }}>Year</Text>
                    <TextInput {...fieldA11y("Year")} style={[s.input, { paddingVertical: 4 }]}
                               keyboardType="number-pad"
                               value={cell("year", r.year)}
                               onChangeText={(v) => setDraft(i, "year", v)} />
                  </View>
                  <View style={{ flex: 1 }}>
                    <Text style={{ color: C.mut, fontSize: 10 }}>
                      Box 1 wages
                    </Text>
                    <TextInput {...fieldA11y("Box 1 wages")}
                               style={[s.input, { paddingVertical: 4 }]}
                               keyboardType="numbers-and-punctuation"
                               placeholder="unread"
                               placeholderTextColor={C.mut}
                               value={cell("box1", r.boxes?.["1"] ?? r.box1)}
                               onChangeText={(v) => setDraft(i, "box1", v)} />
                  </View>
                </View>
                {/* the form does not print which of the household it
                    belongs to, and each person's wages are summed apart */}
                {w2Owners ? (
                  <>
                    <Text style={{ color: C.mut, fontSize: 10 }}>Whose</Text>
                    <W2PersonPicker value={r.owner ?? "unassigned"}
                      people={w2PeopleOf(plan?.w2_people)}
                      onPick={(owner) => setRows((all) => all.map((x, j) =>
                        j === i ? { ...x, owner } : x))} />
                  </>
                ) : (
                  <Text style={{ color: C.mut, fontSize: 11 }}>
                    This server stores every W-2 as the primary earner's;
                    update it to say whose each one is.
                  </Text>
                )}
                {/* two people at one employer can earn the same box 1, so
                    a lookalike is asked about, never merged */}
                {r.matches?.length ? (
                  <View style={{ gap: 4, marginTop: 4 }}>
                    <Text style={{ color: C.text, fontSize: 12 }}>
                      This looks like a W-2 already stored. Is it…
                    </Text>
                    {[...r.matches.map((m) => ({ id: m.id as number | null,
                        label: `The same form as the one for ${
                          W2_WHOSE[m.owner] ?? "nobody yet"} (${
                          m.box1 == null ? "unread" : money(m.box1, false)
                        }) — replace it` })),
                      { id: null, label: "A second W-2 — keep both" },
                    ].map((o) => {
                      const on = r.replaces === o.id;
                      return (
                        <Pressable key={String(o.id)}
                                   accessibilityRole="radio"
                                   accessibilityState={{ selected: on }}
                                   style={[s.btn, { paddingVertical: 5 },
                                           !on && s.btnQuiet]}
                                   onPress={() => setRows((all) => all.map(
                                     (x, j) => j === i
                                       ? { ...x, replaces: o.id } : x))}>
                          <Text style={[s.btnText, { fontSize: 12 },
                                        !on && { color: C.mut }]}>
                            {o.label}
                          </Text>
                        </Pressable>
                      );
                    })}
                  </View>
                ) : null}
              </View>
            );
          })}
          <View style={{ flexDirection: "row", gap: 8, marginTop: 8 }}>
            <Pressable accessibilityRole="button"
                       style={[s.btn, commit.isPending && { opacity: 0.5 }]}
                       disabled={commit.isPending}
                       onPress={() => {
                         const v = settleW2Rows(rows, drafts, parseMoneyDraft);
                         if (!v.ok) { setMsg({ text: v.error, bad: true }); return; }
                         // whose it is decides whose wages it adds to, and
                         // a lookalike is the same form or a second one:
                         // both are asked, never assumed
                         if (w2Owners && v.rows.some((r) => !r.owner)) {
                           setMsg({ text: "Say whose each W-2 is first.",
                                    bad: true });
                           return;
                         }
                         if (v.rows.some((r) => r.matches?.length
                                          && r.replaces === undefined)) {
                           setMsg({ text: "Say whether this is the W-2 "
                                    + "already stored or a second one.",
                                    bad: true });
                           return;
                         }
                         commit.mutate(v.rows.map(
                           ({ matches: _m, ...r }) => r));
                       }}>
              <Text style={s.btnText}>
                {commit.isPending ? "saving…" : "Store W-2"}
              </Text>
            </Pressable>
            <Pressable accessibilityRole="button" style={[s.btn, s.btnQuiet]}
                       onPress={() => { setPlan(null); setRows([]); }}>
              <Text style={[s.btnText, { color: C.mut }]}>cancel</Text>
            </Pressable>
          </View>
        </>
      )}
    </Card>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  mut: { color: C.mut, fontSize: 12, lineHeight: 17 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 16, paddingVertical: 8 },
  btnQuiet: { backgroundColor: C.hover },
  btnText: { color: C.text, fontSize: 14, fontWeight: "600" },
  planRow: { borderTopColor: C.border,
             borderTopWidth: StyleSheet.hairlineWidth,
             paddingVertical: 8, gap: 4 },
  input: { backgroundColor: C.bg, borderColor: C.field, borderWidth: 1,
           borderRadius: 8, color: C.text, fontSize: 14,
           paddingHorizontal: 10, paddingVertical: 7 },
  sheetWrap: { flex: 1, justifyContent: "flex-end",
               backgroundColor: "rgba(0,0,0,0.55)" },
  sheet: { backgroundColor: C.card, borderTopLeftRadius: 16,
           borderTopRightRadius: 16, padding: 16, gap: 10 },
  sheetTitle: { color: C.text, fontSize: 16, fontWeight: "700" },
  optRow: { paddingVertical: 10, borderTopColor: C.border,
            borderTopWidth: StyleSheet.hairlineWidth },
});
