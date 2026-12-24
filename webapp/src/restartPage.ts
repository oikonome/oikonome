// The page a signed-in reader sees while the server restarts: the time
// it should be back, the operator's words, and a short read to pass the
// minute. The phone app keeps a copy
// (mobile/src/lib/restart-page.ts): change both together.

// How long the restart page expects the server to be away, counted from
// the broadcast deadline. A guess shown to the reader, never a timeout:
// the page waits for the server however long it takes.
export const RESTART_EXPECTED_S = 60;

// A broadcast's text is one line for the countdown bar, then, after a
// blank line, the paragraphs the restart page shows. A plain one-line
// broadcast (one typed in the admin console, say) has no paragraphs, and
// the page says something general instead.
export function splitBroadcast(message: string): { head: string; body: string[] } {
  const parts = (message || "").split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean);
  return { head: parts[0] ?? "", body: parts.slice(1) };
}

// "Back in about 0:58" while the expected minute runs, then "Almost done…"
// until the server answers.
export function backInLabel(secondsLeft: number): string {
  if (secondsLeft <= 0) return "Almost done…";
  const s = Math.ceil(secondsLeft);
  return `Back in about ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

// The pop-up a signed-in reader gets during the minute before a restart:
// the broadcast's first line as the title, its first paragraph (the
// reason) as the message, and a teaser for the read the restart page brings.
export const RESTART_TEASER = "While it restarts, we'll have a fun fact ready for you to read.";

export function warnPopupText(head: string, body: string[]): { title: string; message: string } {
  return {
    title: head || "Oikonome is restarting",
    message: body[0] ?? "Routine maintenance on the server.",
  };
}

// The shortest countdown the pop-up's bar is drawn for. The bar fills
// over it, or over a longer countdown (the console's reboot gives
// a minute) when the reader saw more than 30 seconds of one.
export const RESTART_WARN_S = 30;

export function warnProgress(secondsLeft: number, total = RESTART_WARN_S): number {
  return Math.min(100, Math.max(0, 100 * (total - secondsLeft) / total));
}

// How long past its deadline a notice still means anything. The server
// stops sending it then, and a copy saved on a phone is as old.
export const RESTART_OVER_S = 300;
// The longest the page stays for a server that went down while this reader
// watched and has not answered since.
export const RESTART_GIVE_UP_S = 1800;
// How long the page covers an app whose server still answers: the moment
// between the end of the countdown and the server going down. Past it the
// restart was called off or has not reached this server, and the app is
// usable meanwhile.
export const RESTART_GOING_DOWN_S = 45;

// What a reader sees of a restart notice: the pop-up while it counts down
// ("warn"), the full-screen page while the server is away ("page"), or
// nothing. The notice alone never decides it, because not everything that
// restarts the server takes the notice down again: `failing` is whether
// /me is failing now, `seen` whether this client has watched the server go
// away for this restart ("out") or also return from it ("back").
export function restartPhase(deadline: string | null | undefined, now: number, failing: boolean,
                             seen: "out" | "back" | null): "none" | "warn" | "page" {
  const past = deadline ? (now - new Date(deadline).getTime()) / 1000 : NaN;
  if (Number.isNaN(past)) return "none";
  if (past < 0) return "warn";
  if (failing) return past <= (seen === "out" ? RESTART_GIVE_UP_S : RESTART_OVER_S) ? "page" : "none";
  return seen !== "back" && past < RESTART_GOING_DOWN_S ? "page" : "none";
}

// How many asks in a row must fail before a reader who is back from this
// restart is taken to have lost the server again. The notice can stand for
// minutes after the return, and one dropped request in that time is not a
// second restart: it must not cover the app, nor refresh it on the next
// answer. Before the return, the first failure is the server going down.
export const RESTART_BACK_FAILS = 3;

export function restartFailing(failsInARow: number, seen: "out" | "back" | null): boolean {
  return failsInARow >= (seen === "back" ? RESTART_BACK_FAILS : 1);
}

// How often to ask /me. While a restart is near or under way, every 3
// seconds, so readers get back in at once. Otherwise every 15 seconds, so
// a 30-second countdown is seen for most of its length.
export function mePollMs(deadline: string | null | undefined, now = Date.now()): number {
  const past = deadline ? (now - new Date(deadline).getTime()) / 1000 : NaN;
  return past <= 120 ? 3_000 : 15_000;
}
