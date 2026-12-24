import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { api, assistant as assistantApi, errText, type Batch, type TaxdocPlan, type TaxdocRow, type StoredDoc, type W2Match, mmdd, type ImportOutcome, type AccountChoice, money, bulkJobLive, type BulkJob, type BulkJobStatus, type ColumnMappingNeeded, type MappingNeeded, type YnabAccountsNeeded, type YnabDestination } from "../api/client";
import { EMPTY_LINES, importCountText, parseMoneyDraft }
  from "../moneymath";
import { invalidateAfterRestore, removeFromList } from "../api/cache";
import DemoLock from "../components/DemoLock";
import { FailedLine, StaleLine } from "../components/Loaded";
import { keptRowsNote, keptRowsQuestion } from "../components/RemoveAccountPanel";
import { sharedLock } from "../sharedlogin";
import { isOwner, isViewer } from "../role";
import { useElevate } from "../elevation";
import { useLocation } from "react-router";
import HistoryChoice, { HISTORY_CHOICES, HISTORY_SAVING, useHistorySaving }
  from "../components/HistoryChoice";
import Note from "../components/Note";
import { analyzeFailed, analyzeSucceeded, handOffs, nextId, patchRow,
         photoRows, planKey, pressRead, readable, restoreAlone, routeDrop,
         runCapture, runFailed, runSettled, runStarted, startDrop, PHOTO_NAME_RE, type Drop,
         type Planned, type RunCapture } from "../lib/importDrop";
import { fieldProps } from "../components/Field";

// Rows older than the household's history window never reach the ledger,
// so an import that dropped some says how many and where the window is
// widened — otherwise a short count reads as a misread file.
// The window is the owner's to change (the server refuses anyone else),
// so a member or viewer is pointed at the owner, as the phone does.
function OlderRowsNote({ n }: { n?: number }) {
  const s = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const owner = isOwner(me);
  if (!n || n <= 0) return null;
  const win = HISTORY_CHOICES.find(([v]) =>
    v === (s.data?.history_months ?? null))?.[1];
  return (
    <div style={{ marginTop: ".3rem" }}>
      {n} older row{n === 1 ? "" : "s"} left out
      {win ? ` — the history window is ${win}` : ""}; {owner
        ? "widen it on the Accounts page or in the wizard"
        : "the household owner can widen it"} to bring{" "}
      {n === 1 ? "it" : "them"} in.
    </div>
  );
}

// What an undo says beyond "done": the overlap warning, and the rows it
// kept because the bank feed relies on them. A server that folds the
// kept-rows note into the warning is not repeated.
const undoNote = (r: { warning: string | null; note?: string | null }) => {
  const parts = r.warning ? [r.warning] : [];
  if (r.note && !(r.warning ?? "").includes(r.note)) parts.push(r.note);
  return parts.length ? parts.join(" ") : null;
};

const SIGNS: [string, string][] = [
  ["bank", "bank CSV (negative = money out — most banks)"],
  ["plaid", "CSV positive = money out"],
  ["statement", "bank / checking statement (PDF)"],
  ["card", "credit-card statement (PDF — payments are credits)"],
  ["investment", "investment / brokerage statement (PDF or activity CSV)"],
];

// A person holding a file does not know which upload door it belongs to;
// the app does. Intake is the one drop zone below; the plan review is
// purely the review of what was found, before anything is committed.
// A whole-ledger restore runs as a background job (a large archive can
// take minutes to merge, longer than a reverse proxy in front of an
// instance will hold a response open). This watches it to the
// end, so the page says where the restore is instead of looking hung — and
// so a slow restore is never mistaken for a failed one and uploaded twice.
// The restore this tab last refreshed after, by its start time: the server
// keeps reporting a finished job, and coming back to this page must not
// throw the cache away again for the same one.
let refreshedRestore: string | null = null;

function RestoreProgressCard({ onDone }: { onDone: () => void }) {
  const q = useQuery({
    queryKey: ["restore-progress"],
    queryFn: api.restoreProgress,
    refetchInterval: (query) =>
      query.state.data && query.state.data.state !== "running" ? false : 1500,
  });
  const st = q.data;
  // once per settled job, so a second restore in one visit refreshes too.
  // An older server sends no start time; then once per visit, as before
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
    return <Note tone="bad">
      {st.progress.error ?? "the restore failed"}</Note>;
  if (st.state === "done") {
    const r = st.progress.result;
    // rows the restore could not read are said apart from the result and
    // above it, and a restore that left some out does not read as plainly
    // good; an older server sends no `skipped`
    const skipped = r?.skipped ?? [];
    const said = new Set(skipped.map((k) => k.sentence));
    const warnings = (r?.warnings ?? []).filter((w) => !said.has(w));
    return <>
      {skipped.length > 0 && (
        <Note tone="warn">
          <b>Some rows could not be read and were left out</b>
          <ul style={{ margin: ".4rem 0 0 1.2rem" }}>
            {skipped.map((k) => <li key={k.table}>{k.sentence}</li>)}
          </ul>
        </Note>
      )}
      <Note tone={skipped.length > 0 ? "info" : "good"}>
        {r?.source && <b>{r.source} — </b>}
        Restored <b>{r?.imported ?? 0}</b> transactions.
        {warnings.length > 0 && (
          <ul style={{ margin: ".4rem 0 0 1.2rem" }}>
            {warnings.map((w, i) => <li key={i}>{w}</li>)}
          </ul>
        )}
      </Note>
    </>;
  }
  const p = st.progress ?? {};
  return (
    <div className="note">
      Restoring your export — this can take a few minutes for a large
      archive, and it keeps going even if you leave this page.
      {p.table && <div className="mut" style={{ marginTop: ".3rem" }}>
        {p.table.replace(/\.csv$/, "")}
        {p.rows ? ` · ${p.rows.toLocaleString()} rows` : ""}
        {p.tables_done ? ` · ${p.tables_done} tables done` : ""}
      </div>}
    </div>
  );
}

// A folder import runs as a background job on the server: the submit
// answers at once and this card follows the job file by file until it
// settles. Mounted unconditionally, like the restore card: the job
// outlives the page, and a reload or a second tab picks it up again from
// /jobs/current.
const STOPPED_WHY: Record<string, string> = {
  signed_out: "whoever started it was signed out",
  role_changed: "whoever started it may no longer import",
  household_deleted: "this household is being deleted",
  locked_out: "this account is locked right now",
  read_only: "this account is read-only right now",
  second_factor: "the account needs a second factor first",
  unchecked: "the account's standing could not be checked",
  expired: "it waited too long for the server",
};

