// The retirement walkthrough's answer bounds, free of React so the mobile
// pure-logic suite checks this copy and the phone's (mobile/src/lib/pure.ts)
// against the server's table.

import { numberDraft, percentDraft } from "./bizmath.ts";
import { parseMoneyDraft } from "./moneymath.ts";

/** The range the server holds each walkthrough answer to (the settings
 *  save refuses anything outside it, and the projection clamps age at
 *  the same top), as [lowest, highest]. The checks and the boxes' hints
 *  read it, and the pure-logic suite compares it with the server's table,
 *  so a bound cannot drift on one side. Nothing is clamped against it. */
export const RET_WIZARD_BOUNDS: Record<string, [number, number]> = {
  age: [18, 90],
  end: [19, 110],
  spend: [0, 100_000_000],
  employer_mo: [0, 10_000_000],
  roth_mo: [0, 10_000_000],
  taxable_mo: [0, 10_000_000],
  ret: [-20, 30],
  infl: [-20, 30],
  ssage: [62, 70],
};

export type RetWizardStep = "age" | "spend" | "saving" | "assumptions" | "done";
export type RetWizardKey = "age" | "spend" | "employer_mo" | "roth_mo"
  | "taxable_mo" | "ret" | "infl" | "end" | "ssage";

/** the answers each question owns, in the order it asks them */
const RET_STEP_ANSWERS: Record<RetWizardStep, readonly RetWizardKey[]> = {
  age: ["age"], spend: ["spend"],
  saving: ["employer_mo", "roth_mo", "taxable_mo"],
  assumptions: ["ret", "infl", "end", "ssage"], done: [],
};
const RET_MONEY = new Set<RetWizardKey>(["spend", "employer_mo", "roth_mo",
                                         "taxable_mo"]);

// ---- the retirement boxes, read and checked: the walkthrough's and the
// what-if panel's. The phone and the web carry the same text.

/** Every box: the walkthrough's answers and the panel's three more. */
export type RetBox = RetWizardKey | "cash" | "stockpct" | "resume";

/** The boxes that take a percent; the rest that are not money are ages. */
const RET_PERCENT = new Set<RetBox>(["ret", "infl", "cash", "stockpct"]);
/** The boxes the projection takes whole numbers in. */
const RET_WHOLE = new Set<RetBox>(["age", "end", "ssage", "stockpct",
                                   "resume"]);

/** What the projection holds the panel's own boxes to. */
const RET_PANEL_BOUNDS: Record<string, [number, number]> = {
  cash: RET_WIZARD_BOUNDS.ret, stockpct: [0, 100], resume: [1, 110],
};

/** Each box as the server's refusal names it. */
const RET_LABELS: Record<RetBox, string> = {
  age: "Current age", end: "Plan to age", spend: "Target spend $/year",
  employer_mo: "Employer retirement $/mo", roth_mo: "Roth retirement $/mo",
  taxable_mo: "Taxable saving $/mo", ret: "Expected return",
  infl: "Inflation", ssage: "Social Security claim age",
  cash: "Cash yield", stockpct: "Stock share", resume: "Resume saving at",
};

/** One box as a number: null when blank, undefined when the text cannot
 *  be read. */
function retAnswer(k: RetBox, text: string): number | null | undefined {
  if (RET_PERCENT.has(k)) return percentDraft(text);
  if (!RET_MONEY.has(k as RetWizardKey)) return numberDraft(text);
  if (text.replace(/[$\s]/g, "") === "") return null;
  return parseMoneyDraft(text) ?? undefined;
}

/** What is wrong with one box's text, in words; null when it is blank or
 *  a number the server takes. */
