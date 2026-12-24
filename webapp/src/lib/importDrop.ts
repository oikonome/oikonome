// One drop on the Import page: the files it brought, the plan the plan
// door made of them, and the rows already handed to the tax reader. Every
// async answer and every press names the drop it belongs to and acts only
// while that drop is still the latest one, so a replaced folder's late
// answer can neither take the screen nor send its files anywhere
// (specs/tax-documents.md, "A photo in a folder").
//
// The web page (webapp/src/lib/importDrop.ts) and the phone screen
// (mobile/src/lib/importDrop.ts) carry the same file, byte for byte.
// Self-contained on purpose: the server suite runs it under plain node.

// A photo never goes by its name, and its bytes never go to the plan door:
// the same extensions the server lists as a photo row.
export const PHOTO_NAME_RE = /\.(jpe?g|png|webp|gif|heic)$/i;
// the server's words for a photo row (web/bulk_import.PHOTO_NOTE)
export const PHOTO_NOTE = "a photo — not imported, and not read unless you ask";

type Named = { name: string };
export type PlanRow = { index: number; name: string; kind: string;
                        action: string };
export type Plan<R extends PlanRow = PlanRow> = { token: string; files: R[];
                                                  restore_door?: string | null };

export type Drop<F extends Named> = {
  id: number;
  // sent to the plan door; the plan's rows index into these
  uploaded: F[];
  // never sent for the plan: each is its own row, read only on a press
  photos: F[];
  // a tax or income document by its name: straight to the tax card
  nameTax: F[];
};

export type Planned<P extends Plan> = {
  dropId: number;
  // null while the plan door has not answered, or when the drop held
  // nothing to send it (photos alone)
  plan: P | null;
  // the rows already handed to the tax card: "f<index>" for a plan row,
  // "p<i>" for the drop's i-th photo
  read: ReadonlySet<string>;
  // Import was pressed and the server has not answered: the plan it sent
  // is frozen into the job, so no row may change under it (a row read as a
  // tax document now would still be imported)
  submitting?: boolean;
};

let seq = 0;
// A fresh id for a drop or a hand-off: never repeats while the page lives.
export const nextId = () => ++seq;

export function routeDrop<F extends Named>(id: number, files: F[],
                                           isTaxByName: (f: F) => boolean): Drop<F> {
  const photos = files.filter((f) => PHOTO_NAME_RE.test(f.name));
  const rest = files.filter((f) => !PHOTO_NAME_RE.test(f.name));
  return { id, photos, nameTax: rest.filter(isTaxByName),
           uploaded: rest.filter((f) => !isTaxByName(f)) };
}

// What a drop starts as: the rows it can show before any answer, and the
// files to send the plan door (null: send nothing).
export function startDrop<F extends Named, P extends Plan>(drop: Drop<F> | null):
    { planned: Planned<P> | null; analyze: F[] | null } {
  if (!drop) return { planned: null, analyze: null };
  return {
    planned: drop.photos.length
      ? { dropId: drop.id, plan: null, read: new Set() } : null,
    analyze: drop.uploaded.length ? drop.uploaded : null,
  };
}

export const photoRows = <F extends Named>(drop: Drop<F> | null) =>
  (drop?.photos ?? []).map((f, i) => ({ key: `p${i}`, name: f.name,
                                        kind: "photo", note: PHOTO_NOTE }));

export const planKey = (index: number) => `f${index}`;

// A plan row the tax reader may be offered: every PDF, and a photo the
// plan door listed itself (an older app's drop, or one this client did
// not recognise by name).
export const readable = (r: { name: string; kind: string }) =>
  r.kind === "photo" || /\.pdf$/i.test(r.name);

// The plan door answered for `drop`. An answer for any drop but the latest
// changes nothing; the latest drop's answer keeps the presses already made
// on its photo rows.
export function analyzeSucceeded<F extends Named, P extends Plan>(
    planned: Planned<P> | null, latest: number, drop: Drop<F>,
    plan: P): Planned<P> | null {
  if (drop.id !== latest) return planned;
  return { dropId: drop.id, plan,
           read: planned?.dropId === drop.id ? planned.read : new Set() };
}

// Whether a failure of `drop`'s analysis is said at all: only the latest's.
export const analyzeFailed = <F extends Named>(drop: Drop<F>, latest: number) =>
  drop.id === latest;

