// The household's two tax roles as dated timelines (specs/person-attribution.md,
// "The two tax roles"): one row per role, a line per period, and every
// change the one operation the server knows. Each change is checked first
// (a dry run), then saved with the same version. Every value posted is
// copied from the role_timeline lines shown or typed as a date; the
// server decides everything else, and its refusals are shown as they are.
// The phone twin is RoleRows in mobile/src/app/settings.tsx.
import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api, errText, type People, type RoleChange, type RolePeriod }
  from "../api/client";
import Note from "./Note";

type Role = "primary" | "spouse";
const ROLES: Role[] = ["primary", "spouse"];
const LABEL: Record<Role, string> = { primary: "Primary earner", spouse: "Spouse" };

/** An ISO day as the role lines print it: MM/DD/YYYY. */
export function roleDay(iso: string): string {
  const [y, m, d] = iso.split("-");
  return `${m}/${d}/${y}`;
}

/** A role's lines: the server's, or (an older server) today's holder. */
function linesOf(data: People, role: Role): RolePeriod[] {
  const got = data.role_timeline?.[role];
  if (got) return got;
  const m = data.roles[role] ?? null;
  return m ? [{ from: "start", member: m, archived: false }] : [];
}

type Open =
  | { kind: "pick"; role: Role; from: string | null }
  | { kind: "move"; role: Role }
  | { kind: "date"; role: Role; from: string }
  | { kind: "swap" };

