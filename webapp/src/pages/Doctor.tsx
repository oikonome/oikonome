import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Navigate } from "react-router";
import { api, errText, mmdd, money, req, toast,
         type ScriptHeartbeat } from "../api/client";
import { patchList, removeFromList } from "../api/cache";
import { isOwner } from "../role";
import { WATCH_HOURS_MAX, watchHours } from "../settingsIndex";
import Note from "../components/Note";
import { FailedLine, StaleLine } from "../components/Loaded";

function age(hours: number): string {
  if (hours < 1) return `${Math.round(hours * 60)}m ago`;
  if (hours < 48) return `${hours.toFixed(1)}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

function ScriptRow({ s, viewer }: { s: ScriptHeartbeat; viewer: boolean }) {
  const qc = useQueryClient();
  type Scripts = { scripts: ScriptHeartbeat[] };
  const box = useRef<HTMLInputElement>(null);
  // why the last change was not saved; the box then shows the setting
  // that stands, never the number that was refused
  const [failed, setFailed] = useState<string | null>(null);
  const showSaved = (hours: number | null | undefined) => {
    if (box.current) box.current.value = String(hours ?? 0);
  };
  const save = useMutation({
    mutationFn: (body: { expected_hours?: number; alerts?: boolean }) =>
      api.doctorScriptUpdate(s.source, body),
    // the checkbox is bound to the cached row, so it would snap back
    // until the refetch landed — write the new value there first, and
    // restore the old one only if the server refuses
    onMutate: async (body) => {
      setFailed(null);
      await qc.cancelQueries({ queryKey: ["doctor-scripts"] });
      const prev = qc.getQueryData<Scripts>(["doctor-scripts"]);
      patchList<Scripts, ScriptHeartbeat>(qc, ["doctor-scripts"], "scripts",
        (r) => r.source === s.source,
        (r) => ({ ...r,
          ...(body.alerts !== undefined ? { alerts: body.alerts ? 1 : 0 } : {}),
          ...(body.expected_hours !== undefined
              ? { expected_hours: body.expected_hours } : {}) }));
      return { prev };
    },
    onError: (e, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(["doctor-scripts"], ctx.prev);
      showSaved(ctx?.prev?.scripts.find((r) => r.source === s.source)
        ?.expected_hours);
      setFailed(`Not saved. ${errText(e)}`);
    },
    // only the scripts view can have moved (status is derived from the
    // expectation); the full health run polls on its own every 10s
    onSuccess: () => qc.invalidateQueries({ queryKey: ["doctor-scripts"] }),
  });
  return (<>
    <tr>
      <td style={{ whiteSpace: "nowrap" }}>
        <span className={"pill " + (s.status === "fresh" ? "g"
          : s.status === "stale" ? "a" : "")}>
          {s.status}
        </span>
      </td>
      <td>
        {s.label ?? s.source}
        {s.label && s.label !== s.source &&
          <span className="mut"> ({s.source})</span>}
      </td>
      <td className="mut" style={{ whiteSpace: "nowrap" }}>
        {age(s.age_hours)}{s.last_rows != null && ` · ${s.last_rows} rows`}
      </td>
      <td style={{ whiteSpace: "nowrap" }}>
        every{" "}
        <input ref={box} aria-label={`${s.label ?? s.source}: expected every how many hours`}
               type="number" min={0} max={WATCH_HOURS_MAX} style={{ width: "4.5em" }}
          defaultValue={s.expected_hours ?? 0}
          disabled={save.isPending || viewer}
          onBlur={(e) => {
            // a number box hands over text it cannot read as ""
            const r = watchHours(e.target.validity.badInput ? "?"
                                                            : e.target.value);
            if ("refused" in r) {
              showSaved(s.expected_hours);
              setFailed(r.refused);
            } else if (r.hours !== (s.expected_hours ?? 0))
              save.mutate({ expected_hours: r.hours });
          }} />{" "}
        <span className="mut">h (0 = don't warn)</span>
      </td>
      <td style={{ whiteSpace: "nowrap" }}>
        <label className="mut">
          <input type="checkbox" checked={!!s.alerts}
            disabled={save.isPending || viewer}
            onChange={(e) => save.mutate({ alerts: e.target.checked })} />
          {" "}email me when stale
        </label>
      </td>
    </tr>
    {/* a row of its own, no wider than the screen: the table scrolls
        sideways on a phone and would hide it */}
    {failed && (
      <tr><td colSpan={5}>
        <Note tone="bad" onDismiss={() => setFailed(null)}
              style={{ margin: 0, maxWidth: "calc(100vw - 4rem)" }}>
          {failed}</Note>
      </td></tr>)}
  </>);
}

function Collectors({ rows, viewer }:
                    { rows: ScriptHeartbeat[]; viewer: boolean }) {
  if (!rows.length) return null;
  return (
    <div className="card">
      <h2>Data collectors</h2>
      <p className="mut">Every script or import that pushed data into
        this instance, freshest first. A watched source goes stale after
        missing two expected intervals.</p>
      <table>
        <tbody>
          {rows.map((s) => <ScriptRow key={s.source} s={s} viewer={viewer} />)}
        </tbody>
      </table>
    </div>
  );
}

// A capital contribution or reimbursement booked for a charge that was
// later deleted, from before deletes took the movement along.
type UnlinkedMovement = { id: string; entity_id: string;
  entity_name: string | null; kind: string; amount: number;
  date: string | null };
type Unlinked = { movements: UnlinkedMovement[] };
// the business equity list's names for the two kinds
const KIND_LABEL: Record<string, string> = {
  contribution: "Capital contribution", reimbursement: "Reimbursement" };
const UNLINKED = ["doctor-unlinked"];

// `asPage`: the list is all a hosted Doctor has to show, so its heading
// becomes the page's own title instead of a card heading
function UnlinkedCapital({ viewer, asPage = false }:
                         { viewer: boolean; asPage?: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: UNLINKED,
    queryFn: () => req<Unlinked>("/api/doctor/unlinked-movements") });
  // one DELETE per click; a second click while it is in flight would
  // ask for a row that is already gone
  const [removing, setRemoving] = useState<string | null>(null);
  const remove = (m: UnlinkedMovement) => {
    setRemoving(m.id);
    req<{ ok: boolean }>(
      `/api/doctor/unlinked-movements/${encodeURIComponent(m.id)}`,
      { method: "DELETE" }).then(() => {
        removeFromList<Unlinked, UnlinkedMovement>(
          qc, UNLINKED, "movements", (r) => r.id === m.id);
        // the check row and the business's own capital figures moved
        qc.invalidateQueries({ queryKey: ["doctor"] });
        qc.invalidateQueries({ queryKey: ["equity", m.entity_id] });
        qc.invalidateQueries({ queryKey: ["entity", m.entity_id] });
        qc.invalidateQueries({ queryKey: ["balancesheet", m.entity_id] });
      }).catch((e) => toast(errText(e))).finally(() => setRemoving(null));
  };
  const rows = q.data?.movements ?? [];
  if (!rows.length) return null;
  return (<>
    {asPage && <h1>Unlinked capital</h1>}
    <div className="card">
      {!asPage && <h2 style={{ marginTop: 0 }}>Unlinked capital</h2>}
      <p className="mut">Recorded for a charge that was later deleted. Each
        still counts on its business&apos;s capital account.</p>
      <table>
        <tbody>
          {rows.map((m) => (
            <tr key={m.id}>
              <td className="mut" style={{ whiteSpace: "nowrap" }}>
                {mmdd(m.date)}</td>
              <td>{m.entity_name ?? "a business"}</td>
              <td className="mut">{KIND_LABEL[m.kind] ?? m.kind}</td>
              <td className="num">{money(m.amount, true)}</td>
              <td style={{ whiteSpace: "nowrap", width: "1%" }}>
                <button disabled={viewer || !!removing}
                  onClick={() => {
                    if (window.confirm("Remove this movement? It changes "
                                       + "the capital-account balance."))
                      remove(m);
                  }}>
                  {removing === m.id ? "removing…" : "Remove"}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  </>);
}

export default function Doctor({ embedded = false }:
                                    { embedded?: boolean } = {}) {
  // the page keeps itself current, like the wizard's sync step —
  // no manual re-run needed (the button stays for impatience)
  // the collector watch settings write through a script-token door, which
  // is the owner's — members and viewers alike see them disabled-in-place
  // (the values are still informative)
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  // Hosted never runs the checks: their query does not fire, let alone
  // poll. The polls themselves only run while this
  // component is mounted and the tab visible (react-query stops the
  // interval for a hidden tab) — Settings mounts it only while its System
  // section is open for exactly that reason.
  const relevant = !!me.data && !me.data.hosted;
  const q = useQuery({ queryKey: ["doctor"], queryFn: api.doctor,
                       enabled: relevant, refetchInterval: 10_000 });
  const scripts = useQuery({
    queryKey: ["doctor-scripts"], queryFn: api.doctorScripts,
    enabled: !!me.data && !(me.data.hosted && embedded),
    refetchInterval: 30_000 });
  const viewer = !isOwner(me);
  // the same cache entry the list reads, so a hosted page knows whether
  // the list is all it has — the Business page links here when it has rows
  const unlinked = useQuery({ queryKey: UNLINKED,
    queryFn: () => req<Unlinked>("/api/doctor/unlinked-movements"),
    enabled: !!me.data?.hosted && !embedded });
  // Hosted: instance health is the operator's job, so none of the checks
  // show. The household's own records do: its unlinked capital, and the
  // scripts that push into its ledger — a watch starts by itself, and this
  // is the only place to stop it or ask for the stale email.
  if (me.data?.hosted) {
    if (embedded || unlinked.isPending || scripts.isPending) return null;
    const moves = unlinked.data?.movements.length ?? 0;
    const rows = scripts.data?.scripts ?? [];
    if (moves > 0 && scripts.data !== undefined && rows.length === 0)
      return <UnlinkedCapital viewer={viewer} asPage />;
    // Only lists that ANSWERED empty send the page away: a failed read is
    // not "nothing of the household's here", so it says so in place.
    if (moves > 0 || rows.length > 0 || unlinked.data === undefined
        || scripts.data === undefined)
      return (<>
        <h1>System health</h1>
        {unlinked.data === undefined && (
          <FailedLine q={unlinked} what="the unlinked records" />)}
        <UnlinkedCapital viewer={viewer} />
        {scripts.data === undefined && (
          <FailedLine q={scripts} what="the data collectors" />)}
        <Collectors rows={rows} viewer={viewer} />
      </>);
    // With nothing of the household's to show, a hosted /doctor has no
    // page at all — the host runs the box, and a one-sentence "managed by
    // the host" was a dead end. Old links and bookmarks land on Settings.
    // a stored link here is the AI model's alert, which an owner fixes on
    // the AI card (the phone's hostedHealthLanding)
    return <Navigate to={viewer ? "/settings" : "/settings/advanced?card=ai"}
                     replace />;
  }

  if (q.isPending)
    return (<>
      {!embedded && <h1>System health</h1>}
      <div className="centered"><span className="mut">running checks…</span></div>
    </>);
  if (q.isLoadingError)
    return (<>
      {!embedded && <h1>System health</h1>}
      <FailedLine q={q} what="the health checks" />
    </>);

  const d = q.data;
  const sections: { title: string; rows: typeof d.checks }[] = [];
  for (const c of d.checks) {
    const s = sections.find((x) => x.title === (c.section || "Checks"));
    if (s) s.rows.push(c);
    else sections.push({ title: c.section || "Checks", rows: [c] });
  }
  const updated = q.dataUpdatedAt
    ? new Date(q.dataUpdatedAt).toLocaleTimeString() : null;
  return (
    <>
      <div style={{ display: "flex", alignItems: "baseline", gap: "1rem",
                    flexWrap: "wrap" }}>
        {!embedded &&
          <h1 style={{ marginBottom: 0 }}>System health</h1>}
        <span className="mut" style={{ fontSize: 13,
                                       opacity: q.isError ? 0.55 : undefined }}>
          {d.ok ? "all checks pass"
            : `${d.checks.filter((c) => !c.ok).length} check${
                d.checks.filter((c) => !c.ok).length === 1 ? "" : "s"
              } need${d.checks.filter((c) => !c.ok).length === 1
                ? "s" : ""} attention`}
          {updated && !q.isError && <> · auto-refreshes — checked {updated}</>}
          {q.isFetching && " ⟳"}
        </span>
      </div>
      {/* a poll that failed after the first answer: these results are
          from the last check that ran, not a claim that all is well now */}
      <StaleLine query={q} />

      {sections.map((s) => (
        <div className="card" key={s.title}>
          <h2 style={{ marginTop: 0 }}>{s.title}</h2>
          <table>
            <tbody>
              {s.rows.map((c) => (
                <tr key={c.name + c.detail.slice(0, 8)}>
                  <td style={{ whiteSpace: "nowrap", width: "1%" }}>
                    <span className={"pill " + (c.ok ? "g" : c.severity === "warn" ? "a" : "r")}>
                      {c.ok ? "ok" : c.severity === "warn" ? "warn" : "fail"}
                    </span>
                  </td>
                  <td style={{ whiteSpace: "nowrap" }}>{c.name}</td>
                  <td className="mut">{c.detail}
                    {/* live LLM work — determinate when the job
                        reports counts, indeterminate while busy */}
                    {c.progress != null ? (
                      <div className="rcpt-progress"
                           style={{ marginTop: ".3rem", maxWidth: "22rem" }}>
                        <span style={{ animation: "none", left: 0,
                                       width: `${c.progress}%` }} />
                      </div>
                    ) : c.busy ? (
                      <div className="rcpt-progress"
                           style={{ marginTop: ".3rem", maxWidth: "22rem" }}>
                        <span /></div>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}

      <UnlinkedCapital viewer={viewer} />

      <Collectors rows={scripts.data?.scripts ?? []} viewer={viewer} />

      <div className="card">
        <div style={{ display: "flex", gap: "1rem", alignItems: "center" }}>
          <button disabled={q.isFetching} onClick={() => q.refetch()}>
            {q.isFetching ? "checking…" : "Re-run now"}
          </button>
          <a href="/api/doctor/bundle" download="oikonome-system-health.json">
            Download the diagnostic bundle
          </a>
        </div>
        <p className="mut" style={{ marginBottom: 0 }}>The bundle is what bug
          reports ask for — check output and versions only, no tokens and no
          transaction contents. Hostnames, bank names and collector labels
          are not included.</p>
      </div>

    </>
  );
}
