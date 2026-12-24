// Where every setting lives, in one table both clients read.
//
// Settings is a list of screens; each screen holds cards; every control has
// exactly one card. This file names them once: the list each client draws,
// the search over it, the links that open a screen at a card, the words a
// few things are called everywhere, and the sentences a risky action asks
// before it acts. The web keeps a byte-identical copy
// (webapp/src/settingsIndex.ts and mobile/src/lib/settings-index.ts); the
// phone's logic tests hold the two files equal, so a card renamed on one
// client is renamed on the other or the suite fails.
//
// Pure: no imports, so plain node can run every rule here.

export type Role = "owner" | "member" | "viewer";

/** What kind of instance is asking: an operator's hosted one or a
 *  household's own server, the shared demonstration login, and whether an
 *  add-on supplies an account section. */
export type Where = { hosted: boolean; demo?: boolean; addon?: boolean;
  /** what the plan or the operator switched off (/api/me `features`); a
   *  card that needs one is not this person's when it is false */
  features?: { plaid_recurring?: boolean; enrich?: boolean } | null };

export type Client = "phone" | "web";

export type ScreenId = "security" | "email" | "household" | "banks"
  | "display" | "advanced" | "billing";

export type Screen = {
  /** the web section id (`/settings/<id>`), kept stable for deep links */
  id: ScreenId;
  label: string;
  /** one line under the screen's title, when the name needs it */
  helper?: string;
  roles: readonly Role[];
  /** only when an add-on supplies the section */
  addon?: true;
  /** the phone's route for the screen */
  route: string;
};

const ALL: readonly Role[] = ["owner", "member", "viewer"];
const EDITORS: readonly Role[] = ["owner", "member"];
const OWNER: readonly Role[] = ["owner"];

/** The Settings list, in order. A destructive control is never the thing
 *  a person lands next to, so the account's own screen opens the list and
 *  its exits sit at the bottom of that screen. */
export const SCREENS: readonly Screen[] = [
  { id: "security", label: "Your account", roles: ALL, route: "/security" },
  { id: "email", label: "Notifications", roles: ALL, route: "/notifications" },
  { id: "household", label: "Household", roles: EDITORS,
    route: "/settings-household" },
  { id: "banks", label: "Banks & data", roles: OWNER,
    route: "/settings-banks" },
  { id: "display", label: "App & display", roles: ALL,
    route: "/settings-display" },
  { id: "advanced", label: "Advanced", roles: OWNER,
    helper: "For connecting other programs and running your own server.",
    route: "/settings-advanced" },
  { id: "billing", label: "Subscription", roles: OWNER, addon: true,
    route: "/settings-subscription" },
];

export type Entry = {
  screen: ScreenId;
  /** the card's id: the anchor a link or a search result opens */
  card: string;
  label: string;
  /** what else a person might type to find it */
  words: string;
  roles: readonly Role[];
  /** true: an operator's hosted instance only; false: a household's own
   *  server only; absent: both */
  hosted?: boolean;
  /** false: not shown to the shared demonstration login */
  demo?: false;
  /** drawn by one client only (a phone's own locks, a web-only list) */
  on?: Client;
  /** drawn only while this feature is not switched off */
  feature?: "plaid_recurring" | "enrich";
  /** the phone opens this card as a screen of its own */
  sub?: string;
};