export default function RoleRows({ data, edit, onSaved }: {
  data: People;
  edit: boolean;
  onSaved: (r: People) => void;
}) {
  const [open, setOpen] = useState<Open | null>(null);
  const [member, setMember] = useState("");
  const [date, setDate] = useState("");
  const [swapFrom, setSwapFrom] = useState<"start" | "date">("start");
  const [pending, setPending] = useState<{ body: RoleChange; what: string;
                                              moves?: string | null } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const names = new Map(data.people.map((p) => [p.id, p.name]));
  const live = data.people.filter((p) => !p.archived);
  const seen = (role: Role) => data.role_version?.[role] ?? "none";
  const who = (ln: RolePeriod, first: boolean) =>
    ln.member === null ? (first && ln.from === "start" ? "Not set" : "No one")
      : `${names.get(ln.member) ?? "Someone"}${ln.archived ? " (archived)" : ""}`;
  const since = (from: string) =>
    from === "start" ? "from the start" : `from ${roleDay(from)}`;

  const check = useMutation({
    mutationFn: (v: { body: RoleChange; what: string }) =>
      // the dry run says in words how much pay the change would move
      api.peopleRoleChange({ ...v.body, dry_run: true })
        .then((r) => ({ ...v, moves: r.would_move_text })),
    onSuccess: (v) => { setErr(null); setPending(v); },
    onError: (e) => { setPending(null); setErr(errText(e)); } });
  const save = useMutation({
    mutationFn: (body: RoleChange) => api.peopleRoleChange(body),
    onSuccess: (r) => {
      setErr(null); setPending(null); setOpen(null); onSaved(r);
    },
    onError: (e) => { setPending(null); setErr(errText(e)); } });
  const busy = check.isPending || save.isPending;
  const ask = (body: RoleChange, what: string) => check.mutate({ body, what });
  const close = () => { setOpen(null); setPending(null); };
  const begin = (o: Open, m = "") => {
    setOpen(o); setMember(m); setDate(""); setPending(null); setErr(null);
  };
  const memberName = (id: string) => (id ? names.get(id) ?? "someone" : "no one");

  const picker = (label: string) => (
    <select aria-label={label} value={member} disabled={busy}
      onChange={(e) => setMember(e.target.value)}>
      <option value="">— no one —</option>
      {live.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
    </select>);
  const dateBox = (label: string) => (
    <input type="date" aria-label={label} value={date} disabled={busy}
      onChange={(e) => setDate(e.target.value)} />);
  const checkButton = (onClick: () => void, ready = true) => (
    <button type="button" disabled={busy || !ready} onClick={onClick}>Check</button>);

  const today = (role: Role) => data.roles[role] ?? null;
  const archivedIds = new Set(data.people.filter((p) => p.archived).map((p) => p.id));
  const canSwap = ROLES.every((r) => today(r) !== null && !archivedIds.has(today(r)!));

  return (
    <div style={{ marginTop: ".8rem", fontSize: 13 }}>
      {ROLES.map((role) => {
        const lines = linesOf(data, role);
        return (
          <div key={role} style={{ marginBottom: ".6rem" }}>
            <strong>{LABEL[role]}</strong>
            {lines.length === 0 && (
              <div>— no one —
                {edit && (<>{" · "}
                  <button className="link" disabled={busy}
                    onClick={() => begin({ kind: "pick", role, from: null })}>Set…</button>
                </>)}
              </div>)}
            {lines.map((ln, i) => {
              const first = i === 0;
              const next = lines[i + 1];
              const giveBack = first && ln.from === "start" && ln.member === null
                && next?.member && next.archived;
              const pickHere = open?.kind === "pick" && open.role === role
                && open.from === ln.from;
              const dateHere = open?.kind === "date" && open.role === role
                && open.from === ln.from;
              return (
                <div key={ln.from}>
                  {who(ln, first)} — {since(ln.from)}
                  {edit && (<>
                    {" · "}
                    {giveBack ? (
                      <button className="link" disabled={busy}
                        onClick={() => ask(
                          { role, from: "start", member: next!.member, seen: seen(role) },
                          `${LABEL[role]}: ${memberName(next!.member!)} from the start`)}>
                        Give {names.get(next!.member!) ?? "them"} every day from the start</button>
                    ) : (
                      <button className="link" disabled={busy}
                        onClick={() => begin({ kind: "pick", role, from: ln.from },
                                             ln.member && !ln.archived ? ln.member : "")}>
                        Change…</button>)}
                    {ln.from !== "start" && (<>
                      {" · "}
                      <button className="link" disabled={busy}
                        onClick={() => ask(
                          { role, from: ln.from, member: lines[i - 1]?.member ?? null,
                            seen: seen(role) },
                          `${LABEL[role]}: the move on ${roleDay(ln.from)} removed`)}>
                        Remove this move</button>
                      {" · "}
                      <button className="link" disabled={busy}
                        onClick={() => begin({ kind: "date", role, from: ln.from })}>
                        Change date…</button>
                    </>)}
                  </>)}
                  {pickHere && (
                    <div>
                      {picker(`${LABEL[role]} ${since(ln.from)}`)}{" "}
                      {checkButton(() => ask(
                        { role, from: ln.from, member: member || null, seen: seen(role) },
                        `${LABEL[role]}: ${memberName(member)} ${since(ln.from)}`))}
                      {" "}<button type="button" onClick={close}>Cancel</button>
                    </div>)}
                  {dateHere && (
                    <div>
                      {dateBox(`New date for the move on ${roleDay(ln.from)}`)}{" "}
                      {checkButton(() => ask(
                        { role, from: ln.from, to: date, seen: seen(role) },
                        `${LABEL[role]}: the move on ${roleDay(ln.from)} starts on ${roleDay(date)}`),
                        !!date)}
                      {" "}<button type="button" onClick={close}>Cancel</button>
                    </div>)}
                </div>);
            })}
            {open?.kind === "pick" && open.role === role && open.from === null && (
              <div>
                {picker(LABEL[role])}{" "}
                {checkButton(() => ask(
                  { role, member: member || null, seen: seen(role) },
                  `${LABEL[role]}: ${memberName(member)}`))}
                {" "}<button type="button" onClick={close}>Cancel</button>
              </div>)}
            {edit && (open?.kind === "move" && open.role === role ? (
              <div>
                From {dateBox(`${LABEL[role]} from a date`)}{" "}
                {picker(`${LABEL[role]} from that date`)}{" "}
                {checkButton(() => ask(
                  { role, from: date, member: member || null, seen: seen(role) },
                  `${LABEL[role]}: ${memberName(member)} from ${roleDay(date)}`), !!date)}
                {" "}<button type="button" onClick={close}>Cancel</button>
              </div>
            ) : (
              <div>
                <button className="link" disabled={busy}
                  onClick={() => begin({ kind: "move", role })}>Move from a date…</button>
              </div>))}
          </div>);
      })}
      {edit && canSwap && (open?.kind === "swap" ? (
        <div>
          <label><input type="radio" name="swap-from" checked={swapFrom === "start"}
            onChange={() => setSwapFrom("start")} /> From the start</label>{" "}
          <label><input type="radio" name="swap-from" checked={swapFrom === "date"}
            onChange={() => setSwapFrom("date")} /> From a date</label>{" "}
          {swapFrom === "date" && dateBox("Swap from this date")}{" "}
          {checkButton(() => ask(
            { swap_from: swapFrom === "start" ? "start" : date,
              seen_primary: seen("primary"), seen_spouse: seen("spouse") },
            swapFrom === "start" ? "Primary and spouse swapped from the start"
              : `Primary and spouse swapped from ${roleDay(date)}`),
            swapFrom === "start" || !!date)}
          {" "}<button type="button" onClick={close}>Cancel</button>
        </div>
      ) : (
        <button className="link" disabled={busy}
          onClick={() => begin({ kind: "swap" })}>Swap primary and spouse…</button>))}
      {pending && (
        <Note tone="info" style={{ marginTop: ".4rem" }}>
          {pending.what}.{pending.moves ? ` ${pending.moves}` : ""}{" "}
          <button type="button" disabled={busy}
            onClick={() => save.mutate(pending.body)}>Save</button>{" "}
          <button type="button" onClick={() => setPending(null)}>Cancel</button>
        </Note>)}
      {err && <Note tone="bad" style={{ marginTop: ".4rem" }}>{err}</Note>}
    </div>);
}
