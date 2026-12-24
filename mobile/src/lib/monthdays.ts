// A bill rule on several days of the month (the 15th and the last day:
// [15, -1]). The wire keeps saying MONTHLY:1 beside by_month_day, because
// clients already in the field send that back on every edit; the server keeps
// the days unless by_month_day names new ones. So the rule's picker value
// lives only here, in the forms, and cadenceFields turns a pick into what a
// save sends. Free of React so the mobile pure-logic suite can check this
// copy and the phone's are the same text.

/** The picker's value for "on the rule's several days". Never sent. */
export const TWICE_A_MONTH = "TWICE_MONTHLY:1";

export function onSeveralDays(days: number[] | null | undefined): days is number[] {
  return Array.isArray(days) && days.length >= 2;
}

/** "twice a month (15th and last day)": the server's phrasing. */
export function severalDaysWords(days: number[]): string {
  const word = (d: number) => {
    if (d < 0) return d === -1 ? "last day" : `${-d} days before month end`;
    const t = d % 100;
    const tail = t >= 11 && t <= 13 ? "th"
      : d % 10 === 1 ? "st" : d % 10 === 2 ? "nd" : d % 10 === 3 ? "rd" : "th";
    return `${d}${tail}`;
  };
  const words = [...days].sort((a, b) => (+(a < 0) - +(b < 0)) || a - b).map(word);
  const list = words.length <= 2 ? words.join(" and ")
    : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
  return `${days.length === 2 ? "twice" : `${days.length} times`} a month (${list})`;
}

/** Where a picker rests for this cadence and these days. */
export function cadencePick(cadence: string,
                            days: number[] | null | undefined): string {
  return onSeveralDays(days) ? TWICE_A_MONTH : cadence;
}

/** A picker's options with the rule's days first, when there are days to
 *  offer. There is none otherwise: a form cannot invent someone's paydays. */
export function withSeveralDays(list: [string, string][],
                                days: number[] | null | undefined
                                ): [string, string][] {
  return onSeveralDays(days)
    ? [[TWICE_A_MONTH, severalDaysWords(days)], ...list] : list;
}

/** The one of `days` a due date stands for: the day itself, or the one a
 *  short month cut to its last day. Undefined when it is none of them. */
export function dayDueOn(days: number[], due: string): number | undefined {
  const [y, m, d] = due.split("-").map(Number);
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return days.find((x) => (x > 0 ? Math.min(x, last) : last + 1 + x) === d);
}

/** The day an offer on several days keeps when it becomes a monthly one.
 *  `picked` is the form's due day, which opens on the date's own number: a
 *  day the person moved it to stands, and one left alone is the offer's day
 *  the date stands for ("the last day", not the 28th February cut it to). */
export function keptDay(days: number[] | null | undefined,
                        due: string | null | undefined,
                        picked: number | null | undefined): number {
  const opened = due ? parseInt(due.slice(8, 10), 10) || null : null;
  if (picked != null && picked !== opened) return picked;
  return (due ? dayDueOn(days ?? [], due) : undefined) ?? opened ?? 1;
}

/** The days a ledger fit gives a save. Its several days stand whatever the
 *  date field holds; its single day goes with the fit's own next date, so a
 *  date the person typed instead is their day. A monthly bill already due on
 *  that date (`held`, the bill as the form opened) keeps the day it has; a
 *  weekly or yearly one has no day of the month to keep. */
export function fitDaysFor(days: number[] | null | undefined,
                           fitDue: string | null | undefined,
                           due: string | null | undefined,
                           held?: { cadence: string; due: string }
                           ): number[] | null {
  const kept = !!held && held.due === due
    && (held.cadence === TWICE_A_MONTH || held.cadence.startsWith("MONTHLY:"));
  return days?.length && (onSeveralDays(days)
                          || (!!due && due === fitDue && !kept))
    ? days : null;
}

/** What a save sends for a pick. `had` is the rule the bill is on now, `days`
 *  the ones the picker's option stands for (the bill's, or a ledger fit's).
 *  Days travel only when the person changed them; leaving a several-day rule
 *  for plain monthly names the one day, which is the explicit ask the server
 *  needs to drop the other: the rule's day the due date stands for, never
 *  the date a short month cut it to. A fit's single day (fitDaysFor) goes
 *  beside its date for the same reason. */
export function cadenceFields(pick: string,
                              had: number[] | null | undefined,
                              days: number[] | null | undefined,
                              due: string | null | undefined
                              ): { cadence: string; by_month_day?: number[] } {
  if (pick === TWICE_A_MONTH) {
    return onSeveralDays(days) && JSON.stringify(days) !== JSON.stringify(had ?? null)
      ? { cadence: "MONTHLY:1", by_month_day: days }
      : { cadence: "MONTHLY:1" };
  }
  if (pick.startsWith("MONTHLY:") && days?.length === 1) {
    return { cadence: pick, by_month_day: days };
  }
  if (pick === "MONTHLY:1" && onSeveralDays(had)) {
    return { cadence: pick, by_month_day: [due
      ? dayDueOn(had, due) ?? (parseInt(due.slice(8, 10), 10) || 1)
      : had[0]] };
  }
  return { cadence: pick };
}

/** The amount, cadence, occurrence cap and Today pin as an edit form
 *  holds them: `cadence` is the picker's value, `days` the ones its
 *  several-days option stands for. */
export interface BillTerms {
  amount: string; cadence: string; days: number[] | null | undefined;
  cap: string; pinned: boolean;
}

/** What an edit sends of a bill's terms: only what the person changed from
 *  `was`, the values the form opened with. The form may have opened a while
 *  ago, so a value nobody touched can be older than the stored one (another
 *  person's edit, the nightly amount update) and sending it would put the
 *  old one back. The server keeps whatever is left out — but a released
 *  server the phone may be talking to keeps an interval only up to 240 and
 *  saves a longer one (every 365 days) as monthly, so that one is sent. */
export function changedTerms(was: BillTerms, now: BillTerms,
                             due: string | null | undefined
                             ): { amount?: string; cadence?: string;
                                  by_month_day?: number[]; cap?: string | null;
                                  show_today?: boolean } {
  const cad = cadenceFields(now.cadence, was.days, now.days, due);
  const long = Number(now.cadence.split(":")[1]) > 240;
  return {
    ...(now.amount !== was.amount ? { amount: now.amount } : {}),
    ...(now.cadence !== was.cadence || cad.by_month_day || long ? cad : {}),
    // an envelope's amount is its pool: it has no occurrence cap
    ...(now.cap !== was.cap && now.cadence !== "ENVELOPE:1"
      ? { cap: now.cap === "" ? null : now.cap } : {}),
    ...(now.pinned !== was.pinned ? { show_today: now.pinned } : {}),
  };
}