/** Every card, grouped by screen in the order the screen draws them. */
export const ENTRIES: readonly Entry[] = [
  // ---- Your account
  { screen: "security", card: "email", label: "Email address", roles: ALL,
    words: "change email address username login sign-in" },
  { screen: "security", card: "password", label: "Password", roles: ALL,
    words: "change password current new" },
  { screen: "security", card: "totp", label: "Two-step sign-in", roles: ALL,
    words: "two-step two-factor 2fa totp authenticator code recovery codes" },
  { screen: "security", card: "passkeys", label: "Passkeys", roles: ALL,
    hosted: true,
    words: "passkey passkeys webauthn security key fingerprint face touch" },
  { screen: "security", card: "device", label: "This phone", roles: ALL,
    on: "phone",
    words: "unlock with fingerprint or face biometric lock turn on block "
      + "screenshots screen recording capture this phone device" },
  { screen: "security", card: "sessions", label: "Where you're signed in",
    roles: ALL, demo: false,
    words: "sessions devices signed in sign out lost phone stolen everywhere "
      + "else browsers phones" },
  { screen: "security", card: "signout", label: "Sign out of this phone",
    roles: ALL, on: "phone", words: "sign out log out logout this phone" },
  { screen: "security", card: "support", label: "Support access",
    roles: EDITORS, hosted: true,
    words: "support access grant operator help data consent" },
  { screen: "security", card: "about", label: "About", roles: ALL,
    words: "about role server version app build" },
  { screen: "security", card: "exit", label: "Delete account", roles: OWNER,
    words: "delete my account erase close remove everything" },
  { screen: "security", card: "exit", label: "Leave household",
    roles: ["member", "viewer"],
    words: "leave household delete my account login remove" },

  // ---- Notifications
  { screen: "email", card: "mine", label: "My email and push", roles: ALL,
    words: "my email push daily email monthly report yearly report alerts "
      + "plain text stop turn off mute unsubscribe this phone" },
  { screen: "email", card: "schedule", label: "Household schedule",
    roles: OWNER, sub: "/notifications-schedule",
    words: "household schedule daily email monthly report yearly report "
      + "time hour email push text message email style short full stop "
      + "turn off" },
  { screen: "email", card: "recipients",
    label: "Who gets household email and push", roles: OWNER,
    sub: "/notifications-recipients",
    words: "who gets receives recipients household email push add my spouse "
      + "partner copy invitation resend remove address" },
  { screen: "email", card: "sms", label: "Text messages", roles: OWNER,
    sub: "/notifications-sms",
    words: "text messages sms phone number verify" },
  { screen: "email", card: "testpush", label: "Send a test push",
    roles: OWNER, demo: false, words: "send test push notification" },
  { screen: "email", card: "sendnow", label: "Send today's email now",
    roles: OWNER, words: "send today's email now" },

  // ---- Household
  { screen: "household", card: "family", label: "People who can sign in",
    roles: EDITORS,
    words: "people who can sign in login logins members family users "
      + "invite add my spouse partner can edit view only remove role" },
  { screen: "household", card: "people", label: "Whose money",
    roles: EDITORS,
    words: "whose money people person names add my spouse partner children "
      + "shared primary earner colour archive accounts cards" },
  { screen: "household", card: "timezone", label: "Household time zone",
    roles: OWNER, words: "time zone timezone clock hours" },
  // The owner syncs from Banks & data. A member may run a sync too, and
  // on the web has no other door to it (the phone's is More → Import &
  // sync), so the web gives them the button on the one screen about the
  // household that they have.
  { screen: "household", card: "sync", label: "Sync now", roles: ["member"],
    on: "web", words: "sync now refresh banks connections" },
  { screen: "household", card: "activity", label: "Activity", roles: EDITORS,
    on: "web", words: "activity log history who changed what audit" },

  // ---- Banks & data
  { screen: "banks", card: "conn", label: "Bank connections", roles: OWNER,
    words: "bank connections accounts link fix reconnect remove add rename "
      + "hide plaid mx simplefin" },
  { screen: "banks", card: "sources", label: "Where your bank data comes from",
    roles: OWNER, hosted: true,
    words: "where bank data comes from provider providers plaid" },
  { screen: "banks", card: "sync", label: "Sync now", roles: OWNER,
    words: "sync now refresh maintenance" },
  { screen: "banks", card: "plaidrecurring",
    label: "Check bills with Plaid too", roles: OWNER,
    feature: "plaid_recurring",
    words: "check bills with plaid recurring streams cross-check detection" },
  { screen: "banks", card: "enrich",
    label: "Fill in missing details (Plaid)", roles: OWNER, demo: false,
    feature: "enrich",
    words: "fill in missing details plaid enrich imported history describe" },
  { screen: "banks", card: "export", label: "Download all my data",
    roles: OWNER,
    words: "download all my data export zip csv backup copy" },
  { screen: "banks", card: "continuity", label: "Continuity packet",
    roles: OWNER, demo: false,
    words: "continuity packet if i die spouse partner survivor estate "
      + "emergency pdf where things are will print" },
  { screen: "banks", card: "invest", label: "Investment fees", roles: OWNER,
    words: "investment fees basis advisory fee robo advisor net worth "
      + "money in cost basis self-directed exempt brokerage" },

  // ---- App & display
  { screen: "display", card: "theme", label: "Theme", roles: ALL,
    words: "theme change dark light appearance match phone device colours" },
  { screen: "display", card: "home", label: "Opens on", roles: EDITORS,
    words: "opens on home page default landing screen start" },
  { screen: "display", card: "logos", label: "Show store logos",
    roles: EDITORS, words: "show store logos merchant icons plain" },
  { screen: "display", card: "categorize", label: "Categories & merchants",
    roles: EDITORS,
    words: "categories merchants rules categorization payee rename merge "
      + "custom category" },
  { screen: "display", card: "wizards", label: "Setup wizards", roles: OWNER,
    words: "setup wizards guided setup walkthrough onboarding welcome tour "
      + "re-run restart redo retirement business" },
  { screen: "display", card: "feedback", label: "Feedback page",
    roles: EDITORS, demo: false,
    words: "feedback page bug report reports switch" },

  // ---- Advanced
  { screen: "advanced", card: "ai", label: "AI (optional)", roles: OWNER,
    words: "ai assistant smart categorization llm ollama openai model "
      + "endpoint api key vision receipts" },
  { screen: "advanced", card: "tokens", label: "Script tokens", roles: OWNER,
    words: "script tokens api bearer collectors community push import" },
  { screen: "advanced", card: "webhooks", label: "Webhooks", roles: OWNER,
    demo: false,
    words: "webhooks webhook events post url signature home assistant "
      + "automation outbound" },
  { screen: "advanced", card: "readtokens", label: "Integration tokens",
    roles: OWNER, demo: false,
    words: "integration tokens read token api bearer prometheus metrics "
      + "grafana home assistant sensor mcp scrape" },
  { screen: "advanced", card: "endpoints", label: "Read endpoints",
    roles: OWNER,
    words: "read endpoints metrics prometheus home assistant rest sensor "
      + "mcp json summary" },
  { screen: "advanced", card: "keys", label: "Data sources & keys",
    roles: OWNER, hosted: false,
    words: "data sources keys providers plaid mx simplefin client secret" },
  { screen: "advanced", card: "smtp", label: "Email server (SMTP)",
    roles: OWNER, hosted: false,
    words: "email server smtp delivery host port password sender test" },
  { screen: "advanced", card: "move", label: "Move to a new server",
    roles: OWNER, hosted: false,
    words: "move to a new server fresh environment bundle passphrase "
      + "connections import" },
  { screen: "advanced", card: "system", label: "System health", roles: OWNER,
    hosted: false,
    words: "system health doctor checks diagnostics collectors" },
  { screen: "advanced", card: "dump", label: "Database dump", roles: OWNER,
    hosted: false, words: "database dump sql backup restore" },

  // ---- the add-on's account section
  { screen: "billing", card: "account", label: "Subscription", roles: OWNER,
    words: "subscription plan billing payment" },
];