function BulkJobCard({ onSettled }: { onSettled: (j: BulkJob) => void }) {
  const qc = useQueryClient();
  // jobs this page watched while they ran: only their settling refreshes
  // the ledger and hands a stuck CSV to the mapping step — an outcome
  // read back on a later visit has nothing left to hand over
  const watched = useRef(new Set<string>());
  const q = useQuery<BulkJobStatus>({
    queryKey: ["bulk-import-job"],
    queryFn: api.bulkJobCurrent,
    refetchInterval: (query) => bulkJobLive(query.state.data) ? 2000 : false,
  });
  const cancel = useMutation({
    mutationFn: (id: string) => api.bulkCancel(id),
    onSuccess: (j) => qc.setQueryData(["bulk-import-job"], j),
  });
  const job = q.data && q.data.state !== "idle" ? q.data as BulkJob : null;
  useEffect(() => {
    if (!job) return;
    if (bulkJobLive(job)) { watched.current.add(job.job_id); return; }
    if (watched.current.delete(job.job_id)) onSettled(job);
  }, [job, onSettled]);
  if (!job) return null;
  const live = bulkJobLive(job);
  const ok = job.files.filter((f) => f.ok).length;
  const shown = job.files.filter((f) => f.state !== "pending");
  const plural = (n: number) => `${n} file${n === 1 ? "" : "s"}`;
  const headline = live
    ? `Importing — ${job.done} of ${plural(job.total)} done`
    : job.state === "cancelled"
      ? `Cancelled — ${ok} of ${plural(job.total)} imported.`
      : job.state === "stopped"
        ? `Stopped — ${STOPPED_WHY[job.stop_reason ?? ""]
            ?? "the import could not go on"}. ${ok} of `
          + `${plural(job.total)} imported; drop the rest again.`
        : job.state === "error"
          ? `The import stopped unexpectedly — ${ok} of `
            + `${plural(job.total)} imported; drop the rest again.`
          : `${ok}/${job.total} imported.`;
  return (
    <div className="card">
      <b>{headline}</b>
      {live && <div className="mut" style={{ marginTop: ".3rem" }}>
        {job.waiting ? "Waiting for the server to pick it up… "
                     : ""}It keeps going even if you leave this page.</div>}
      {shown.length > 0 && (
        <ul style={{ margin: ".4rem 0 0", paddingLeft: "1.2rem" }}>
          {shown.map((f) => (
            <li key={f.index}
                style={f.ok || f.state === "running"
                  ? undefined : { color: "var(--red)" }}>
              {f.name}: {f.state === "running" ? "importing…"
                : f.ok ? (f.restore_started ? "restoring…"
                          : importCountText(f, "file")
                            + (f.corrected
                              ? ` · corrected ${f.corrected} an earlier `
                                + "import read differently (sign or year)"
                              : ""))
                  : f.error}
              {f.ok && <OlderRowsNote n={f.skipped_older} />}
              {f.ok && (f.warnings ?? []).length > 0 && (
                <ul style={{ margin: ".2rem 0 0", paddingLeft: "1.2rem" }}>
                  {f.warnings!.map((w, i) => <li key={i}>{w}</li>)}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
      {live && (
        <button style={{ marginTop: ".6rem" }}
          disabled={cancel.isPending || job.state === "cancelling"}
          onClick={() => cancel.mutate(job.job_id)}>
          {job.state === "cancelling" ? "stopping after this file…"
            : "Cancel the rest"}</button>
      )}
      {cancel.isError && <p style={{ color: "var(--red)" }}>
        {errText(cancel.error)}</p>}
      {!live && <p className="mut">Wrong file? Every import is a batch —
        undo it under Recent imports below.</p>}
    </div>
  );
}

// An export ZIP the analyze step could not read in full (the server then
// names the restore door on its row) still restores — on its own.
const isRestoreRow = (f: { kind: string; oversized?: boolean;
                           restore_door?: string }) =>
  f.kind === "Oikonome export ZIP" && (!!f.oversized || !!f.restore_door);

type BulkPlan = Awaited<ReturnType<typeof api.bulkAnalyze>>;
type BulkPlanFile = BulkPlan["files"][number];

// One line under each account a refusal asks the person to choose: what
// tells two cards sharing their last four apart when their names read the
// same — the mobile screen's choiceDetail.
const choiceDetail = (c: AccountChoice) =>
  [`${c.rows} row${c.rows === 1 ? "" : "s"}`,
   c.first_date ? `${mmdd(c.first_date)}–${mmdd(c.last_date)}` : "",
   c.balance_cents === null ? ""
     : `balance ${money(c.balance_cents / 100, true)}`]
    .filter(Boolean).join(" · ");

// The destination picker's [id, label] options for a row the server
// offered `choices` on: "name …mask — " and the line that tells two cards
// sharing their last four apart (an <option> holds no second line), plus
// the id only when even that reads the same — the mobile screen's
// describedChoiceOptions.
function planChoiceOptions(choices: AccountChoice[]): [string, string][] {
  const label = (c: AccountChoice) =>
    `${c.name}${c.mask ? ` …${c.mask}` : ""} — ${choiceDetail(c)}`;
  const seen = new Map<string, number>();
  for (const c of choices) seen.set(label(c), (seen.get(label(c)) ?? 0) + 1);
  return choices.map((c) => [c.id, (seen.get(label(c)) ?? 0) > 1
    ? `${label(c)} (${c.id})` : label(c)]);
}

function AccountChoices({ choices, busy, onPick }: {
  choices: AccountChoice[]; busy?: boolean; onPick: (id: string) => void;
}) {
  return (
    <div style={{ marginTop: ".4rem" }}>
      {choices.map((c) => (
        <div key={c.id} style={{ marginTop: ".3rem" }}>
          <button disabled={busy} onClick={() => onPick(c.id)}>
            {c.name}{c.mask ? ` …${c.mask}` : ""}</button>
          <div className="mut">{choiceDetail(c)}</div>
        </div>
      ))}
    </div>
  );
}

function PlanReview({ drop, onSubmitted, onTaxDocs, onRestore }: {
  // the latest drop: its plan rows index into drop.uploaded, its photo
  // rows into drop.photos (lib/importDrop)
  drop: Drop<File> | null;
  // the plan as it was submitted, with the job the server made of it and
  // the files its rows index into
  onSubmitted: (job: BulkJob, decided: BulkPlanFile[], files: File[]) => void;
  // a row pressed "Read as tax document" goes to the tax card; an archive
  // the server says belongs on the restore door goes there
  onTaxDocs: (fs: File[]) => void;
  onRestore?: (f: File) => void;
}) {
  const qc = useQueryClient();
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  // Every answer and press below acts only for the drop it was made for,
  // and only while that drop is the latest (specs/tax-documents.md).
  const latest = useRef(0);
  latest.current = drop?.id ?? 0;
  const [planned, setPlannedState] = useState<Planned<BulkPlan> | null>(null);
  // presses read the state as it is now, not as the last render saw it,
  // so a double press is one read
  const plannedRef = useRef(planned);
  const setPlanned = (p: Planned<BulkPlan> | null) => {
    plannedRef.current = p; setPlannedState(p);
  };
  const [err, setErr] = useState<{ dropId: number; text: string } | null>(null);
  const readAsTax = (rowDropId: number, key: string) => {
    const r = pressRead(plannedRef.current, latest.current, rowDropId,
                        drop, key);
    if (!r.file) return;
    setPlanned(r.planned);
    onTaxDocs([r.file]);
  };
  // an import leaves out rows older than the STORED history window, read
  // when it runs — a history choice still saving waits for its write
  const saving = useHistorySaving();

  const analyze = useMutation({
    mutationFn: (d: Drop<File>) => api.bulkAnalyze(d.uploaded),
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
      if ((e as { restoreDoor?: string }).restoreDoor && d.uploaded.length === 1
          && !d.photos.length && onRestore) {
        setPlanned(null); onRestore(d.uploaded[0]); return;
      }
      setErr({ dropId: d.id, text: errText(e) });
    },
  });
  const run = useMutation({
    mutationFn: (c: RunCapture<File, BulkPlan>) => api.bulkRun(c.token, c.files),
    onSuccess: (job, c) => {
      // the files import in the background from here: the job card takes
      // over, and the plan's decisions go with it for the mapping step
      qc.setQueryData(["bulk-import-job"], job);
      onSubmitted(job, c.files, c.uploaded);
      setPlanned(runSettled(plannedRef.current, c));
    },
    onError: (e, c) => {
      setPlanned(runFailed(plannedRef.current, c));
      if (c.dropId === latest.current) setErr({ dropId: c.dropId, text: errText(e) });
    },
  });
  // a new drop starts with its own rows; only its non-photo files go to
  // the plan door, and nothing goes when it holds none
  useEffect(() => {
    setErr(null);
    const s = startDrop<File, BulkPlan>(drop);
    setPlanned(s.planned);
    if (s.analyze && drop) analyze.mutate(drop);
    // analyze is a stable mutation object; drop identity IS the trigger
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drop]);
  const view = planned && drop && planned.dropId === drop.id ? planned : null;
  const plan = view?.plan ?? null;
  const viewId = view?.dropId ?? 0;
  const photos = view ? photoRows(drop) : [];
  const shownErr = err && err.dropId === drop?.id ? err.text : null;
  const reading = analyze.isPending && analyze.variables?.id === drop?.id;
  const patch = (i: number, p: Partial<BulkPlanFile>) =>
    setPlanned(patchRow(plannedRef.current, viewId, i, p));

  const importable = plan?.files.filter((f) => f.action === "import") ?? [];
  // a row naming no account (one the server could not place, offered as
  // a choice) waits for a pick: the server refuses the plan without one
  const unplaced = importable.some((f) => f.kind !== "Oikonome export ZIP"
    && !f.account_id && !(f.new_account_name ?? "").trim());
  // once submitted, the job card shows the outcome; this one has only an
  // analyze in flight, a plan to review, or an error to say
  if (!view && !reading && !shownErr) return null;
  // the button, or where the file went: one press is one read
  const readCell = (key: string) => view!.read.has(key)
    ? "Opened under Tax & income document below."
    : <button type="button" onClick={() => readAsTax(viewId, key)}>
        Read as tax document</button>;
  return (
    <div className="card">
      {reading && <p className="mut" style={{ margin: 0 }}>
        reading {drop!.uploaded.length} file{drop!.uploaded.length === 1 ? "" : "s"}…</p>}
      {view && <>
        <h2 style={{ marginTop: 0 }}>What we found</h2>
        <p className="sub">Nothing is imported until you press the button —
          change any destination or convention first.</p>
      </>}
      {shownErr && <p style={{ color: "var(--red)" }}>{shownErr}</p>}
      {view && (
        <>
          <div style={{ overflowX: "auto", marginTop: ".8rem" }}>
            <table style={{ fontSize: 13 }}>
              {/* The amount convention is auto-detected; this column is where you
                  correct it when it looks backwards. */}
              <thead><tr><th><span className="sr-only">Select</span></th><th>File</th><th>Type</th>
                <th>Into</th><th>If amounts look backwards</th>
                <th>Note</th></tr></thead>
              <tbody>
                {(plan?.files ?? []).map((f) => (
                  <tr key={f.index} style={f.action === "skip"
                      ? { opacity: .45 } : undefined}>
                    <td><input aria-label={`Import ${f.name}`} type="checkbox"
                      checked={f.action === "import"}
                      /* can't import an unsupported or oversized
                         (empty-staged) file — keep the box disabled */
                      disabled={f.kind === "unsupported" || f.oversized
                                || f.kind === "photo"
                                || view.read.has(planKey(f.index))}
                      onChange={(e) => patch(f.index,
                        { action: e.target.checked ? "import" : "skip" })} /></td>
                    <td style={{ maxWidth: "16rem", overflow: "hidden",
                                 textOverflow: "ellipsis",
                                 whiteSpace: "nowrap" }}
                        title={f.name}>{f.name}</td>
                    <td>{f.kind}</td>
                    <td>
                      {f.kind === "Oikonome export ZIP" ? <span className="mut">whole instance</span>
                        : f.choices?.length ? (
                        // only the accounts the file could mean: a new
                        // account under the same number would lead back
                        // to the same question
                        <select aria-label={`Into which account: ${f.name}`}
                                value={f.account_id ?? ""}
                          onChange={(e) => patch(f.index,
                            { account_id: e.target.value || null })}>
                          <option value="">choose one…</option>
                          {planChoiceOptions(f.choices).map(([id, l]) => (
                            <option key={id} value={id}>{l}</option>
                          ))}
                        </select>
                      ) : (
                        <>
                          <select aria-label={`Into which account: ${f.name}`}
                                  value={f.account_id ?? "__new__"}
                            onChange={(e) => patch(f.index,
                              e.target.value === "__new__"
                                ? { account_id: null }
                                : { account_id: e.target.value })}>
                            <option value="__new__">new account…</option>
                            {(accounts.data?.accounts ?? []).map((a) => (
                              <option key={a.id} value={a.id}>
                                {a.name}{a.mask ? ` …${a.mask}` : ""}</option>
                            ))}
                          </select>
                          {f.account_id === null && (
                            <input aria-label="New account name" value={f.new_account_name}
                              placeholder="new account name"
                              onChange={(e) => patch(f.index,
                                { new_account_name: e.target.value })}
                              style={{ marginLeft: 4, width: "10rem" }} />
                          )}
                        </>
                      )}
                    </td>
                    <td>
                      <select aria-label={`If amounts look backwards: ${f.name}`}
                              value={f.amount_sign}
                        style={!f.sign_certain
                          ? { borderColor: "var(--amber)" } : undefined}
                        title={f.sign_certain ? ""
                          : "couldn't auto-detect — check this one"}
                        onChange={(e) => patch(f.index,
                          { amount_sign: e.target.value,
                            sign_certain: true })}>
                        {SIGNS.map(([v, l]) =>
                          <option key={v} value={v}>{l}</option>)}
                      </select>
                      {!f.sign_certain && <span title="unsure — verify"
                        style={{ color: "var(--amber)" }}> ⚠</span>}
                    </td>
                    <td className="mut">{f.note}
                      {readable(f) && drop!.uploaded[f.index] && <>
                        {" "}{readCell(planKey(f.index))}</>}
                      {isRestoreRow(f) && onRestore
                        && drop!.uploaded[f.index] && <>
                        {" "}<button type="button"
                          onClick={() => onRestore(drop!.uploaded[f.index])}>
                          restore it on its own</button></>}</td>
                  </tr>
                ))}
                {/* a photo is never sent for the plan: its row is drawn
                    here, greyed and unticked, and read only on a press */}
                {photos.map((r) => (
                  <tr key={r.key} style={{ opacity: .45 }}>
                    <td><input aria-label={`Import ${r.name}`} type="checkbox"
                      checked={false} disabled /></td>
                    <td style={{ maxWidth: "16rem", overflow: "hidden",
                                 textOverflow: "ellipsis",
                                 whiteSpace: "nowrap" }}
                        title={r.name}>{r.name}</td>
                    <td>{r.kind}</td>
                    <td className="mut">—</td>
                    <td className="mut">—</td>
                    <td className="mut">{r.note} {readCell(r.key)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {/* photos alone have no plan to run: their rows are all */}
          {plan && <button className="pri" style={{ marginTop: ".6rem" }}
            disabled={run.isPending || !importable.length || saving
                      || unplaced}
            title={saving ? HISTORY_SAVING : undefined}
            onClick={() => {
              // the plan as it stands at the press, for the drop it is
              const c = runCapture(plannedRef.current, latest.current, drop);
              if (c) {
                setPlanned(runStarted(plannedRef.current, c));
                run.mutate(c);
              }
            }}>
            {run.isPending ? "starting…"
              : `Import ${importable.length} file${importable.length === 1 ? "" : "s"}`}
          </button>}
        </>
      )}
    </div>
  );
}

// One door. It takes anything and works out where it goes: a folder of old
// statements, a single CSV, an export ZIP to restore, or a W-2. The list of
// what it accepts lives INSIDE it — that is exactly the information you want
// at the moment you are looking for where to put the file.
// The name test treats "_" as a separator, as file names do ("W2_2023.pdf",
// "2023_TaxReturn.pdf"). An XML file is always an income record: the
// statement importer reads none, and ssa.gov hands earnings out as XML.
const TAXDOC_RE =
  /(?:^|[^a-z0-9])(w-?2|1040|ssa|earnings|transcript|tax[-_ ]?return)(?=[^a-z0-9]|$)/i;
// A photo never goes by its name: a camera file such as "IMG_1040.JPG"
// is not a tax form. Photos get a row of their own and wait for their
// button (PHOTO_NAME_RE, lib/importDrop).
const isTaxDoc = (f: File) => !PHOTO_NAME_RE.test(f.name)
  && (TAXDOC_RE.test(f.name) || /\.xml$/i.test(f.name) || /\bxml\b/i.test(f.type));
// A single export ZIP goes straight to the restore door, which streams it
// to disk under the restore cap; the plan's analyze step reads each file
// into memory under the much smaller statement cap.
const isArchive = (f: File) => /\.zip$/i.test(f.name);

function DropZone({ onFiles, busy, mayRestore = true }: {
  onFiles: (files: File[]) => void; busy: boolean; mayRestore?: boolean;
}) {
  // a single file imports straight off the drop, and the import reads the
  // stored history window — so a history choice still saving holds the door
  const saving = useHistorySaving();
  const [over, setOver] = useState(false);
  const folderRef = useRef<HTMLInputElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const take = (list: FileList | null) => {
    const fs = Array.from(list ?? []);
    if (fs.length) onFiles(fs);
  };
  return (
    <div className={"dropzone" + (over ? " over" : "")}
         onDragOver={(e) => { e.preventDefault(); setOver(true); }}
         onDragLeave={() => setOver(false)}
         onDrop={(e) => {
           e.preventDefault(); setOver(false);
           if (!saving) take(e.dataTransfer.files);
         }}>
      <input aria-label="Choose files"
             ref={fileRef} type="file" multiple style={{ display: "none" }}
             onChange={(e) => { take(e.target.files); e.target.value = ""; }} />
      <input aria-label="Choose a folder" ref={folderRef} type="file" multiple
        // @ts-expect-error non-standard but universal folder picker
        webkitdirectory=""
        style={{ display: "none" }}
        onChange={(e) => { take(e.target.files); e.target.value = ""; }} />
      <div style={{ fontSize: "1.05rem", fontWeight: 600 }}>
        {busy ? "reading…" : saving ? HISTORY_SAVING : "Drop files here"}</div>
      <div style={{ display: "flex", gap: ".5rem", justifyContent: "center",
                    flexWrap: "wrap", margin: ".6rem 0" }}>
        <button className="pri" disabled={busy || saving}
                onClick={() => fileRef.current?.click()}>choose files</button>
        <button disabled={busy || saving}
                onClick={() => folderRef.current?.click()}>
          or a whole folder</button>
      </div>
      <div className="sub">
        CSV · OFX/QFX · Quicken QIF · a text-layer PDF statement ·
        Mint / YNAB / Monarch / Copilot / Simplifi exports ·
        {mayRestore
          ? " an Oikonome export ZIP to restore ·"
          : ""} W-2, 1040 and ssa.gov earnings records.
        {!mayRestore && (
          <div style={{ marginTop: ".25rem" }}>Restoring an Oikonome export
            over this household is the account owner's — ask them.</div>
        )}
        <div style={{ marginTop: ".25rem" }}>Formats are detected, categories
          mapped, rows your bank connection already covers skipped — and
          every import is undoable.</div>
      </div>
    </div>
  );
}

// heading/prelude: the Accounts page embeds this section as "Connect
// accounts and import" with the Account-management card on top; the
// standalone /import deep link keeps its own name and shape. The page is
// "Import", as the menu calls it: it takes statements, tax forms and a
// whole-household restore, not transactions alone.
export default function Import({ heading = "Import",
                                 prelude = null, connect = null,
                                 manual = null }: {
  heading?: string; prelude?: ReactNode;
  // Accounts embeds this section with `connect`: the bank card and the
  // file card then render as two EQUAL columns, because connecting a
  // live feed and uploading history are peer choices, not steps. The
  // standalone /import page passes neither and keeps its single column.
  connect?: ReactNode; manual?: ReactNode;
} = {}) {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  const batches = useQuery({ queryKey: ["batches"], queryFn: api.importBatches });
  // the setup wizard embeds this page inside its Connect step, which shows
  // the same history choice right below — once on screen is enough
  const inWizard = useLocation().pathname.endsWith("/welcome");
  // What the one door handed over, and where it routed it.
  const [drop, setDrop] = useState<Drop<File> | null>(null);
  // each tax card under a hand-off id of its own
  const [taxDocs, setTaxDocs] = useState<{ id: number; file: File }[]>([]);
  const [mapping, setMapping] = useState<MappingNeeded | null>(null);
  const [outcome, setOutcome] = useState<ImportOutcome | null>(null);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["batches"] });
    qc.invalidateQueries({ queryKey: ["today"] });
    qc.invalidateQueries({ queryKey: ["txns"] });
    qc.invalidateQueries({ queryKey: ["accounts"] });
    qc.invalidateQueries({ queryKey: ["calendar"] });
  };

  // restoring an export is the owner's — and never the shared demonstration
  // login's, which may not point the archive's mail relay and AI endpoints
  // anywhere new, so the drop zone does not offer it one
  const mayRestore = isOwner(me) && !sharedLock(me.data, "grant");

  // Route each drop to its pipeline so the person never has to pick one.
  // A tax/income document is its own pipeline (it builds the
  // income spine, not the ledger); everything else goes through the plan.
  const route = (files: File[]) => {
    setOutcome(null); setMapping(null);
    if (files.length === 1 && isArchive(files[0]) && mayRestore) {
      setDrop(null); setTaxDocs([]); restore.mutate(files[0]);
      return;
    }
    const d = routeDrop(nextId(), files, isTaxDoc);
    setTaxDocs(handOffs(d.nameTax));
    setDrop(d);
  };

  // The restore door is step-up gated. Open the window before sending the
  // archive, so a large file is not uploaded once only to be refused.
  const elevate = useElevate();
  const restore = useMutation({
    mutationFn: async (f: File) => {
      const st = await api.elevation().catch(() => null);
      if (st && !st.elevated) await elevate(false);
      return api.importFile(f, "", "bank");
    },
    onSuccess: (r) => {
      setOutcome(r.result?.restore_started ? null : r);
      qc.invalidateQueries({ queryKey: ["restore-progress"] });
      refresh();
    },
    onError: (e) => setOutcome({ result: { error:
      /^413\b/.test(e instanceof Error ? e.message : "")
        ? "This export is larger than the instance accepts — restores take "
          + "up to 500 MB, and a proxy in front of the instance may cap "
          + "uploads lower."
        : errText(e) }, mapping_needed: null }),
  });

  // A CSV the detector can't read needs its columns mapped by hand. The
  // plan already decided its destination and convention, so re-submit it
  // with those rather than asking again.
  const escalate = useMutation({
    mutationFn: ({ f, accountId, sign, newName }: {
      f: File; accountId: string; sign: string; newName: string;
    }) => api.importFile(f, accountId, sign, newName),
    onSuccess: (r) => {
      if (r.mapping_needed) setMapping(r.mapping_needed);
      else { setOutcome(r); refresh(); }
    },
    onError: (e) => setOutcome({ result: { error: errText(e) },
                                 mapping_needed: null }),
  });

  // The folder this page submitted, kept until its job settles: a CSV
  // whose columns the detector could not read comes back "import it alone
  // to map them", and the plan already decided its destination and
  // convention, so it goes straight to the mapping step with those.
  const submitted = useRef<{ jobId: string; decided: BulkPlanFile[];
                             files: File[] } | null>(null);
  const onNeedsMapping = (f: File, accountId: string, sign: string,
                          newName: string) =>
    escalate.mutate({ f, accountId, sign, newName });
  const bulkSettled = (job: BulkJob) => {
    const mine = submitted.current?.jobId === job.job_id
      ? submitted.current : null;
    submitted.current = null;
    // a CSV whose columns need mapping, or a YNAB register of several
    // accounts: both are finished one file at a time, on their own card
    const stuck = job.files.find((x) => !x.ok
      && (String(x.error).includes("map them")
          || YNAB_SEVERAL.test(String(x.error))));
    const decided = stuck && mine?.decided.find((f) => f.index === stuck.index);
    const file = stuck && mine?.files[stuck.index];
    if (decided && file)
      onNeedsMapping(file, decided.account_id ?? "", decided.amount_sign,
                     decided.new_account_name ?? "");
    // an import writes ledger rows and maybe accounts: the things that
    // read them, not every query in the app — but that includes every
    // page derived from the ledger (lenses, reports, bills, merchants,
    // reimbursements, business books, budget snapshots), which a
    // 30s-fresh cache would otherwise keep showing pre-import numbers.
    // Prefix invalidates cost nothing while those pages are unmounted.
    for (const k of ["batches", "today", "txns", "accounts", "calendar",
                     "onboarding", "lens-month", "lens-year", "report",
                     "bills", "merchants", "reimb", "biz",
                     "budget-snapshots"])
      qc.invalidateQueries({ queryKey: [k] });
    if (job.restore_started)
      qc.invalidateQueries({ queryKey: ["restore-progress"] });
  };

  if (accounts.isPending)
    return <div className="centered"><span className="mut">loading…</span></div>;

  // importing is a write — the /import deep link rendered the full
  // forms for viewers (Accounts already hides its embedded copy)
  if (isViewer(me))
    return (
      <>
        <h1>Import</h1>
        <p className="sub">View-only access — the instance owner manages
          imports.</p>
      </>
    );

  const res = outcome?.result;

  return (
    <>
      <h1>{heading}</h1>
      {prelude}
      {/* demo = no data doors; disabled-in-place, 403 backstop */}
      <DemoLock on={me.data?.demo}>
      {connect ? (
        // .grid2 collapses to one column under 800px, so the phone gets
        // the same two cards stacked — bank first, which is the one most
        // people want.
        <div className="grid2">
          {connect}
          <div className="card">
            <h2>Import a file</h2>
            <p className="sub" style={{ marginTop: 0 }}>
              History from anywhere — a statement, an export from another
              app, or a whole folder of them.</p>
            <DropZone onFiles={route} busy={escalate.isPending || restore.isPending}
                      mayRestore={mayRestore} />
            {manual}
          </div>
        </div>
      ) : (
        <DropZone onFiles={route} busy={escalate.isPending || restore.isPending}
                  mayRestore={mayRestore} />
      )}
      {/* the household's history reach — the same setting the wizard's
          Connect step writes; a file's rows older than it are left out */}
      {!inWizard && (
        <div className="card">
          <HistoryChoice footnote={false} />
        </div>
      )}

      {res?.error && (
        <Note tone="bad">{res.error}
          {/* the file goes to the card picked; the YNAB card asks on
              its own row */}
          {!!res.choices?.length && !mapping && escalate.variables && (
            <AccountChoices choices={res.choices} busy={escalate.isPending}
              onPick={(id) => escalate.mutate(
                { ...escalate.variables!, accountId: id })} />
          )}
        </Note>
      )}
      {res && !res.error && (
        <Note tone="good">
          {res.source && <b>{res.source} — </b>}
          {importCountText(res)}
          {res.corrected
            ? ` · corrected ${res.corrected} an earlier import read `
              + "differently (sign or year)"
            : ""}.
          <OlderRowsNote n={res.skipped_older} />
          {res.note && <div style={{ marginTop: ".3rem" }}>{res.note}</div>}
          {!!res.kept_annotated && (
            <div style={{ marginTop: ".3rem" }}>
              Kept {res.kept_annotated} earlier row{res.kept_annotated === 1
                ? "" : "s"} on the picked account: you had added notes,
              receipts or other changes to {res.kept_annotated === 1
                ? "it" : "them"}.</div>)}
          {!!res.foreign_left && (
            <div style={{ marginTop: ".3rem" }}>
              Left {res.foreign_left} row{res.foreign_left === 1 ? "" : "s"} on
              the picked account that name one of these YNAB accounts but came
              from another export — undo that import below if they do not
              belong there.</div>)}
          {res.split_accounts && (
            <ul style={{ margin: ".4rem 0 0 1.2rem" }}>
              {Object.entries(res.split_accounts).map(([name, n]) => (
                <li key={name}>{name}: {n as number} transactions</li>
              ))}
            </ul>
          )}
          {(res.warnings ?? []).length > 0 && (
            <ul style={{ margin: ".4rem 0 0 1.2rem" }}>
              {res.warnings!.map((w, i) => <li key={i}>{w}</li>)}
            </ul>
          )}
        </Note>
      )}

      {/* the mapping step appears ONLY when a file actually needs it */}
      {mapping && mapping.kind === "ynab_accounts" && (
        <YnabAccountsCard key={mapping.token} need={mapping}
                          onDone={(r) => {
                            // the same refusal contract as the column card
                            if (!r.error || r.expired) setMapping(null);
                            setOutcome({ result: r, mapping_needed: null });
                            refresh();
                          }} />
      )}
      {mapping && mapping.kind !== "ynab_accounts" && (
        <MappingCard key={mapping.token} need={mapping}
                     onDone={(r) => {
                       // A refusal normally keeps the card up so the person
                       // can fix the one column that was wrong instead of
                       // re-uploading — the server hands back a fresh claim
                       // token when correcting is still possible. `expired`
                       // says it is not: the upload is gone, and a card that
                       // cannot submit must not stay on screen, so close it
                       // and let the message send them to the drop zone.
                       if (!r.error || r.expired) setMapping(null);
                       setOutcome({ result: r, mapping_needed: null });
                       refresh();
                     }} />
      )}

      {/* Unconditional, and NOT gated on having just uploaded: the
          restore is a background job that outlives this page, and the
          card's own copy promises exactly that. Mounted behind the upload
          state, a reload — or simply walking to another page and back —
          would leave a running restore with nothing on screen at all, and
          the only way to learn it was still going would be to drop the same
          archive again and be refused. The card renders null while the
          job is idle, so there is nothing to gate. */}
      <RestoreProgressCard onDone={() => invalidateAfterRestore(qc)} />

      <BulkJobCard onSettled={bulkSettled} />

      <PlanReview drop={drop}
                  onSubmitted={(job, decided, files) => {
                    submitted.current = { jobId: job.job_id, decided,
                                          files };
                    if (job.restore_started)
                      qc.invalidateQueries({ queryKey: ["restore-progress"] });
                    // a plan with nothing left to run (an archive alone)
                    // is settled in the submit's own answer
                    if (!bulkJobLive(job)) bulkSettled(job);
                  }}
                  onTaxDocs={(fs) => setTaxDocs((t) => [...t, ...handOffs(fs)])}
                  onRestore={mayRestore ? (f) => {
                    setDrop(null); restore.mutate(f);
                  } : undefined} />

      {taxDocs.map((t) => (
        <TaxDocsCard key={t.id} file={t.file} />
      ))}
      <StoredDocuments />

      {/* a failed read keeps the card's place: gone, it read as no imports
          to undo */}
      {batches.data === undefined && batches.isError ? (
        <div className="card"><h2>Recent imports</h2>
          <FailedLine q={batches} what="the recent imports" /></div>
      ) : (<>
        <StaleLine query={batches} />
        {/* an answered empty list says so (the phone's words) */}
        {batches.data && batches.data.batches.length === 0
          ? <div className="card"><h2>Recent imports</h2>
              <p className="mut">{EMPTY_LINES.imports}</p>
              {/* accounts filled from files no batch here imported: the
                  server's words, so "nothing to undo" is not read as
                  "nothing imported" */}
              {batches.data.older_imports_line && (
                <p className="sub">{batches.data.older_imports_line}</p>)}</div>
          : <BatchList rows={batches.data?.batches ?? []} onChanged={refresh} />}
      </>)}
      </DemoLock>
    </>
  );
}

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
  const raw = e instanceof Error ? e.message : "";
  const m = /^409:\s*([\s\S]*)$/.exec(raw);
  if (!m) return null;
  try {
    const b = JSON.parse(m[1]);
    return Array.isArray(b?.matches) ? b.matches as W2Match[][] : null;
  } catch { return null; }
}

// The people a W-2 can belong to are the server's (w2_people,
// taxdocs.w2_people): the primary earner, and the spouse only in a
// household that has one.
type W2Person = "primary" | "spouse";
const W2_WHOSE: Record<string, string> =
  { primary: "the primary earner", spouse: "the spouse",
    unassigned: "nobody yet" };

// What a W-2 row still needs before it is stored: whose it is, and — when
// it looks like a W-2 already stored — whether it is that form. Both are
// asked, never assumed (specs/w2-wages.md).
function w2RowsUnanswered(rows: TaxdocRow[]): string | null {
  if (rows.some((r) => !r.owner)) return "Say whose each W-2 is first.";
  if (rows.some((r) => r.matches?.length && r.replaces === undefined))
    return "Say whether this is the W-2 already stored or a second one.";
  return null;
}

// Every stored tax and income document: what each is, the years it wrote,
// whose, the file and when — and the way to take one away (put back for 30
// days). The words are the server's (GET /api/import/taxdoc/stored); a
// W-2 keeps its whose-picker, since each counts toward one person's wages.
// Other forms feed no figure and sit collapsed. Hidden until there is one.
// Phone twin: StoredDocuments in mobile/src/app/imports.tsx.
function StoredDocuments() {
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["taxdoc-stored"],
                          queryFn: api.taxdocStored });
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  // every figure the stored income feeds is read again once one moved
  const moved = () => {
    setErr(null);
    qc.invalidateQueries({ queryKey: ["taxdoc-stored"] });
    qc.invalidateQueries({ queryKey: ["taxdoc-w2s"] });
    qc.invalidateQueries({ queryKey: ["report", "cashflow"] });
    qc.invalidateQueries({ queryKey: ["retirement"] });
    // a confirmed W-2 counts in a business's self-employment estimate
    qc.invalidateQueries({ queryKey: ["esttax"] });
  };
  const failed = (e: unknown) => {
    setErr(errText(e));
    qc.invalidateQueries({ queryKey: ["taxdoc-stored"] });
  };
  const remove = useMutation({
    mutationFn: async (d: StoredDoc) => {
      // the confirm says what the removal does, in the server's words
      const fx = await api.taxdocStoredEffect(d);
      if (!window.confirm(`Remove the ${d.kind_label} (${d.years_label})?\n\n`
          + `${fx.effect_line}\n\nYou can put it back for 30 days.`))
        return null;
      return api.taxdocStoredDelete(d);
    },
    onSuccess: (r) => { if (r) moved(); },
    onError: failed,
  });
  const putBack = useMutation({
    mutationFn: (d: StoredDoc) => api.taxdocStoredRestore(d),
    onSuccess: moved, onError: failed,
  });
  const assign = useMutation({
    mutationFn: (v: { w: StoredDoc["w2s"][number]; owner: W2Person }) =>
      api.taxdocW2Owner(v.w, v.owner),
    onSuccess: moved, onError: failed,
  });
  // the payer's name, corrected: no figure reads it, so no confirm
  const rename = useMutation({
    mutationFn: async (d: StoredDoc) => {
      const name = window.prompt("Payer's name", d.employer_shown ?? "");
      if (name === null || !name.trim() || name.trim() === d.employer_shown)
        return null;
      return api.taxdocStoredPayer(d, name.trim());
    },
    onSuccess: (r) => { if (r) moved(); },
    onError: failed,
  });
  const docs = list.data?.documents ?? [];
  if (list.data === undefined && list.isError)
    return (
      <div className="card"><h2 style={{ marginTop: 0 }}>Stored tax &amp; income documents</h2>
        <FailedLine q={list} what="the stored documents" /></div>);
  if (!docs.length) return null;
  const busy = remove.isPending || putBack.isPending || assign.isPending
    || rename.isPending;
  return (
    <div className="card">
      <h2 style={{ marginTop: 0 }}>Stored tax &amp; income documents</h2>
      <p className="mut">Each year uses the newest document that gives the
        figure. Remove one and the next older document's figure takes its
        place, or the year goes blank; a person's wages go back to the sum
        of their W-2s.</p>
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
      {(list.data?.groups ?? []).map((g) => {
        const rows = docs.filter((d) => d.group === g.key);
        const shown = !g.collapsed || open[g.key];
        return (
          <div key={g.key} style={{ marginTop: ".6rem" }}>
            {g.collapsed ? (
              <button type="button" className="as-link" aria-expanded={!!shown}
                      onClick={() => setOpen({ ...open, [g.key]: !shown })}>
                {shown ? "▾" : "▸"} {g.label}</button>
            ) : <h3 style={{ margin: ".2rem 0" }}>{g.label}</h3>}
            {shown && (
              <table>
                <tbody>
                  {rows.map((d) => (
                    <tr key={d.id} style={d.removed ? { opacity: .6 } : undefined}>
                      <td>
                        <b>{d.kind_label}</b> · {d.years_label}
                        {d.employer_shown && <> · {d.employer_shown}
                          {d.abbreviated &&
                            <span className="sub"> (as the IRS abbreviates it)</span>}
                          {d.payer && d.removable && (
                            <>{" "}<button type="button" className="as-link sub"
                                    disabled={busy}
                                    aria-label={`Rename the payer ${d.employer_shown}`}
                                    onClick={() => rename.mutate(d)}>rename payer</button></>)}</>}
                        {/* each W-2's picker names its owner on a server
                            that sends owner_note; older-server path: stands
                            in for `owner_note` — the title says whose */}
                        {d.whose_label && !d.w2s.some((w) => w.owner_note !== undefined)
                          && <span className="sub"> · {d.whose_label}</span>}
                        <div className="sub" style={{ fontSize: 12 }}>
                          {d.removed_label ?? d.stored_label}
                          {d.filename && <span className="hide-m"> · {d.filename}</span>}
                        </div>
                        {d.w2s.map((w) => (
                          <div key={w.id} className="sub" style={{ fontSize: 12 }}>
                            {w.year} W-2 · box 1 {w.box1 == null ? "unread" : money(w.box1)}
                            {/* the EIN steps aside at phone width, so the
                                row's whose-picker and "remove" stay on
                                screen */}
                            {w.ein ? <span className="sub hide-m"> · EIN {w.ein}</span> : null}{" "}
                            <select aria-label={`Whose W-2: ${w.employer_shown || "unknown employer"}`}
                                    value={w.owner} disabled={busy}
                              style={w.owner === "unassigned"
                                ? { borderColor: "var(--amber)" } : undefined}
                              onChange={(e) => assign.mutate(
                                { w, owner: e.target.value as W2Person })}>
                              {w.owner === "unassigned" &&
                                <option value="unassigned" disabled>whose?</option>}
                              {(list.data?.w2_people ?? []).map((p) =>
                                <option key={p.owner} value={p.owner}>{p.label}</option>)}
                            </select>
                            {/* an owner that is not settled, in the
                                server's words: a guess nobody confirmed (left
                                out of the business tax estimate until then)
                                or nobody named */}
                            {w.owner_note && (
                              <span style={{ color: "var(--amber)" }}> {w.owner_note}</span>)}
                            {/* nobody has said this W-2 is this person's
                                (an older app filed it here without asking):
                                its wages count in no business's tax
                                estimate until confirmed. An older server
                                sends no owner_chosen, and nothing is drawn */}
                            {w.owner_chosen === false && w.owner !== "unassigned" && (
                              <>{" "}<button type="button" className="as-link sub"
                                      disabled={busy}
                                      aria-label={`Confirm this W-2 is ${W2_WHOSE[w.owner]}'s`}
                                      onClick={() => assign.mutate(
                                        { w, owner: w.owner as W2Person })}>
                                Confirm whose</button></>)}
                          </div>
                        ))}
                      </td>
                      <td style={{ textAlign: "right" }}>
                        {d.removable && (
                          <button disabled={busy}
                                  onClick={() => remove.mutate(d)}>remove</button>)}
                        {d.restorable && (
                          <button disabled={busy}
                                  onClick={() => putBack.mutate(d)}>put back</button>)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        );
      })}
    </div>
  );
}

// tax & income documents → the lifetime income spine
// (income_annual / income_documents) that Cash Flow coverage and
// retirement analysis read. Analyze → editable preview → commit.
function TaxDocsCard({ file }: { file: File | null }) {
  const qc = useQueryClient();
  // where a document goes is the server's answer for the vision task —
  // the reader of every tax document — never assumed while it loads, and
  // asked afresh on every visit: a cached "stays here" from before a
  // Settings → Advanced → AI change is exactly the claim this line must not make
  const status = useQuery({ queryKey: ["assistant-status"],
                            queryFn: assistantApi.status, retry: false,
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
  // `cell` is the "row:field" draft a "not a number" refusal is about: that
  // cell is marked invalid and points at the message
  const [msg, setMsg] = useState<{ text: string; bad: boolean; cell?: string } | null>(null);
  const msgId = useId();
  const analyze = useMutation({
    mutationFn: (f: File) => api.taxdocAnalyze(f),
    onSuccess: (p) => {
      setMsg(null); setPlan(p); setRows(p.rows); setDrafts({});
      setPicked(new Set(p.rows.map((_, i) => i)));
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const commit = useMutation({
    mutationFn: (settled: TaxdocRow[]) => api.taxdocCommit(plan!.token,
      settled.filter((_, i) => picked.has(i))),
    onSuccess: (r) => {
      setPlan(null); setRows([]);
      // the income spine feeds Cash Flow's coverage and the retirement model
      qc.invalidateQueries({ queryKey: ["report", "cashflow"] });
      qc.invalidateQueries({ queryKey: ["retirement"] });
      if (r.kind === "w2") qc.invalidateQueries({ queryKey: ["taxdoc-w2s"] });
      // the list of stored documents on this page, and the business tax
      // estimate a W-2's wages count in
      qc.invalidateQueries({ queryKey: ["taxdoc-stored"] });
      qc.invalidateQueries({ queryKey: ["esttax"] });
      setMsg({ text: r.kind === "w2"
        ? (r.documents === 1 && r.replaced === 1
            ? "The stored W-2 was updated."
            : `Stored ${r.documents} W-2 document${r.documents === 1 ? "" : "s"}.`)
        : `Income history: ${r.created} year${r.created === 1 ? "" : "s"} added, ${r.updated} updated.`,
        bad: false });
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
  // the one door routed a tax/income document here — read it straight away
  useEffect(() => {
    if (file) analyze.mutate(file);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file]);
  const upd = (i: number, f: string, v: string) => {
    setDrafts({ ...drafts, [`${i}:${f}`]: v });
    // typing in the refused cell answers its message
    if (msg?.cell === `${i}:${f}`) setMsg(null);
  };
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
                   bad: true, cell: k });
          return;
        }
        continue;
      }
      (out[i] as Record<string, unknown>)[f] = n;
    }
    commit.mutate(out);
  };
  const FIELDS: [keyof TaxdocRow, string][] =
    plan?.kind === "ssa"
      ? [["ss_earnings", "SS-taxed"], ["medicare_earnings", "Medicare-taxed"]]
      : [["wages", "Wages"], ["total_income", "Total income"],
         ["agi", "AGI"], ["taxable_income", "Taxable"],
         ["tax_paid", "Total tax"]];
  // Its own card only while it has something to say.
  if (!file && !plan && !msg) return null;
  return (
    <div className="card">
      <h2 style={{ marginTop: 0 }}>Tax &amp; income document</h2>
      <p className="mut">This builds your lifetime income history — it powers
        the Cash Flow report's early years and retirement analysis, not the
        ledger. Where to get each:{" "}
        <a href="https://github.com/oikonome/oikonome/blob/main/docs/tax-documents.md"
          target="_blank" rel="noreferrer">the how-to</a>.
        {vision?.where === "remote" ? <b>{whereLine}</b> : whereLine}</p>
      {msg && <Note tone={msg.bad ? "bad" : "good"} id={msgId}
                   onDismiss={() => setMsg(null)}>{msg.text}</Note>}
      {analyze.isPending && <p className="mut">reading {file?.name}…</p>}
      {plan && plan.kind !== "w2" && (
        <>
          <table style={{ marginTop: ".6rem" }}>
            <thead><tr><th><span className="sr-only">Select</span></th>
              <th>Year</th>
              {FIELDS.map(([f, label]) => <th className="num" key={f}>{label}</th>)}
              <th><span className="sr-only">Actions</span></th></tr></thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={r.year}>
                  <td><input aria-label={`Import ${r.year}`} type="checkbox" checked={picked.has(i)}
                    onChange={() => { const n = new Set(picked);
                      if (n.has(i)) n.delete(i); else n.add(i);
                      setPicked(n); }} /></td>
                  <td>{r.year}</td>
                  {FIELDS.map(([f, fl]) => (
                    <td className="num" key={f}>
                      <input size={9}
                        {...fieldProps(`${r.year} ${fl}`,
                          msg?.cell === `${i}:${f as string}`
                            ? { error: true, describedBy: [msgId] } : {})}
                        style={{ minHeight: 0, padding: ".1rem .3rem",
                                 textAlign: "right" }}
                        value={drafts[`${i}:${f as string}`]
                               ?? (r[f] == null ? "" : String(r[f]))}
                        onChange={(e) => upd(i, f as string, e.target.value)} />
                    </td>
                  ))}
                  <td><span className={"pill " + (r.exists ? "a" : "g")}>
                    {r.exists ? "update" : "new"}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
          <div style={{ display: "flex", gap: ".6rem", marginTop: ".6rem",
                        alignItems: "center" }}>
            <button className="pri" disabled={commit.isPending || !picked.size}
                    onClick={save}>
              {commit.isPending ? "saving…"
                : `Save ${picked.size} year${picked.size === 1 ? "" : "s"}`}</button>
            <button onClick={() => { setPlan(null); setRows([]); }}>cancel</button>
            <span className="sub">only checked rows are written; existing
              years merge (this document's columns only)</span>
          </div>
        </>
      )}
      {plan && plan.kind === "w2" && (
        <div style={{ marginTop: ".6rem" }}>
          {/* what the reader saw, correctable before it is stored: a
              misread year or box 1 is otherwise stored wrong or discarded */}
          {rows.map((r, i) => {
            const cell = (f: string, shown: unknown) =>
              drafts[`${i}:${f}`] ?? (shown == null ? "" : String(shown));
            return (
              <p key={i} style={{ margin: ".3rem 0", display: "flex",
                                  gap: ".5rem", flexWrap: "wrap",
                                  alignItems: "center" }}>
                W-2 ·
                <label>employer{" "}
                  <input size={22} placeholder="unknown employer"
                    value={cell("employer", r.employer)}
                    onChange={(e) => upd(i, "employer", e.target.value)} />
                </label>
                <label>year{" "}
                  <input size={5} inputMode="numeric"
                    value={cell("year", r.year)}
                    onChange={(e) => upd(i, "year", e.target.value)} />
                </label>
                <label>box 1 wages{" "}
                  <input size={10} inputMode="decimal" placeholder="unread"
                    style={{ textAlign: "right" }}
                    value={cell("box1", r.boxes?.["1"] ?? r.box1)}
                    onChange={(e) => upd(i, "box1", e.target.value)} />
                </label>
                {/* the form does not print which of the household it
                    belongs to, and each person's wages are summed apart */}
                <label>whose{" "}
                  <select value={r.owner ?? ""}
                    onChange={(e) => setRows(rows.map((x, j) => j === i
                      ? { ...x, owner: e.target.value as W2Person } : x))}>
                    {!r.owner && <option value="" disabled>choose…</option>}
                    {(plan.w2_people ?? []).map((p) =>
                      <option key={p.owner} value={p.owner}>{p.label}</option>)}
                  </select>
                </label>
                {r.ein ? <span>EIN {r.ein}</span> : null}
                {/* two people at one employer can earn the same box 1, so
                    a lookalike is asked about, never merged */}
                {r.matches?.length ? (
                  <span style={{ flexBasis: "100%" }}>
                    This looks like a W-2 already stored. Is it{" "}
                    {r.matches.map((m) => (
                      <label key={m.id}><input type="radio"
                        name={`w2same-${i}`} checked={r.replaces === m.id}
                        onChange={() => setRows(rows.map((x, j) => j === i
                          ? { ...x, replaces: m.id } : x))} />
                        {" "}the same form as the one stored for{" "}
                        {W2_WHOSE[m.owner] ?? "nobody yet"} ({
                          m.employer || "unknown employer"}, {
                          m.box1 == null ? "unread" : money(m.box1)}) —
                        replace it</label>
                    ))}{" "}
                    <label><input type="radio" name={`w2same-${i}`}
                      checked={r.replaces === null}
                      onChange={() => setRows(rows.map((x, j) => j === i
                        ? { ...x, replaces: null } : x))} />
                      {" "}a second W-2 — keep both</label>
                  </span>
                ) : null}</p>
            );
          })}
          <button className="pri" disabled={commit.isPending}
                  onClick={() => {
                    const s = settleW2Rows(rows, drafts, parseMoneyDraft);
                    if (!s.ok) { setMsg({ text: s.error, bad: true }); return; }
                    const ask = w2RowsUnanswered(s.rows);
                    if (ask) { setMsg({ text: ask, bad: true }); return; }
                    // the lookalikes were the server's to show, not to send
                    commit.mutate(s.rows.map(({ matches: _m, ...r }) => r));
                  }}>
            {commit.isPending ? "saving…" : "Store W-2"}</button>{" "}
          <button onClick={() => { setPlan(null); setRows([]); }}>cancel</button>
        </div>
      )}
    </div>
  );
}

function MappingCard({ need, onDone }: {
  need: ColumnMappingNeeded;
  onDone: (result: NonNullable<ImportOutcome["result"]>) => void;
}) {
  const [cols, setCols] = useState<Record<string, string>>({
    date_col: "", amount_col: "", name_col: "",
    merchant_col: "", category_col: "", debit_col: "", credit_col: "",
  });
  // The claim token can be REPLACED by a refusal. Finishing the import
  // consumes the stashed upload, and the commonest mapping mistake — the
  // wrong date column — is only caught while the rows are being parsed,
  // after that has happened. The server re-stashes the same file and
  // returns a new token; submitting the old one again would only ever
  // answer "upload expired".
  const [token, setToken] = useState(need.token);
  // the import reads the stored history window; a choice still saving waits
  const saving = useHistorySaving();
  const finish = useMutation({
    mutationFn: () => api.importMapped(token, cols),
    onSuccess: (r) => {
      if (r.result.token) setToken(r.result.token);
      onDone(r.result);
    },
    onError: (e) => onDone({ error: errText(e) }),
  });
  // A column is named by its POSITION ("#3"), not its header text:
  // duplicate column names are common in bank exports, and by name the two
  // would be one choice — the preview reading the first while the import
  // read the last. The server reads "#n" as the n-th cell.
  const dup = (h: string) =>
    need.header.indexOf(h) !== need.header.lastIndexOf(h);
  const sel = (key: string, label: string, required: boolean) => (
    <label>{label}
      <select required={required} value={cols[key]}
              onChange={(e) => setCols({ ...cols, [key]: e.target.value })}>
        <option value="">{required ? "— pick —" : "— none —"}</option>
        {need.header.map((h, i) => (
          <option key={i} value={`#${i}`}>
            {h}{dup(h) ? ` (column ${i + 1})` : ""}</option>))}
      </select>
    </label>
  );
  // the engine takes either one signed Amount or one-sided columns (debit =
  // money out). Files that only carry one side — a Withdrawals column and no
  // Deposits — import fine, so ONE of the three columns unlocks the button,
  // matching what the server accepts.
  const ready = cols.date_col && cols.name_col &&
    (cols.amount_col || cols.debit_col || cols.credit_col);
  return (
    <div className="card">
      <h2>Map the columns</h2>
      <p className="mut">Couldn't auto-detect <b>{need.filename}</b> — pick
        which column is which:</p>
      <div className="field-grid">
        {sel("date_col", "Date column", true)}
        {sel("amount_col", "Amount column", false)}
        {sel("name_col", "Description / payee column", true)}
        {sel("merchant_col", "Merchant column (optional)", false)}
        {sel("category_col", "Category column (optional)", false)}
      </div>
      <details className="disclosure" style={{ marginTop: ".5rem" }}>
        <summary className="mut">
          No single Amount column? Map Debit and/or Credit instead — either
          one alone is fine</summary>
        <div className="field-grid" style={{ marginTop: ".4rem" }}>
          {sel("debit_col", "Debit column (money out)", false)}
          {sel("credit_col", "Credit column (money in)", false)}
        </div>
      </details>
      {/* a live preview of the first rows UNDER the chosen
          mapping. Without it you confirmed a column mapping against column
          names alone — and a wrong guess is a whole import to undo. */}
      {(need.sample ?? []).length > 0 && (
        <div style={{ marginTop: ".8rem" }}>
          <div className="sub">Your first rows, read the way you have mapped
            them:</div>
          <table style={{ marginTop: ".35rem" }}>
            <thead><tr><th>Date</th><th>Description</th>
              <th className="num">Amount</th></tr></thead>
            <tbody>
              {need.sample!.map((row, i) => {
                const at = (col: string) => {
                  const j = col.startsWith("#") ? Number(col.slice(1)) : -1;
                  return j >= 0 ? (row[j] ?? "") : "";
                };
                const amt = cols.amount_col ? at(cols.amount_col)
                  : [at(cols.debit_col), at(cols.credit_col)]
                      .filter(Boolean).join(" / ");
                return (
                  <tr key={i}>
                    <td className="mut">{at(cols.date_col) || "—"}</td>
                    <td>{at(cols.name_col) || "—"}</td>
                    <td className="num">{amt || "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <button className="pri" style={{ marginTop: ".7rem" }}
              disabled={!ready || finish.isPending || saving}
              title={saving ? HISTORY_SAVING : undefined}
              onClick={() => finish.mutate()}>
        Import with this mapping
      </button>
    </div>
  );
}

// The refusal a folder import gives a YNAB register of several accounts:
// it is finished on its own, on the card below.
const YNAB_SEVERAL = /covers \d+ YNAB accounts/;

// Every YNAB account answered: an account, a new account with a name, or
// skip — and not everything skipped. The server refuses the same cases.
const ynabAllAnswered = (names: string[], dest: Record<string, string>,
                         newName: Record<string, string>) =>
  names.every((n) => !!dest[n]
              && (dest[n] !== "__new__" || !!(newName[n] ?? "").trim()))
  && names.some((n) => dest[n] && dest[n] !== "skip");

// A YNAB register names several YNAB accounts — a checking account and a
// card in one file. Each goes where the person says: an account here, a
// new one, or nowhere. Nothing is matched by name, because a card's lines
// put on checking count twice.
function YnabAccountsCard({ need, onDone }: {
  need: YnabAccountsNeeded;
  onDone: (result: NonNullable<ImportOutcome["result"]>) => void;
}) {
  const accounts = useQuery({ queryKey: ["accounts"], queryFn: api.accounts });
  // a correctable refusal re-parks the file under a new token
  const [token, setToken] = useState(need.token);
  // the import reads the stored history window; a choice still saving waits
  const saving = useHistorySaving();
  // "" = not answered yet, "skip", "__new__", or an account id
  const [dest, setDest] = useState<Record<string, string>>({});
  const [newName, setNewName] = useState<Record<string, string>>(() =>
    Object.fromEntries(need.accounts.map((a) => [a.name, a.name])));
  // removing what an earlier import left on the picked account is the
  // default when there is something to remove; the person can keep it
  const [remove, setRemove] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(need.accounts.map((a) => [a.name,
                                                 a.stored_on_pick > 0])));
  // a new-account name that leads to several cards: the ones it could
  // mean, asked under the YNAB account it was typed for
  const [asked, setAsked] = useState<{ for: string;
                                       choices: AccountChoice[] } | null>(null);
  // the account picked from those choices, with the name typed that led
  // there: sent together, so the pick is remembered under that name
  const [picked, setPicked] = useState<Record<string, { id: string;
                                                        typed: string }>>({});
  const names = need.accounts.map((a) => a.name);
  const pickName = accounts.data?.accounts.find((a) => a.id === need.pick)
    ?.name ?? "the picked account";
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
      return api.importYnabAccounts(token, answers, removing);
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
  return (
    <div className="card">
      <h2>Where does each YNAB account go?</h2>
      <p className="mut"><b>{need.filename}</b> holds {need.accounts.length}{" "}
        YNAB accounts. Choose an account for each, or skip it — nothing is
        imported until every one has an answer.</p>
      <div style={{ overflowX: "auto" }}>
        <table style={{ fontSize: 13 }}>
          <thead><tr><th>YNAB account</th><th className="num">Rows</th>
            <th>Dates</th><th>Into</th></tr></thead>
          <tbody>
            {need.accounts.map((a) => (
              <tr key={a.name}>
                <td>{a.label}</td>
                <td className="num">{a.rows}</td>
                <td className="mut">{mmdd(a.first_date)}–{mmdd(a.last_date)}</td>
                <td>
                  <select aria-label={`Into which account: ${a.label}`} value={dest[a.name] ?? ""}
                    onChange={(e) => setDest({ ...dest,
                                               [a.name]: e.target.value })}>
                    <option value="">— choose —</option>
                    {(accounts.data?.accounts ?? []).map((x) => (
                      <option key={x.id} value={x.id}>
                        {x.name}{x.mask ? ` …${x.mask}` : ""}</option>
                    ))}
                    <option value="__new__">new account…</option>
                    <option value="skip">skip — don't import</option>
                  </select>
                  {dest[a.name] === "__new__" && (
                    <input aria-label="New account name" value={newName[a.name] ?? ""}
                      placeholder="new account name"
                      onChange={(e) => setNewName({ ...newName,
                                                    [a.name]: e.target.value })}
                      style={{ marginLeft: 4, width: "10rem" }} />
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
                    <label style={{ display: "block", marginTop: ".3rem" }}>
                      <input type="checkbox" checked={!!remove[a.name]}
                        onChange={(e) => setRemove({ ...remove,
                          [a.name]: e.target.checked })} />{" "}
                      remove the {a.stored_on_pick} row
                      {a.stored_on_pick === 1 ? "" : "s"} an earlier import
                      of this file put on {pickName}
                    </label>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {names.some((n) => remove[n] && dest[n] && dest[n] !== need.pick
                  && need.accounts.find((a) => a.name === n)!.stored_on_pick > 0) && (
        <p className="mut" style={{ marginTop: ".5rem" }}>Rows you have added
          notes, receipts or other changes to are kept. Undoing this import
          later does not bring removed rows back.</p>
      )}
      <button className="pri" style={{ marginTop: ".7rem" }}
              disabled={!ready || finish.isPending || saving}
              title={saving ? HISTORY_SAVING : undefined}
              onClick={() => finish.mutate()}>
        Import these accounts
      </button>
    </div>
  );
}

// the owner said no to the kept-rows question: nothing happened, so
// nothing is reported
const UNDO_CANCELLED = "undo cancelled";

function BatchList({ rows, onChanged }: {
  rows: { id: string; created_at: string; filename: string | null;
          source: string; row_count: number | null;
          annotations?: number }[];
  onChanged: () => void;
}) {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const owner = isOwner(me);
  const [warning, setWarning] = useState<string | null>(null);
  const undo = useMutation({
    mutationFn: async (batch_id: string) => {
      try {
        return await api.importRollback(batch_id);
      } catch (e) {
        // rows only a note naming no feed account would keep: the server
        // asks the owner before deleting them (otherwise the undo would
        // strip their batch and leave them for good), and the answer
        // re-sends the undo. Deleting them anyway is the owner's alone.
        const q = owner ? keptRowsQuestion(e) : null;
        if (!q) throw e;
        if (!window.confirm(`${q}\n\nUndo anyway?`))
          throw new Error(UNDO_CANCELLED);
        return await api.importRollback(batch_id, true);
      }
    },
    onSuccess: (r, batch_id) => {
      // the undone batch leaves the table now; the refetch that follows
      // only re-proves what the server has already committed
      removeFromList<{ batches: Batch[] }, Batch>(qc, ["batches"], "batches",
                                                  (b) => b.id === batch_id);
      setWarning(undoNote(r)); onChanged();
    },
    // a refusal (a sync running, a batch already gone) says why in place
    // of a button that silently re-enables
    onError: (e) => {
      if (e instanceof Error && e.message === UNDO_CANCELLED) return;
      // a member's undo that would leave kept rows: the server's note says
      // why, in place, with nothing to override it
      const note = keptRowsNote(e) ?? keptRowsQuestion(e);
      if (note) { setWarning(`Not undone. ${note}`); return; }
      window.dispatchEvent(new CustomEvent("oiko-toast",
        { detail: `Couldn't undo the import — ${errText(e)}` }));
    },
  });
  if (rows.length === 0) return null;
  return (
    <div className="card">
      <h2>Recent imports</h2>
      {warning && <Note onDismiss={() => setWarning(null)}>{warning}</Note>}
      <table>
        <thead>
          <tr><th>When</th><th>File</th><th>Source</th>
              <th className="num">Rows</th><th><span className="sr-only">Actions</span></th></tr>
        </thead>
        <tbody>
          {rows.map((b) => (
            <tr key={b.id}>
              <td className="mut" style={{ whiteSpace: "nowrap" }}>{mmdd(b.created_at)}</td>
              <td className="mut">{b.filename ?? "·"}</td>
              <td><span className="pill m">{b.source}</span></td>
              <td className="num">{b.row_count}</td>
              <td>
                <button disabled={undo.isPending && undo.variables === b.id}
                        onClick={() => {
                          if (window.confirm(`Remove all ${b.row_count ?? 0} rows from this import?`
                              + (b.annotations ? ` ${b.annotations} receipt${b.annotations === 1 ? "" : "s"}/note${b.annotations === 1 ? "" : "s"}/pairing${b.annotations === 1 ? "" : "s"} added to these rows since will be lost too.` : "")))
                            undo.mutate(b.id);
                        }}>undo</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