// A batch that is one export ZIP and nothing else goes to the restore door
// whatever its size. A photo beside it keeps the plan on screen, so the ZIP
// is offered "restore it on its own" there, as with any other file.
export function restoreAlone<F extends Named, P extends Plan>(
    drop: Drop<F>, plan: P, isRestoreRow: (r: P["files"][number]) => boolean,
): F | null {
  if (drop.photos.length || plan.files.length !== 1) return null;
  const f = drop.uploaded[plan.files[0].index];
  return f && (!!plan.restore_door || isRestoreRow(plan.files[0])) ? f : null;
}

// "Read as tax document" pressed on row `key` of the drop `rowDropId` the
// row was drawn for. It hands one file on, once, and only while that drop
// is the latest; a plan row it hands on becomes a skip, so the run does
// not also import it.
export function pressRead<F extends Named, P extends Plan>(
    planned: Planned<P> | null, latest: number, rowDropId: number,
    drop: Drop<F> | null, key: string,
): { planned: Planned<P> | null; file: F | null } {
  const none = { planned, file: null };
  if (!planned || planned.submitting || !drop || planned.dropId !== latest
      || rowDropId !== latest || drop.id !== latest || planned.read.has(key))
    return none;
  const read = new Set(planned.read).add(key);
  if (key.startsWith("p")) {
    const file = drop.photos[Number(key.slice(1))];
    return file ? { planned: { ...planned, read }, file } : none;
  }
  const i = Number(key.slice(1));
  const row = planned.plan?.files.find((r) => r.index === i);
  const file = drop.uploaded[i];
  if (!row || !file || !readable(row)) return none;
  return {
    planned: { ...planned, read, plan: { ...planned.plan!,
      files: planned.plan!.files.map((r) => (r.index === i
        ? { ...r, action: "skip" } : r)) } },
    file,
  };
}

// A person's change to one plan row of drop `dropId`. A row already handed
// to the tax reader, or a photo, is never ticked back into the import.
export function patchRow<P extends Plan>(planned: Planned<P> | null,
    dropId: number, index: number,
    patch: Partial<P["files"][number]>): Planned<P> | null {
  if (!planned?.plan || planned.submitting || planned.dropId !== dropId)
    return planned;
  const row = planned.plan.files.find((r) => r.index === index);
  if (!row) return planned;
  if (patch.action === "import"
      && (planned.read.has(planKey(index)) || row.kind === "photo"))
    return planned;
  return { ...planned, plan: { ...planned.plan,
    files: planned.plan.files.map((r) => (r.index === index
      ? { ...r, ...patch } : r)) } };
}

export type RunCapture<F, P extends Plan> = { dropId: number; token: string;
                                             files: P["files"]; uploaded: F[] };

// What Import sends, taken at the press: the latest drop's whole plan
// (skips included — the run takes every row back) and the files its rows
// index into. Null when the plan on screen is not the latest drop's.
export function runCapture<F extends Named, P extends Plan>(
    planned: Planned<P> | null, latest: number, drop: Drop<F> | null,
): RunCapture<F, P> | null {
  if (!planned?.plan || planned.submitting || !drop
      || planned.dropId !== latest || drop.id !== latest) return null;
  return { dropId: drop.id, token: planned.plan.token,
           files: planned.plan.files, uploaded: drop.uploaded };
}

// Import pressed for `cap`'s drop: its rows hold still until the answer.
export const runStarted = <P extends Plan>(planned: Planned<P> | null,
                                           cap: { dropId: number }) =>
  planned?.dropId === cap.dropId ? { ...planned, submitting: true } : planned;

// The run was refused: its rows can be changed again.
export const runFailed = <P extends Plan>(planned: Planned<P> | null,
                                          cap: { dropId: number }) =>
  planned?.dropId === cap.dropId ? { ...planned, submitting: false } : planned;

// The run started: its plan leaves the screen, unless a newer drop's is
// there by now.
export const runSettled = <P extends Plan>(planned: Planned<P> | null,
                                           cap: { dropId: number }) =>
  planned?.dropId === cap.dropId ? null : planned;

// Files handed to the tax card, each under an id of its own, so two cards
// for files of one name and size never share a key.
export const handOffs = <F,>(files: F[]) =>
  files.map((file) => ({ id: nextId(), file }));