const applies = (e: Entry, where: Where, client: Client): boolean =>
  (e.hosted === undefined || e.hosted === !!where.hosted)
  && !(e.demo === false && where.demo)
  && (!e.on || e.on === client)
  && !(e.feature && where.features?.[e.feature] === false);

/** The cards this person has on this client. */
export function entriesFor(role: Role | null | undefined, where: Where,
                           client: Client): Entry[] {
  if (!role) return [];
  return ENTRIES.filter((e) => e.roles.includes(role)
    && applies(e, where, client)
    && (e.screen !== "billing" || !!where.addon));
}

/** The Settings list this person is shown. A screen with no card for them
 *  is not listed, so no row opens onto nothing. `addonLabel` is the name
 *  the add-on gives its account section. */
export function screensFor(role: Role | null | undefined, where: Where,
                           client: Client, addonLabel?: string): Screen[] {
  const have = new Set(entriesFor(role, where, client).map((e) => e.screen));
  return SCREENS.filter((s) => have.has(s.id))
    .map((s) => (s.addon && addonLabel ? { ...s, label: addonLabel } : s));
}

// words that carry no meaning in a search ("change my password")
const SKIP = new Set(["a", "an", "the", "my", "me", "i", "to", "of", "on",
                      "for", "in", "and", "or", "is", "how", "do", "can",
                      "where", "with"]);