function retBoxProblem(k: RetBox, text: string): string | null {
  const n = retAnswer(k, text);
  if (n === null) return null;
  const money = RET_MONEY.has(k as RetWizardKey);
  if (n === undefined) {
    if (k === "ret") return "Enter the return as a percent, like 6.5.";
    if (k === "infl") return "Enter inflation as a percent, like 2.5.";
    if (k === "cash") return "Enter the cash yield as a percent, like 3.5.";
    if (k === "stockpct") return "Enter the stock share as a percent, like 80.";
    if (money) return "Enter an amount, like 500.";
    return k === "ssage" ? "Enter the claim age as a number, like 67."
      : "Enter the age as a number, like 65.";
  }
  const [lo, hi] = RET_WIZARD_BOUNDS[k] ?? RET_PANEL_BOUNDS[k];
  const whole = RET_WHOLE.has(k);
  if (n >= lo && n <= hi && (!whole || Number.isInteger(n))) return null;
  const say = (v: number) => (money ? "$" : "")
    + v.toLocaleString("en-US").replace("-", "\u2212")
    + (RET_PERCENT.has(k) ? "%" : "");
  return whole
    ? `${RET_LABELS[k]} must be a whole number from ${say(lo)} to ${say(hi)}.`
    : `${RET_LABELS[k]} must be between ${say(lo)} and ${say(hi)}.`;
}

/** Why a step cannot be saved yet, in words; null when every box on it is
 *  blank or a number the server takes. The step waits on it: moving on
 *  would leave an answer on screen that was never saved, or hand the
 *  projection one it would hold to its limits unsaid. */
export function retWizardProblem(
  step: RetWizardStep, draft: Partial<Record<RetWizardKey, string>>,
): string | null {
  for (const k of RET_STEP_ANSWERS[step]) {
    const problem = retBoxProblem(k, draft[k] ?? "");
    if (problem) return problem;
  }
  return null;
}

/** The first of the what-if panel's boxes the projection would not run on
 *  as typed, and why; null when it runs on every one. The server holds a
 *  what-if to its limits without a word, so an answer past one would be
 *  computed on a figure the box does not show. */
export function retWhatIfProblem(
  fields: Record<string, string>,
): { key: RetBox; text: string } | null {
  for (const k of Object.keys(RET_LABELS) as RetBox[]) {
    const text = retBoxProblem(k, fields[k] ?? "");
    if (text) return { key: k, text };
  }
  // a spend of 0 is read as none, and the plan runs past today's age
  if (retAnswer("spend", fields.spend ?? "") === 0)
    return { key: "spend", text: "Enter a spend above $0, or leave it blank." };
  const age = retAnswer("age", fields.age ?? "");
  const end = retAnswer("end", fields.end ?? "");
  if (age != null && end != null && end <= age)
    return { key: "end", text: `Plan to age must be above ${age}.` };
  return null;
}

// ---- end of the shared checks

/** One step's save: its mark and EVERY box on it, as the person's answers
 *  (walking the wizard is answering it; each box shows what the projection
 *  would use, so leaving it as it is confirms it). A cleared box is the
 *  server's default, so it clears the saved answer (null); text that cannot
 *  be read is left out, so the earlier answer stands (retWizardProblem
 *  stops the step before that). `ret_answers_v: 2`
 *  marks the answers as typed into this walkthrough, so the projection may
 *  read them; it, the claim age and the Roth saving ride BESIDE
 *  `ret_wizard_answers`, as top-level fields an older server ignores (it
 *  refuses a whole save over an answer key it does not know). */
export function retWizardStepBody(
  step: RetWizardStep, draft: Partial<Record<RetWizardKey, string>>,
): Record<string, unknown> {
  const answers: Record<string, number | null> = {};
  let ssage: number | null | undefined;
  let roth: number | null | undefined;
  for (const k of RET_STEP_ANSWERS[step]) {
    const v = retAnswer(k, draft[k] ?? "");
    if (v === undefined) continue;
    if (k === "ssage") ssage = v;
    // a draft with no Roth box (a phone on an older server) leaves the
    // stored Roth answer alone; a blank Roth box is an answered $0, so
    // "answered nothing" and "never asked" stay apart
    else if (k === "roth_mo") { if (draft[k] !== undefined) roth = v ?? 0; }
    else answers[k] = v;
  }
  const out: Record<string, unknown> = { ret_wizard_steps: { [step]: "done" } };
  if (Object.keys(answers).length || ssage !== undefined
      || roth !== undefined) {
    out.ret_answers_v = 2;
    if (Object.keys(answers).length) out.ret_wizard_answers = answers;
    if (ssage !== undefined) out.ret_wizard_ssage = ssage;
    if (roth !== undefined) out.ret_wizard_roth_mo = roth;
  }
  return out;
}