export type Hit = { screen: ScreenId; card: string;
                    /** "Screen › Card", as the result reads */
                    title: string;
                    /** the phone's route, at the card */
                    route: string };

const hitOf = (e: Entry, screens: Screen[], extra?: string): Hit => {
  const s = screens.find((x) => x.id === e.screen)!;
  const label = e.screen === "billing" && extra ? extra : e.label;
  return { screen: e.screen, card: e.card,
           title: s.label === label ? s.label : `${s.label} › ${label}`,
           route: e.sub ?? `${s.route}?card=${e.card}` };
};

/** What a search finds, best first: a card whose name holds every word
 *  typed, then one whose keywords do. Only cards this person has. */
export function searchSettings(
    query: string, role: Role | null | undefined, where: Where,
    client: Client,
    addon?: { label: string; keywords: string }): Hit[] {
  const typed = query.toLowerCase().split(/[^a-z0-9'&-]+/).filter(Boolean);
  const words = typed.filter((w) => !SKIP.has(w));
  const need = words.length ? words : typed;
  if (!need.length) return [];
  const screens = screensFor(role, where, client, addon?.label);
  const byName: Hit[] = [];
  const byWord: Hit[] = [];
  for (const e of entriesFor(role, where, client)) {
    const mine = e.screen === "billing" && addon
      ? { ...e, label: addon.label, words: `${e.words} ${addon.keywords}` }
      : e;
    const name = mine.label.toLowerCase();
    const sc = screens.find((x) => x.id === mine.screen);
    if (!sc) continue;
    const all = `${name} ${mine.words.toLowerCase()} ${sc.label.toLowerCase()}`;
    if (need.every((w) => name.includes(w)))
      byName.push(hitOf(mine, screens, addon?.label));
    else if (need.every((w) => all.includes(w)))
      byWord.push(hitOf(mine, screens, addon?.label));
  }
  return [...byName, ...byWord];
}

// what the empty state offers; each is shown only if it finds something
// for the person asking
const TRY = ["password", "dark", "export", "invite", "sign out"];

/** Words worth trying after a search that found nothing: only ones that
 *  find something for this person on this instance. */
export function searchSuggestions(role: Role | null | undefined, where: Where,
                                  client: Client): string[] {
  return TRY.filter((w) => searchSettings(w, role, where, client).length > 0)
    .slice(0, 3);
}

// ---- section ids: the ones links carry, and where older ones went ----

/** Section ids older emails, alerts, docs and bookmarks carry, and the
 *  screen (and card) each now opens. */
export const OLD_SECTIONS: Readonly<Record<string, { screen: ScreenId;
                                                     card?: string }>> = {
  connections: { screen: "banks", card: "conn" },
  data: { screen: "banks", card: "export" },
  integrations: { screen: "advanced", card: "webhooks" },
  ai: { screen: "advanced", card: "ai" },
  llm: { screen: "advanced", card: "ai" },
  system: { screen: "advanced", card: "system" },
  scripts: { screen: "advanced", card: "tokens" },
  tokens: { screen: "advanced", card: "tokens" },
  prefs: { screen: "display", card: "home" },
  categorize: { screen: "display", card: "categorize" },
  rules: { screen: "display", card: "categorize" },
  merchants: { screen: "display", card: "categorize" },
  wizards: { screen: "display", card: "wizards" },
  setup: { screen: "display", card: "wizards" },
  planning: { screen: "display", card: "wizards" },
  general: { screen: "display", card: "wizards" },
};

/** The screen (and card) a section id opens, current or retired; null for
 *  an id nothing ever used. */
export function sectionTarget(id: string, card?: string | null):
    { screen: ScreenId; card?: string } | null {
  const now = SCREENS.find((s) => s.id === id);
  if (now) return card ? { screen: now.id, card } : { screen: now.id };
  // own keys only: "constructor" and its kind are not section ids
  const old = Object.hasOwn(OLD_SECTIONS, id) ? OLD_SECTIONS[id] : null;
  return old ? { screen: old.screen, card: card || old.card } : null;
}

/** The web path of a Settings screen, at a card. The card is written as
 *  one query value whatever it holds: a link that arrives with `&` or `=`
 *  inside its card must not grow parameters of its own when the page
 *  rebuilds it. */
export function settingsPath(screen: string, card?: string | null): string {
  return "/settings/" + screen
    + (card ? "?card=" + encodeURIComponent(card) : "");
}

/** The phone screen a web Settings path opens (`/settings`,
 *  `/settings/<id>`, with or without `?card=`); the Settings list itself
 *  for an id nothing ever used. */
export function phoneRouteForSettings(path: unknown): string {
  // a link is the server's, or a stored row's: anything unreadable opens
  // the list rather than throwing in the tap that followed it
  if (typeof path !== "string") return "/settings";
  const [p, query = ""] = path.split("?", 2);
  const id = p.replace(/^\/settings\/?/, "").split("/")[0];
  if (!id) return "/settings";
  const m = /(?:^|&)card=([a-z]+)/.exec(query);
  const t = sectionTarget(id, m ? m[1] : null);
  if (!t) return "/settings";
  const e = t.card
    ? ENTRIES.find((x) => x.screen === t.screen && x.card === t.card) : null;
  if (e?.sub) return e.sub;
  const s = SCREENS.find((x) => x.id === t.screen);
  if (!s) return "/settings";
  return t.card ? `${s.route}?card=${t.card}` : s.route;
}

// ---- the words a few things are called everywhere ----

/** The three scheduled mails, as Settings names them on both clients. */
export const MAIL_NAMES: Readonly<Record<"daily" | "monthly" | "yearly",
                                         string>> = {
  daily: "Daily email", monthly: "Monthly report", yearly: "Yearly report",
};

/** The daily email's two styles: the verdict alone, or the whole report. */
export const EMAIL_STYLE_LABEL = "Email style";
export const EMAIL_STYLES: Readonly<Record<"summary" | "detail", string>> = {
  summary: "short", detail: "full",
};

/** What each role is called on a roster, an invite and a status line. */
export const ROLE_WORDS: Readonly<Record<string, string>> = {
  owner: "Owner", member: "Can edit", viewer: "View only",
};

/** The one line that stands where an owner-only block would be. */
export const OWNER_MANAGES = "The owner manages this.";

/** An hour of the day as every settings line writes it: "7:00 am". */
export function hourLabel(h: number): string {
  return `${h % 12 === 0 ? 12 : h % 12}:00 ${h < 12 ? "am" : "pm"}`;
}

/** The household's time zone as its card states it. */
export function zoneLine(household: string, server: string): string {
  if (household) return household;
  return server ? `the server's zone (${server})` : "the server's zone";
}

// ---- the household's mail list ----

/** How "Who gets household email and push" lists people, on both clients.
 *  The owner's own copy is on "My email and push" and nowhere else. People
 *  who sign in are listed with their own switches; one of them on the
 *  list can be taken off it and re-invited there (listedMember), and their
 *  login is removed under Household, not here. Only an address that
 *  belongs to nobody who signs in is an outside address, with Remove. And while the list is empty
 *  everyone who signs in is mailed: saving the first outside address makes
 *  it a fixed list, which is said before it happens. `people` is absent
 *  while the roster is loading or could not be read. */
export function mailList(
    recipients: readonly string[],
    people: readonly { email: string; me?: boolean }[] | null | undefined):
    { outside: string[]; others: string[]; warnFixed: boolean } {
  // until it is known who signs in, no address can be called an outside
  // one (it may be a member's) and nothing can be said about the list
  if (!people) return { outside: [], others: [], warnFixed: false };
  const low = (x: string) => x.trim().toLowerCase();
  const signIn = new Set(people.map((u) => low(u.email)));
  const others = people.filter((u) => !u.me).map((u) => u.email);
  return { outside: recipients.filter((r) => !signIn.has(low(r))),
           others,
           warnFixed: recipients.length === 0 && others.length > 0 };
}

/** The button that takes a person who signs in off the mail list. It is
 *  not "Remove": that word, beside a person, is the one that deletes their
 *  login under Household. */
export const TAKE_OFF_LIST = "Take off the list";

/** What the owner can do about a person who signs in and whose address is
 *  on the household's mail list, on both clients: take them off it, and
 *  send the invitation again while it is unanswered, expired or the mail
 *  is not arriving (accepting one clears a bounce, so re-inviting is the
 *  way out of that too). A declined invitation is not re-sent. `last` is
 *  true when theirs is the only address on the list: taking it off empties
 *  the list, and an empty list mails everyone who signs in. Nothing is
 *  offered for a person who is mailed only because the list is empty. */
export function listedMember(
    recipients: readonly string[], email: string,
    status: readonly { email: string; invite?: string | null;
                       delivery?: string | null }[] | null | undefined):
    { listed: boolean; last: boolean; resend: "Resend" | "Invite" | null } {
  const low = (x: string) => x.trim().toLowerCase();
  const me = low(email);
  const listed = recipients.some((r) => low(r) === me);
  if (!listed) return { listed: false, last: false, resend: null };
  const st = (status ?? []).find((x) => low(x.email) === me);
  const again = !!st && (!!st.delivery
    || (st.invite !== "accepted" && st.invite !== "declined"));
  return { listed: true,
           last: recipients.every((r) => low(r) === me),
           resend: again ? (st!.invite ? "Resend" : "Invite") : null };
}

/** The line under "Who gets household email and push" on the Settings
 *  list: who the household's email goes to as things stand. An empty list
 *  mails everyone who signs in; any address on it makes it a fixed list of
 *  the owner and those addresses, and the people who sign in and are not
 *  on it get nothing — which is said, with the count. `people` is absent
 *  while the roster is loading or could not be read. */
export function mailListLine(
    recipients: readonly string[],
    people: readonly { email: string; me?: boolean }[] | null | undefined):
    string {
  const low = (x: string) => x.trim().toLowerCase();
  const mine = new Set((people ?? []).filter((u) => u.me)
    .map((u) => low(u.email)));
  // the owner is mailed by construction; their own address on the list
  // adds nobody
  const listed = [...new Set(recipients.map(low))]
    .filter((r) => r && !mine.has(r));
  if (listed.length === 0 && recipients.length === 0)
    return "everyone who can sign in";
  const who = listed.length === 0 ? "only you"
    : `you and ${listed.length} listed address${
        listed.length === 1 ? "" : "es"}`;
  if (!people) return who;
  const on = new Set(listed);
  const out = people.filter((u) => !u.me && !on.has(low(u.email))).length;
  return out === 0 ? who
    : `${who} · ${out} who can sign in ${out === 1 ? "is" : "are"} not on it`;
}

// ---- where you're signed in ----

/** What a browser's row says under its name, on both clients: when it was
 *  last used (or signed in, for one never seen since), the address it
 *  connects from, and when it expires. Two sign-ins from the same kind of
 *  browser look alike by name; the address is what tells a stranger's from
 *  your own. `day` writes a timestamp as the client writes dates. */
export function browserFacts(
    row: { last_seen?: string | null; created_at?: string | null;
           expires_at?: string | null; ip?: string | null },
    day: (iso: string) => string): string[] {
  const out = [row.last_seen ? `last used ${day(row.last_seen)}`
    : row.created_at ? `signed in ${day(row.created_at)}` : ""];
  if (row.ip) out.push(`from ${row.ip}`);
  if (row.expires_at) out.push(`expires ${day(row.expires_at)}`);
  return out.filter(Boolean);
}

/** Where an alert about Settings opens. An alert stored before the script
 *  tokens moved still carries the section they used to be in; its kind
 *  says which card it is about. Any other alert keeps its own link. */
export function alertSettingsLink(kind: string,
                                  link: string | null | undefined):
    string | null | undefined {
  return kind === "collector-token-revoked"
    ? "/settings/advanced?card=tokens" : link;
}

// ---- how often a collector is expected ----

/** The longest watch the server takes, in hours: 90 days. */
export const WATCH_HOURS_MAX = 2160;

/** The hours box of a collector's watch, read before it is sent: the
 *  whole hours typed (blank is 0, never warn), or why nothing is saved. */
export function watchHours(typed: string):
    { hours: number } | { refused: string } {
  const n = Math.floor(Number(typed.trim()));
  return n >= 0 && n <= WATCH_HOURS_MAX ? { hours: n }
    : { refused: "Not saved. Enter 0 to 2,160 hours (90 days); 0 never "
        + "warns." };
}

// ---- theme: who a pick is for ----

/** A theme pick is the household's (stored on the server, followed by
 *  every device and by the emails) only when the OWNER makes it. A member
 *  or a view-only person picks for the device in their hand: nothing is
 *  written, and that device stops following the household. The shared
 *  demonstration login never writes and never follows. A login not yet
 *  known writes nothing. */
export function themeRule(
    me: { role?: string | null; demo?: boolean | null } | null | undefined,
    ownChoice: boolean): { writesHousehold: boolean;
                           followsHousehold: boolean } {
  if (!me || !me.role || me.demo)
    return { writesHousehold: false, followsHousehold: false };
  if (me.role === "owner")
    return { writesHousehold: true, followsHousehold: true };
  return { writesHousehold: false, followsHousehold: !ownChoice };
}

/** What a theme pick does, by who made it: "wait" while the login is not
 *  yet known (the pick is applied on the device and decided when it is —
 *  an owner's must not be dropped, nor a member's written), "household"
 *  for the owner (stored), "device" for anyone else (kept on the device,
 *  which stops following), "none" for the shared demonstration login. */
export function themePick(
    me: { role?: string | null; demo?: boolean | null } | null | undefined,
): "wait" | "household" | "device" | "none" {
  if (!me || !me.role) return "wait";
  if (me.demo) return "none";
  return me.role === "owner" ? "household" : "device";
}

/** The line under the theme picker, by who is picking. */
export function themeScopeLine(
    me: { role?: string | null; demo?: boolean | null } | null | undefined,
): string {
  return themeRule(me, false).writesHousehold
    ? "For everyone in the household, and the emails."
    : "On this device only.";
}

// ---- the questions a risky action asks first ----

export type ConfirmAction = "signOutOthers" | "signOutOne" | "removeRecipient"
  | "unlistMember" | "revokeInvite" | "sendNow" | "changePassword"
  | "changeEmail";

export type ConfirmCtx = { role?: string | null; hosted?: boolean;
                           name?: string;
                           /** theirs is the only address on the mail list */
                           last?: boolean };

/** What changing the password or the sign-in address costs, by role: the
 *  server's credential rotation, said before it runs. Everyone loses their
 *  other sign-ins (and, where there are passkeys, those); the rest are
 *  things only an owner can have made. */
export function rotationCost(ctx: ConfirmCtx): string {
  const mine = "You are signed out of every other browser and phone. "
    + "Your old recovery codes stop working; a new sheet is shown when "
    + "you still have two-step sign-in."
    + (ctx.hosted ? " Your passkeys are removed; if you have no "
                    + "authenticator app and confirm this change with a "
                    + "passkey, that one is kept. Add the others again "
                    + "after." : "");
  if (ctx.role !== "owner") return mine;
  return mine + " Tokens you made for scripts and other programs stop "
    + "working, your webhooks are paused, and pending invitations are "
    + "removed — along with anyone who joined through one in the last few "
    + "days. The number for text messages has to be confirmed again, and "
    + "the outside email recipients, AI endpoint and mail server you saved "
    + "are paused until you confirm them."
    + (ctx.hosted ? " Support access you granted ends." : "");
}

export type Confirm = { title: string; body: string; ok: string;
                        danger: boolean };

/** The dialog an action shows before it does anything. Every one of these
 *  takes something away from somebody, or sends something that cannot be
 *  unsent, so none of them acts on a single tap. */
export function confirmFor(action: ConfirmAction, ctx: ConfirmCtx = {}):
    Confirm {
  const who = ctx.name ?? "";
  switch (action) {
    case "signOutOthers":
      return { title: "Sign out everywhere else?",
               body: "Every other browser and phone signed in as you is "
                 + "signed out. This one stays signed in.",
               ok: "Sign out everywhere else", danger: true };
    case "signOutOne":
      return { title: `Sign out ${who || "this device"}?`,
               body: "It has to sign in again to see anything.",
               ok: "Sign out", danger: true };
    case "removeRecipient":
      return { title: `Remove ${who || "this address"}?`,
               body: "It stops getting the household's email. Adding it "
                 + "back sends a new invitation.",
               ok: "Remove", danger: true };
    case "unlistMember":
      return { title: `Take ${who || "this person"} off the mail list?`,
               body: ctx.last
                 ? "Theirs is the only address on the list. With nobody on "
                   + "it, everyone who can sign in gets the household's "
                   + "email again — them included."
                 : "They stop getting the household's email and can still "
                   + "sign in. Adding them back sends a new invitation.",
               ok: TAKE_OFF_LIST, danger: true };
    case "revokeInvite":
      return { title: `Cancel the invitation${who ? ` for ${who}` : ""}?`,
               body: "The link stops working. You can send another.",
               ok: "Cancel invitation", danger: true };
    case "sendNow":
      return { title: "Send today's email now?",
               body: "It goes to everyone who gets household email, even "
                 + "with the daily email off. Anyone who muted household "
                 + "mail, or turned the daily email off for themselves, is "
                 + "skipped — you included. No "
                 + "text or push is sent, and the scheduled email still "
                 + "goes out.",
               ok: "Send now", danger: false };
    case "changePassword":
      return { title: "Change your password?", body: rotationCost(ctx),
               ok: "Change password", danger: true };
    case "changeEmail":
      return { title: `Change your email address${who ? ` to ${who}` : ""}?`,
               body: "This is the address you sign in with. When it "
                 + "changes: " + rotationCost(ctx),
               ok: "Change email address", danger: true };
  }
}

/** All of them, for the tests and for anything that lists them. */
export const CONFIRM_ACTIONS: readonly ConfirmAction[] = [
  "signOutOthers", "signOutOne", "removeRecipient", "unlistMember",
  "revokeInvite", "sendNow", "changePassword", "changeEmail",
];
