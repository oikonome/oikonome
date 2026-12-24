import { focusManager, onlineManager, type QueryClient, useMutation,
         useQuery, useQueryClient }
  from "@tanstack/react-query";
import { createContext, Fragment, useContext, useEffect, useId, useRef, useState,
         type ReactNode } from "react";
import { Link, NavLink, useLocation, useNavigate, useParams }
  from "react-router";
import { MxFlow, PlaidFlow, SimplefinFlow } from "../components/ConnectHub";
import DemoLock from "../components/DemoLock";
import { copyText, RecoverySheetButtons }
  from "../components/RecoverySheetButtons";
import { VerifyEmailCard } from "../components/VerifyEmailCard";
import { ReloadHold, useReloadHold } from "../useReloadHold";
import { sharedLock } from "../sharedlogin";
import { api, errText, mmdd, money, MOBILE_HOMES, NextCodeNeeded, WEB_HOMES,
         type ActivityPage, type ApiToken, type Invite, type Me, type Member,
         type MemberNotify, type People, type PeopleAccount,
         type PeopleAmazonAccount, type PeopleCardUser, type Person,
         type MobileDevice, type NotifyStatus, type Session,
         type Settings as SettingsData, type TokenScope, type Webhook,
         type WebhookDelivery, type WebhookEvent, type WizardStep } from "../api/client";
import { patchQuery, removeFromList, saveSettings, SETTINGS_SAVES,
         useQueuedSettingsSave, smsPauseNote, invalidateAfterRotation, invalidateAiRoute }
  from "../api/cache";
import ManageAccounts from "../components/ManageAccounts";
import { ShowAllButton, useShowMore } from "../components/ShowMore";
import { canEdit, isOwner, isViewer } from "../role";
import { ext } from "../ext";
import { confirmFor, EMAIL_STYLE_LABEL, EMAIL_STYLES, entriesFor, hourLabel,
         MAIL_NAMES, mailList, listedMember, browserFacts, settingsPath,
         TAKE_OFF_LIST, OLD_SECTIONS, ROLE_WORDS, SCREENS, screensFor,
         searchSettings, searchSuggestions, sectionTarget, themePick, themeRule,
         themeScopeLine, zoneLine, type ConfirmAction, type ConfirmCtx,
         type Role, type ScreenId }
  from "../settingsIndex";
import { chooseTheme, followHouseholdTheme, THEME_APPLIED, THEME_OWN_KEY,
         type Theme }
  from "../components/themeChoice";
import { readStore } from "../safestorage";

// the add-on's account card, fixed for the life of the bundle
const AccountCard = ext.account?.Card;
import { deviceZone } from "../devicezone";
import { EMAIL_KIND_LABEL, EMAIL_KINDS, kindOffNote, PLAIN_KIND, PLAIN_LABEL,
         plainOn, prefOn, withPref, type EmailKind } from "../recipients";
import { looksLikeMailbox, myDailyFrom, myEmailSubtitle, NEED_BASE_URL,
         recipientDuplicate, resendHeld }
  from "../recipients";
import { useNarrow } from "../narrow";
import { FailedLine, StaleLine } from "../components/Loaded";
import { INVEST_STALE_STATUS, investChanges, investFormOf, investSeenOf,
         type BasisRow, type FeeRow, type InvestForm,
         type InvestSeen } from "../investsettings";
import { aiCardFollows, bundledName, documentRoute, removesCustomEndpoint }
  from "../airoutes";
import { answerLost, droppedCredentialsNote, EMPTY_LINES, holdsSheet, localDayOf,
         rebaseSchedule, SettingsMovedError, SHEET_ANSWER_LOST,
         sheetAnswerLost } from "../moneymath";
import { DeleteAccountCard, LeaveHouseholdCard } from "../components/AccountExits";
import { browserPushBlocked, disableBrowserPush, enableBrowserPush,
         ownPushEndpoint as ownPushEndpointShared } from "../push";
import Field from "../components/Field";
import Note from "../components/Note";
import { byPersonChanged } from "../byPerson";
import { useSingleFlight } from "../useSingleFlight";
import { HouseholdRules } from "../components/PersonRules";
import RoleRows from "../components/RoleRows";

// one section at a time, behind its own route — a section list on
// the left, that section's cards on the right (spec:
// specs/settings-two-pane.md). A single long scroll behind a chip bar
// cannot carry navigation for twenty-odd cards and a hundred controls,
// which is why the sections are routes.
//
// The sections, their names and which card lives in which are the shared
// table's (settingsIndex — the phone's Settings list is drawn from a
// byte-identical copy), in the order of a person's attention: their own
// account, what reaches them, who shares the books, where the money comes
// from, how the app looks, and last what only someone wiring up other
// programs or running the server needs. The add-on's own section, if it
// has one, keeps the id "billing" for deep links and return URLs and takes
// the add-on's name.
const SECS = SCREENS.map((sc) => {
  const label = sc.addon && ext.account ? ext.account.label : sc.label;
  return { id: sc.id as string, label, title: label };
});

// Deep links minted by older emails, docs and the browser histories of
// anyone who bookmarked a section: every id a section ever had still
// opens the section that took its cards, at the card.
// own keys only: "constructor" and its kind are not section ids
const oldSec = (id: string | undefined) =>
  id && Object.hasOwn(OLD_SECTIONS, id) ? OLD_SECTIONS[id] : null;

/** Where a settings link lands: the section, and the card inside it
 *  (settingsIndex settingsPath, which writes the card as one value). */
const settingsTo = settingsPath;

/** Ask before an act that is hard to take back, in the words both clients
 *  share (settingsIndex confirmFor); the act runs only on the yes. */
function confirmThen(action: ConfirmAction, ctx: ConfirmCtx,
                     run: () => void): void {
  const c = confirmFor(action, ctx);
  if (window.confirm(`${c.title}\n\n${c.body}`)) run();
}

// This browser's own web-push endpoint, for the posture changes that drop
// every OTHER browser's subscription. `serviceWorker.ready` never rejects
// — with no registration (a proxy served sw.js wrong, private browsing) it
// simply never resolves — so the wait is capped: the security action must
// go through even when the answer is "none".
const ownPushEndpoint = ownPushEndpointShared;

function SettingsSide({ items, show, active, summary, top, filter, setFilter,
                        onPick }: {
  items: typeof SECS; show: Record<string, boolean>; active: string;
  summary: Record<string, { text: string; warn?: boolean } | undefined>;
  top: number;
  filter: string; setFilter: (v: string) => void; onPick: () => void;
}) {
  return (
    <aside className="setnav" style={{ top }}>
      <input aria-label="Search settings" className="settings-filter" type="search"
             placeholder="Search settings…" value={filter}
             onChange={(e) => setFilter(e.target.value)} />
      {items.map((s) => (
        <NavLink key={s.id} to={"/settings/" + s.id} onClick={onPick}
                 className={(active === s.id ? "on" : "")
                            + (show[s.id] ? "" : " off")}>
          <span className="setnav-l">{s.label}</span>
          {summary[s.id] && (
            <span className={"setnav-s" + (summary[s.id]!.warn ? " warn" : "")}>
              {summary[s.id]!.warn && "⚠ "}{summary[s.id]!.text}</span>)}
          {/* on a phone the list is an index of screens, and each row says
              so the way every other drill-in row in the app does */}
          <span className="setnav-chev" aria-hidden="true">›</span>
        </NavLink>
      ))}
    </aside>
  );
}

// A section mounts the first time it is shown and then stays mounted,
// hidden with display:none, so a card's half-typed form survives moving
// between sections. It does NOT mount before that: mounting every section
// on entry would fire every card's query with it — thirty-odd requests for
// sections nobody is looking at — so only the one in the URL (and, while
// searching, the ones that match) costs anything.
//
// The section's name is printed ONCE. On a desktop the highlighted entry in
// the list beside it already names it, so the heading is kept for screen
// readers only; on a phone the list is a different screen and while
// searching several sections stack, so there the heading shows. A card
// whose own title would only repeat the section's name carries none.
const SecHeadingShown = createContext(true);

function Sec({ id, show, children }: {
  id: string; show: boolean; children: ReactNode;
}) {
  const opened = useRef(show);
  if (show) opened.current = true;
  const shown = useContext(SecHeadingShown);
  return (
    <section className="sgrp" data-sec={id} id={"sec-" + id}
             style={{ display: show ? undefined : "none" }}>
      <h2 className={"ssec" + (shown ? "" : " sr-only")}>
        {SECS.find((s) => s.id === id)!.title}</h2>
      {opened.current && children}
    </section>
  );
}

// One card of a section, where a link that names it lands (?card=). A
// card this person does not have is not drawn: the shared table decides,
// so the list, the search and the page never disagree about who has what.
const CardsShown = createContext<ReadonlySet<string>>(new Set());

function At({ sec, card, children }: {
  sec: ScreenId; card: string; children: ReactNode;
}) {
  const shown = useContext(CardsShown);
  if (!shown.has(`${sec}/${card}`)) return null;
  return <div id={"card-" + card} className="setcard">{children}</div>;
}

function NoHits({ tries }: { tries: string[] }) {
  return (
    <p className="mut" style={{ marginTop: "1.2rem" }}>
      Nothing matches that.{tries.length > 0 && <> Try{" "}
        {tries.map((w, i) => (
          <Fragment key={w}>{i > 0 && ", "}<code>{w}</code></Fragment>))}.</>}
    </p>
  );
}

interface Sched {
  daily: { on: boolean; hour: number; sms: boolean; push: boolean;
           summary: boolean };
  monthly: { on: boolean; hour: number; sms: boolean; push: boolean };
  yearly: { on: boolean; hour: number; sms: boolean; push: boolean };
}
// the stored schedule with every cadence and channel filled in
const schedOf = (es: SettingsData["email_schedule"]): Sched => ({
  daily: { on: es?.daily?.on ?? true, hour: es?.daily?.hour ?? 7,
           sms: es?.daily?.sms ?? false, push: es?.daily?.push ?? false,
           summary: es?.daily?.summary ?? false },
  monthly: { on: es?.monthly?.on ?? false, hour: es?.monthly?.hour ?? 7,
             sms: es?.monthly?.sms ?? false, push: es?.monthly?.push ?? false },
  yearly: { on: es?.yearly?.on ?? false, hour: es?.yearly?.hour ?? 7,
            sms: es?.yearly?.sms ?? false, push: es?.yearly?.push ?? false },
});
// The schedule saves whole and the form is a copy from when the page
// opened, so a cadence edit is laid over the schedule stored NOW: only the
// fields this edit changed move, and a change saved on another device
// meanwhile is kept.
const rebaseSched = (mine: Sched, base: Sched, live: Sched): Sched =>
  rebaseSchedule(mine, base, live);

// Settings switches whose save writes the whole stored view back. Two quick
// taps (or two switches) could otherwise answer out of order, and the older
// reply would put back a value the person had already changed — on screen,
// or on the server when the second POST overtook the first. So the saves go
// out one at a time in the same queue as the email grid and schedule, and
// every tap not yet answered is drawn over whatever the cache holds, as the
// email grid does. Once a key has nothing left in flight, `settled` hears
// the stored value (to mirror it into other caches). Covers: Plaid's
// recurring cross-check, merchant logos, feedback enabled.
type SwitchKey = "plaid_recurring" | "merchant_logos" | "feedback_enabled";
function useSettingSwitches(onError: (text: string) => void,
                            settled?: (key: SwitchKey, on: boolean) => void) {
  const qc = useQueryClient();
  const pending = useRef<{ id: number; key: SwitchKey; on: boolean }[]>([]);
  const [, redraw] = useState(0);
  const nextId = useRef(0);
  const save = useMutation({
    mutationFn: (v: { key: SwitchKey; on: boolean }) =>
      saveSettings(qc, { [v.key]: v.on }),
    scope: SETTINGS_SAVES,
    onMutate: (v) => {
      const id = ++nextId.current;
      pending.current = [...pending.current, { id, ...v }];
      redraw((n) => n + 1);
      return { id };
    },
    onError: (e) => {
      onError(errText(e));
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    onSettled: (_r, _e, v, ctx) => {
      pending.current = pending.current.filter((x) => x.id !== ctx?.id);
      redraw((n) => n + 1);
      if (settled && !pending.current.some((x) => x.key === v.key)) {
        const stored = qc.getQueryData<SettingsData>(["settings"])?.[v.key];
        settled(v.key, stored !== false);
      }
    },
  });
  return {
    /** what the switch shows: the newest unanswered tap, else the cache */
    on: (key: SwitchKey, cached: boolean | null | undefined): boolean => {
      const mine = pending.current.filter((x) => x.key === key).at(-1);
      return mine ? mine.on : cached !== false;
    },
    set: (key: SwitchKey, on: boolean) => save.mutate({ key, on }),
  };
}

export default function Settings() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const [form, setForm] = useState<{
    // a list, not a comma-joined string — the editor adds and
    // removes whole addresses, and the round trip through a joined string
    // is where "a, b" vs "a,b" bugs come from
    recipients: string[]; muted: string[]; sched: Sched;
  } | null>(null);
  // A failure and a success must not render in the same amber note, nor a
  // failure as the raw error string — status code, JSON braces and all.
  // The flag is what lets them look different.
  const [notice, setNotice] = useState<{ text: string; bad?: boolean } | null>(
    null);
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  const switches = useSettingSwitches(
    (text) => setNotice({ text, bad: true }),
    (key, on) => {
      // the avatars everywhere read the flag off ["me"], which has
      // observers on every page, so it is patched rather than refetched
      if (key === "merchant_logos")
        patchQuery<Me>(qc, ["me"], { merchant_logos: on });
      // the Feedback page keys its own gate off ["testing"]
      if (key === "feedback_enabled") {
        patchQuery(qc, ["testing"], { enabled: on });
        qc.invalidateQueries({ queryKey: ["testing"] });
      }
    });
  // whether this household has the add-on's section (a hook of the add-on's,
  // fixed for the life of the bundle, so calling it here is unconditional)
  const useAccountSection = ext.account?.useEnabled ?? (() => false);
  const billingOn = useAccountSection();
  // Same key ConnectionsCard already uses, so the list subtitle rides its
  // response instead of asking again. Viewers can't read it — and don't get
  // the section either.
  // these three feed subtitles for sections a member does not get, so
  // asking for them buys nothing — and the invite list is owner-only
  // server-side, so for a member it buys a 403
  const connQ = useQuery({ queryKey: ["connections"], queryFn: api.connections,
                           enabled: isOwner(meQ) });
  // Every section that can honestly state its current shape gets a
  // subtitle, so the pane answers "what is my setup?" for the whole page
  // rather than part of it. These are the same keys the cards inside
  // already use, so React Query serves them from cache; no extra request.
  // the Integrations subtitle: how many webhooks, and whether the app
  // switched one off — owner only, like the section
  const hooksQ = useQuery({ queryKey: ["webhooks"], queryFn: api.webhooks,
                            enabled: isOwner(meQ) });
  const membersQ = useQuery({ queryKey: ["members"], queryFn: api.members });
  const invitesQ = useQuery({ queryKey: ["invites"], queryFn: api.invites,
                              enabled: isOwner(meQ) });
  // passkeys are a hosted feature: a self-hosted server has no such door,
  // so it is not asked (the read answered 404 on every Settings load)
  const passkeyQ = useQuery({ queryKey: ["passkeys"], queryFn: api.passkeys,
                              enabled: !!meQ.data?.hosted });
  // Doctor is self-host only, and it already computes the verdict the System
  // subtitle needs — the card below shares this exact cache entry. Must sit
  // with the other hooks: the early returns further down are conditional.
  // and only once the System section (or a search across sections) is
  // what is being looked at: a cold verdict is a full-ledger count that
  // took over a second on a large household, for a subtitle off screen
  const { sec: secParam0 } = useParams<{ sec?: string }>();
  const [filter, setFilter] = useState("");
  const doctorQ = useQuery({ queryKey: ["doctor"], queryFn: api.doctor,
                             enabled: !meQ.data?.hosted
                                      && isOwner(meQ)
                                      && secParam0 === "advanced" });

  // the section list is sticky under the top bar, so it needs that
  // bar's height measured.
  const [topOff, setTopOff] = useState(52);
  useEffect(() => {
    const measure = () => {
      // What sits across the top of the content column is NOT header.top
      // above 760px: the layout turns that element into a full-height left
      // rail, so its offsetHeight is the viewport. There the strip over the
      // top edge is .rt (fixed, 46px); on phones .rt is a plain flex child
      // inside the header bar, so the header is still the answer.
      const rt = document.querySelector<HTMLElement>(".rt");
      const bar = rt && getComputedStyle(rt).position === "fixed"
        ? rt : document.querySelector<HTMLElement>("header.top");
      setTopOff(bar?.offsetHeight ?? 0);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);

  // Phones get the two panes as two SCREENS: the list is the index, picking a
  // section replaces it, and a back link returns. Two 13rem columns on a
  // 390px screen would be neither a list nor a settings page.
  const narrow = useNarrow();

  // The active section is the URL, not state: /app/settings/email deep-links,
  // Back works, and a bookmark survives. Older hash links (#sec-llm) are
  // translated once on arrival.
  const nav = useNavigate();
  const { sec: secParam } = useParams<{ sec?: string }>();
  const loc = useLocation();
  const cardParam = new URLSearchParams(loc.search).get("card");
  const findParam = new URLSearchParams(loc.search).get("find");
  useEffect(() => {
    const h = window.location.hash.replace(/^#sec-/, "");
    if (h && h !== window.location.hash) {
      const t = sectionTarget(h);
      nav(t ? settingsTo(t.screen, t.card) : "/settings", { replace: true });
      return;
    }
    // an older section id: the section that took its cards, at the card
    const moved = oldSec(secParam);
    if (moved) {
      const t = moved;
      nav(settingsTo(t.screen, cardParam ?? t.card), { replace: true });
      return;
    }
    // Inbound links to an add-on's account section carry no section — a
    // payment return lands on /app/settings?billing=success, and the mail
    // that leads there points at the same place. With no section in the
    // URL the page falls back to the first one, so the banner would attach
    // to the wrong card. Send those to the account section, keeping the
    // query so the banner still renders.
    if (!secParam
        && new URLSearchParams(window.location.search).has("billing"))
      nav("/settings/billing" + window.location.search, { replace: true });
  }, [secParam, cardParam, nav]);
  // ?find=<words> opens the first thing those words find for this person;
  // words that find nothing are left in the search box, which says so
  const role = (meQ.data?.role ?? null) as Role | null;
  const hostedNow = !!meQ.data?.hosted;
  const demoNow = !!meQ.data?.demo;
  useEffect(() => {
    if (!findParam || !role) return;
    const first = searchSettings(findParam, role,
      { hosted: hostedNow, demo: demoNow, addon: billingOn && !!ext.account,
        features: meQ.data?.features },
      "web", ext.account ?? undefined)[0];
    if (first) nav(settingsTo(first.screen, first.card), { replace: true });
    else { setFilter(findParam); nav("/settings", { replace: true }); }
  }, [findParam, role, hostedNow, demoNow, billingOn, nav]);
  // a link that names a card lands on it. The card may be waiting for its
  // own read, so the scroll is tried again shortly after.
  useEffect(() => {
    if (!cardParam) return;
    const go = () => document.getElementById("card-" + cardParam)
      ?.scrollIntoView({ block: "start" });
    const a = window.setTimeout(go, 0);
    const b = window.setTimeout(go, 500);
    return () => { window.clearTimeout(a); window.clearTimeout(b); };
  }, [cardParam, secParam, role]);

  // One-shot flag: a FAILED auto-save must snap the form back to server
  // truth once the refetch lands. The seed effect otherwise only fires
  // while form is null, so without this a rejected change stays on screen
  // looking saved — and gating on the flag (not seeding on every fetch)
  // is what keeps routine background refetches from clobbering a form
  // someone is mid-edit in.
  const emailResync = useRef(false);
  useEffect(() => {
    if (q.data && (form === null || emailResync.current)) {
      emailResync.current = false;
      const d = q.data;
      setForm({
        recipients: d.email_recipients ?? [],
        muted: d.email_muted ?? [],
        sched: schedOf(d.email_schedule),
      });
    }
    // dataUpdatedAt is a dep because a rejected save refetches UNCHANGED
    // data — React Query's structural sharing then hands back the same
    // q.data reference and the effect would never re-run on it.
  }, [q.data, q.dataUpdatedAt, form]);

  // The Budget page owns budgets, so email is all this form carries
  // (settingsSave bodies are partial anyway).
  // AUTO-SAVE: a change IS the save — adds, removes,
  // mutes and cadence toggles post as they happen; there is no Save
  // button to remember. Each mutate posts ONLY the fields that edit
  // changed. The form is seeded once and not re-seeded on a refetch, so
  // every other field in it is a copy from when the page opened; posted
  // along with an unrelated edit, the schedule or zone would put back a
  // change made on another device, and the mute list would undo a
  // member's own "turn off for me". An error refetches so the controls
  // snap back to server truth instead of showing a change that didn't
  // take. The mobile screen posts the same shapes (pure.recipientEditBody).
  type EmailForm = NonNullable<typeof form>;
  // a schedule edit's form copy from just before it, by the body it posts
  const schedBase = useRef(new WeakMap<object, Sched>());
  const saveEmail = useMutation({
    // saveSettings seeds ["settings"] with the view the server returns, so
    // the recipient badges flip on the response instead of a second fetch.
    mutationFn: async (body: Record<string, unknown>) => {
      const base = schedBase.current.get(body);
      if (!base) return saveSettings(qc, body);
      const cur = await api.settings();
      const live = schedOf(cur.email_schedule);
      // the basis carries the schedule the edit was laid over — filled in
      // like the form, so a default the form shows is not read as a change
      return saveSettings(qc, { ...body, email_schedule:
        rebaseSched(body.email_schedule as Sched, base, live) },
        { ...cur, email_schedule: live });
    },
    // one save at a time: each edit's read of the stored schedule must
    // see the edit before it
    scope: SETTINGS_SAVES,
    // what the schedule was BEFORE the write, so success can tell a
    // recipient edit (moves nothing else) from a cadence change (moves
    // the verdict and the calendar)
    onMutate: () => {
      const s = qc.getQueryData<SettingsData>(["settings"]);
      return { sched: JSON.stringify(s?.email_schedule ?? null) };
    },
    onSuccess: (v, body, prev) => {
      setNotice({ text: "Saved." });
      // the lists this save posted are now the server's: take them back
      // from the reply, so the next edit starts from what is stored (the
      // mute list especially, which may hold another member's opt-out)
      const recips = "email_recipients_added" in body
        || "email_recipients_removed" in body;
      const mutes = "email_muted_add" in body || "email_muted_remove" in body;
      if (mutes || recips)
        setForm((f) => f && { ...f,
          ...(recips ? { recipients: v.email_recipients ?? [] } : {}),
          ...(mutes ? { muted: v.email_muted ?? [] } : {}) });
      // the roster's rows say who is on the list (the phone refreshes it
      // the same way): a person just added or taken off must read so
      if (recips) qc.invalidateQueries({ queryKey: ["members"] });
      // show what was stored, keeping any edit made since this one went out
      if (schedBase.current.has(body))
        setForm((f) => f && { ...f, sched: rebaseSched(
          f.sched, body.email_schedule as Sched, schedOf(v.email_schedule)) });
      if (JSON.stringify(v.email_schedule ?? null) !== prev?.sched) {
        qc.invalidateQueries({ queryKey: ["today"] });
        qc.invalidateQueries({ queryKey: ["calendar"] });
      }
    },
    onError: (e) => {
      setNotice({ text: errText(e), bad: true });
      emailResync.current = true;
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
  });
  const applyEmail = (next: EmailForm, removal?: Record<string, unknown>) => {
    // a newer edit supersedes a pending snap-back — its own save decides
    // again, so a stale refetch must not overwrite what was just typed
    emailResync.current = false;
    const prev = form;
    setForm(next);
    if (!prev) return;
    const low = (xs: string[]) => xs.map((x) => x.toLowerCase());
    const same = (a: string[], b: string[]) =>
      a.length === b.length && a.every((x, i) => x === b[i]);
    const body: Record<string, unknown> = {};
    if (!same(prev.recipients, next.recipients)) {
      // only the addresses this edit added or took off, never the whole
      // list: the form is a copy from when the page opened, and posted
      // whole it would drop an address another device added since. The
      // server applies these to the stored list.
      const had = new Set(low(prev.recipients));
      const has = new Set(low(next.recipients));
      const on = next.recipients.filter((r) => !had.has(r.toLowerCase()));
      const off = prev.recipients.filter((r) => !has.has(r.toLowerCase()));
      if (on.length) body.email_recipients_added = on;
      if (off.length) Object.assign(body,
        { email_recipients_removed: off }, removal);
    }
    if (!same(low(prev.muted), low(next.muted))) {
      // the toggle, applied to the freshest stored list rather than to the
      // form's copy, so a mute set since the page opened survives
      const was = new Set(low(prev.muted));
      const now = new Set(low(next.muted));
      const on = [...now].filter((m) => !was.has(m));
      const off = [...was].filter((m) => !now.has(m));
      if (on.length) body.email_muted_add = on;
      if (off.length) body.email_muted_remove = off;
    }
    if (JSON.stringify(prev.sched) !== JSON.stringify(next.sched)) {
      body.email_schedule = next.sched;
      schedBase.current.set(body, prev.sched);
    }
    if (Object.keys(body).length) saveEmail.mutate(body);
  };
  // Removing a member takes their address off the mail list server-side;
  // the email form must reload from that, or its next save would carry
  // the removed address straight back.
  const onMemberRemoved = () => {
    emailResync.current = true;
    qc.invalidateQueries({ queryKey: ["settings"] });
  };
  // "Send today's email now" lives with Notifications, not with the sync:
  // it belongs beside the list of people it goes to.
  // Same recipients rules as the scheduled send;
  // forces the email channel, never SMS/push, never the heartbeat.
  const sendNow = useMutation({
    mutationFn: api.jobsEmail,
    onSuccess: (r) => setNotice({ text: `Sent to your recipients: ${r.subject}` }),
    onError: (e) => setNotice({ text: errText(e), bad: true }),
  });

  // a failed first read ends in the failed line, not in "loading…" forever
  // (the form is seeded only from an answer, so it stays null after one)
  if (q.data === undefined && q.isError)
    return (<><h1>Settings</h1><FailedLine q={q} what="settings" /></>);
  if (q.isPending || form === null)
    return <div className="centered"><span className="mut">loading…</span></div>;

  const hosted = !!meQ.data?.hosted;
  const viewer = isViewer(meQ);
  const owner = isOwner(meQ);
  // The demo instance is READ-ONLY: its credentials are shared and printed
  // publicly, so one visitor's edit would reconfigure the instance for
  // everyone after them. Rather than lock cards one by one (a per-card
  // DemoLock keeps missing new cards as they are added),
  // the whole page is greyed out under a single banner — and the server
  // refuses every settings write regardless, so this can't drift out of
  // being true.
  const demo = !!meQ.data?.demo;
  // Who has which section and which card is the shared table's answer
  // (settingsIndex): a view-only person has their own account, their own
  // notices and a theme; a member adds the household and how charges read;
  // the owner has everything this instance has. Every card left out would
  // 403 on save, and a settings field that quietly does nothing is worse
  // than one that is not there.
  const where = { hosted, demo, addon: billingOn && !!ext.account,
                  features: meQ.data?.features };
  const cards = new Set(entriesFor(role, where, "web")
    .map((e) => `${e.screen}/${e.card}`));
  const ids = screensFor(role, where, "web", ext.account?.label)
    .map((sc) => sc.id as string);
  // Searching lists what matched — "Section › Card" — and each result opens
  // its section at that card. The words are the shared table's, so a
  // search finds the same thing on the phone, and never a card this
  // person does not have.
  const searching = filter.trim() !== "";
  const hits = searching
    ? searchSettings(filter, role, where, "web", ext.account ?? undefined)
    : [];
  const secShow: Record<string, boolean> = Object.fromEntries(
    ids.map((id) => [id, !searching || hits.some((x) => x.screen === id)]));
  // A URL naming a section this person does NOT have — /settings/billing on
  // a self-hosted server, /settings/banks for a member — must not silently
  // render a different section while the address bar goes on claiming the
  // first one. Say so instead; the link is usually from a doc or an old
  // bookmark.
  const missingSec = !!secParam && !ids.includes(secParam)
    && !oldSec(secParam);
  const active = secParam && ids.includes(secParam) ? secParam
                 : missingSec ? "" : narrow ? "" : ids[0];
  const secOn = (id: string) => !searching && id === active;
  // said on every branch of the page — an owner following an old link to
  // /settings/billing on a self-hosted server got a blank body
  const known = SECS.find((x) => x.id === secParam);
  const missingNote = missingSec && (
    <div className="note" style={{ marginTop: 0 }}>
      {known
        ? <>You don't have <b>{known.label}</b> settings here —{" "}
            {owner ? "this server has none." : "the owner manages them."}</>
        : <>There is no <b>{secParam}</b> settings section.</>}
      {" "}Pick one from the list.
    </div>
  );

  // Left-list subtitles: current state, read off data already loaded — never
  // a second request, and never a guess. A section with nothing honest to
  // say gets no subtitle rather than a vague one.
  // a removed link the household has since linked again is history, not
  // a connection (it is listed once, under Banks & data, to forget)
  const nConn = (connQ.data?.connections ?? []).filter((c) => !c.replaced)
    .length;
  // A connection that stopped working is the page's most actionable fact,
  // so it must not be reachable only by opening the section. It renders
  // amber here AND at the top of the section that owns it — findable from
  // anywhere without a floating banner that could appear over any section.
  // the server's count — the header chip and the phone read the same one
  const nBad = connQ.data?.attention ?? 0;
  // who the daily email reaches — the owner's to read, like the schedule
  const dailyReach = q.data.email_reach?.daily;
  const nUsers = membersQ.data?.users?.length ?? 0;
  const nInv = (invitesQ.data?.invites ?? []).length;
  // null until the passkey list has answered: an unread list is not "no
  // passkeys", and must not raise "no 2FA or passkey"
  const nKeys = passkeyQ.data ? passkeyQ.data.passkeys.length : null;
  const twoFA = !!meQ.data?.totp_enabled;

  // A subtitle may state a PROBLEM, which is what turns this list into the
  // page's status board. `warn` marks the ones that do.
  const summary: Record<string, { text: string; warn?: boolean } | undefined> = {
    // A delivery failure visible only inside this section would be in the
    // one place nobody looks, since the symptom is "no mail arrived". It
    // states itself here instead.
    email: meQ.data?.email_delivery
      ? { text: meQ.data.email_delivery.state === "complained"
                ? "reported as spam — paused" : "not arriving — paused",
          warn: true }
      // the household's schedule and recipients are the owner's to read;
      // anyone else is told about their own daily email, never a default
      // who actually receives it is the server's answer (notify/reach):
      // "nobody receiving it" when every address is muted and no device
      // takes the push
      : owner ? (dailyReach
          ? { text: dailyReach.text, warn: dailyReach.warn } : undefined)
      : (() => {
          const mine = myEmailSubtitle(meQ.data, q.data);
          return mine ? { text: mine } : undefined;
        })(),
    banks: connQ.data
      ? (nBad ? { text: `${nConn} linked · ${nBad} need${nBad === 1 ? "s" : ""} attention`, warn: true }
         : { text: nConn ? `${nConn} linked` : "nothing linked" })
      : undefined,
    billing: ext.account?.summary?.(meQ.data?.plan),
    // what is wrong there, when something is: a webhook the app switched
    // off, or a failing check on a server the owner runs
    advanced: (() => {
      const off = (hooksQ.data?.webhooks ?? [])
        .filter((w) => w.disabled_reason).length;
      if (off) return { text: `${off} webhook${off === 1 ? "" : "s"} `
                              + "switched off", warn: true };
      if (doctorQ.data && !doctorQ.data.ok) {
        const n = doctorQ.data.checks.filter((c) => !c.ok).length;
        return { text: `${n} check${n === 1 ? "" : "s"} failing`, warn: true };
      }
      return undefined;
    })(),
    household: membersQ.data
      ? { text: `${nUsers} ${nUsers === 1 ? "person" : "people"}`
                + (nInv ? ` · ${nInv} invited` : "") }
      : undefined,
    display: viewer ? undefined
      : { text: "web opens on " + (WEB_HOMES.find(
          ([r]) => r === (q.data.home_web || "/"))?.[1] ?? "Today") },
    // No second factor AT ALL is a problem worth saying out loud, in the
    // one place someone scanning their setup will see it. A passkey IS a
    // second factor — password + passkey is the model working as intended,
    // so it must not read as a warning.
    // a self-hosted server has no passkeys, so two-step is the whole answer
    security: meQ.data && !meQ.data.hosted
      ? (twoFA ? { text: "two-step sign-in on" }
               : { text: "two-step sign-in off", warn: true })
      : meQ.data
      ? (twoFA
         ? { text: `two-step sign-in on${nKeys ? ` · ${nKeys} passkey${nKeys > 1 ? "s" : ""}` : ""}` }
         : nKeys
           ? { text: `${nKeys} passkey${nKeys > 1 ? "s" : ""}` }
           : nKeys === 0 ? { text: "no two-step sign-in or passkey",
                             warn: true }
           // the passkey list did not answer: nothing is claimed
           : undefined)
      : undefined,
  };

  // The list and the body are two panes on a desktop and two screens on a
  // phone: there, the list stands alone until you pick something, and the
  // body replaces it behind a back link.
  // The search box lives in the list pane, so on a phone the list has to
  // survive typing in it. Were `searching` alone to decide, it would flip
  // true on the first keystroke and unmount the pane holding the focused
  // input — one character in, the box vanishes and the keyboard closes.
  // Keep the list up while a search is running, with the results under
  // it; the body pane waits until a section is picked.
  const showSide = !narrow || !active || searching;
  const showBody = !narrow || (active !== "" && !searching);
  const side = (
    <SettingsSide items={SECS.filter((x) => ids.includes(x.id))}
                  show={secShow} active={searching ? "" : active}
                  summary={summary} top={topOff}
                  filter={filter} setFilter={setFilter}
                  onPick={() => { setFilter(""); window.scrollTo(0, 0); }} />
  );
  const back = narrow && !searching && (
    <Link className="setback" to="/settings"
          onClick={() => setFilter("")}>‹ All settings</Link>
  );
  const results = searching && (
    <div className="card" data-sec="results">
      <h2>Results</h2>
      {hits.map((x) => (
        <div key={`${x.screen}/${x.card}/${x.title}`} className="setrow">
          <Link to={settingsTo(x.screen, x.card)}
                onClick={() => setFilter("")}>{x.title}</Link>
        </div>))}
      {hits.length === 0
        && <NoHits tries={searchSuggestions(role, where, "web")} />}
    </div>
  );

  // The shared demonstration login (an owner whose password is handed out)
  // is refused every change to the login itself and every grant that
  // would outlive it. Those cards render switched off in place, each with
  // the refusal's own sentence, rather than as buttons that can only 403.
  const lockLogin = sharedLock(meQ.data, "login");
  const lockGrant = sharedLock(meQ.data, "grant");

  // the card patches ["me"] from the response; what a login rotation ALSO
  // empties are these lists, and they live on this same page
  const afterEmailChanged = () => {
    qc.invalidateQueries({ queryKey: ["sessions"] });
    qc.invalidateQueries({ queryKey: ["passkeys"] });
    qc.invalidateQueries({ queryKey: ["devices"] });
    qc.invalidateQueries({ queryKey: ["tokens"] });
    qc.invalidateQueries({ queryKey: ["invites"] });
    invalidateAfterRotation(qc);
  };

  return (
    <SecHeadingShown.Provider value={narrow}>
    <CardsShown.Provider value={cards}>
      <h1>Settings</h1>
      {/* settings kept from before a refresh that failed */}
      <StaleLine query={q} />
      {viewer && (
        <p className="mut">You have view-only access — the owner manages
          the household's settings.</p>)}
      {q.data?.outbound_paused && (
        <OutboundPausedBanner p={q.data.outbound_paused}
          canResume={owner && !lockGrant} lock={owner ? lockGrant : null}
          onResumed={() => { qc.invalidateQueries({ queryKey: ["settings"] });
                             invalidateAiRoute(qc); }}
          onError={(text) => setNotice({ text, bad: true })} />
      )}
      {demo && (
        <div className="note" style={{ borderColor: "var(--amber)",
              color: "var(--amber)" }}>
          <b>Demo instance — settings are read-only.</b> Everything here is
          shown exactly as the real app renders it, but nothing can be
          changed: the login is shared, so a change would follow the next
          visitor. Explore freely; the data is synthetic.
        </div>
      )}
      {notice && <Note tone={notice.bad ? "bad" : "good"}
                      onDismiss={() => setNotice(null)}>{notice.text}</Note>}
      <div className="setpane">
      {showSide && side}
      {narrow && results}
      {showBody && (
      <div className="setbody">
      {back}
      {!narrow && results}
      {missingNote}
      <fieldset disabled={demo} style={demo
          ? { border: 0, margin: 0, padding: 0, opacity: 0.55 }
          : { border: 0, margin: 0, padding: 0 }}>

      {/* ---- Your account: the login, and the way out */}
      <Sec id="security" show={secOn("security")}>
      {/* the confirm-your-email card lives on Notifications alone: the
          mail it holds up is that section's subject, and one card in two
          places read as two things to do */}
      <At sec="security" card="email">
      <DemoLock on={demo} shared={lockLogin}>
      <EmailCard current={meQ.data?.email}
                 pending={meQ.data?.pending_email ?? null}
                 pendingUntil={meQ.data?.pending_email_expires_at ?? null}
                 onChanged={afterEmailChanged} />
      </DemoLock>
      </At>
      <At sec="security" card="password">
      <DemoLock on={demo} shared={lockLogin}>
      <PasswordCard />
      </DemoLock>
      </At>
      <At sec="security" card="totp">
      <DemoLock on={demo} shared={lockLogin}>
      <TwoFactorCard />
      </DemoLock>
      </At>
      <At sec="security" card="passkeys">
      <DemoLock on={demo} shared={lockLogin}>
      <PasskeysCard />
      </DemoLock>
      </At>
      {/* demo: shared account → the list is other visitors' browsers and
          activity; not in the table there, and empty from the API */}
      <At sec="security" card="sessions">
      <SessionsCard />
      </At>
      <At sec="security" card="support">
      <DemoLock on={demo} shared={lockGrant}>
      <SupportAccessCard owner={owner} />
      </DemoLock>
      </At>
      <At sec="security" card="about">
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>About</h2>
        <p className="mut" style={{ margin: 0 }}>
          Signed in as <b>{meQ.data?.email}</b> ·{" "}
          {ROLE_WORDS[meQ.data?.role ?? ""] ?? meQ.data?.role}
          {hosted ? "" : " · self-hosted server"}</p>
      </div>
      </At>
      {/* the owner deletes the account; anyone else leaves the household,
          which removes THEIR login and nothing else */}
      <At sec="security" card="exit">
      <DemoLock on={owner && demo} shared={lockLogin}>
      {owner ? <DeleteAccountCard owner /> : <LeaveHouseholdCard />}
      </DemoLock>
      </At>
      </Sec>

      {/* ---- Notifications: what reaches whom, and when */}
      <Sec id="email" show={secOn("email")}>
      {/* before anything about WHAT we send, the answer to whether
          it is arriving. Rendered only when it is not — a permanent "mail
          is fine" badge would be a claim we cannot honestly make (a relay
          accepting a message is not a person reading it), and the section
          should be quiet when there is nothing wrong. */}
      {meQ.data?.email_delivery && (
        <DeliveryProblemCard state={meQ.data.email_delivery}
                             email={meQ.data.email} />)}
      {/* a fresh signup's address is unconfirmed, and hosted mail goes to
          confirmed addresses only — the way to a fresh link sits with the
          schedule it holds up, from day one (the top banner waits) */}
      {!meQ.data?.email_delivery && (
        <VerifyEmailCard me={meQ.data}>
          Household email reaches you once the address is confirmed.
        </VerifyEmailCard>)}
      {/* every role, the owner included: whether household email and push
          reach ME. WHO else the household's mail goes to, and when, is the
          owner's — the recipient list is a door out of the instance. */}
      <At sec="email" card="mine">
        <MyEmailCard /><MyPushCard />
      </At>
      {!owner && (
        <p className="mut" style={{ marginTop: "1rem" }}>The owner sets when
          household email goes out.</p>)}
      <At sec="email" card="schedule">
      <DemoLock on={demo}>
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Household schedule</h2>
        <p className="mut">When the household's email, push and text
          messages go out.{hosted
            ? <> We send them — there is nothing to set up.</>
            : <> Email needs a mail server: Advanced → Email server
                (SMTP).</>}{" "}
          <Link to="/help?topic=today">How this works</Link></p>
        <div className="field-grid">
          <CadenceEditor sched={form.sched} reach={q.data.email_reach}
            onChange={(sched) => applyEmail({ ...form, sched })} />
        </div>
        {saveEmail.isPending && <span className="sub">saving…</span>}
      </div>
      </DemoLock>
      </At>
      <At sec="email" card="recipients">
      <DemoLock on={demo}>
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Who gets household email and push</h2>
        <p className="mut">Everyone else the household's email goes to:
          the people who sign in, and any other address you add. An address
          that isn't a login gets the email only. Your own copy is under
          My email and push.</p>
        <div className="field-grid">
          {/* not a comma-separated text box: such a list can only tell you
              what you typed — never that an address has never been
              confirmed, or that the provider has been refusing it for three
              days. Those are exactly the facts someone adding a recipient
              needs, because the failure mode here is silence. */}
          <RecipientsEditor
            recipients={form.recipients}
            muted={form.muted}
            status={q.data.email_recipient_status ?? []}
            people={membersQ.data?.users}
            onChange={(recipients) => applyEmail({ ...form, recipients })}
            onMutedChange={(muted) => applyEmail({ ...form, muted })}
            addLock={lockGrant} />
        </div>
        <EmailPrefsGrid
          status={outsideStatus(q.data.email_recipient_status ?? [],
                                form.recipients, membersQ.data?.users)}
          sending={{ daily: form.sched.daily.on,
                     monthly: form.sched.monthly.on,
                     yearly: form.sched.yearly.on }}
          onError={(text) => setNotice({ text, bad: true })} />
        <MemberNotices sending={{ daily: form.sched.daily.on,
                                  monthly: form.sched.monthly.on,
                                  yearly: form.sched.yearly.on }}
          onAdd={lockGrant ? undefined : (email) => applyEmail(
            { ...form, recipients: [...form.recipients, email] })}
          recipients={form.recipients}
          invites={q.data.email_recipient_status ?? []}
          onUnlist={(email, last) => applyEmail({ ...form,
            recipients: form.recipients.filter(
              (x) => x.trim().toLowerCase() !== email.trim().toLowerCase()) },
            // the confirm said others stay on the list: if another device
            // emptied the rest meanwhile, the server changes nothing
            last ? undefined : { only_if_recipients_remain: true })} />
      </div>
      </DemoLock>
      </At>
      <At sec="email" card="sms">
      <DemoLock on={demo}>
      <NotifyCard part="sms" title="Text messages"
        lead="The household's one number for text messages. Household
              schedule decides which of them are sent as a text." />
      </DemoLock>
      </At>
      <At sec="email" card="testpush">
      <NotifyCard part="push" title="Send a test push"
        lead="Goes to every phone and browser registered in the
              household." />
      </At>
      <At sec="email" card="sendnow">
      <DemoLock on={demo}>
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Send today's email now</h2>
        <p className="mut">Sends today's email to everyone who gets
          household email, without waiting for the scheduled time. No push
          and no text message goes with it, and the scheduled email is
          still sent.</p>
        <button disabled={sendNow.isPending || !!lockGrant}
                title={lockGrant ?? undefined}
                onClick={() => confirmThen("sendNow", {},
                                           () => sendNow.mutate())}>
          {sendNow.isPending ? "sending…" : "Send today's email now"}
        </button>
      </div>
      </DemoLock>
      </At>
      </Sec>

      {/* ---- Household: who signs in, whose money, which clock */}
      <Sec id="household" show={secOn("household")}>
      <At sec="household" card="family">
      <DemoLock on={demo} shared={lockGrant}>
      <FamilyCard onMemberRemoved={onMemberRemoved} />
      </DemoLock>
      </At>
      <At sec="household" card="people">
      <DemoLock on={demo} shared={lockGrant}>
      <PeopleCard />
      </DemoLock>
      </At>
      <At sec="household" card="timezone">
      <DemoLock on={demo}>
      <TimeZoneCard />
      </DemoLock>
      </At>
      {/* a member may run a sync, and has no Banks & data screen to do it
          from; the owner's button is there */}
      <At sec="household" card="sync">
      <DemoLock on={demo}>
      <MaintenanceCard onDone={() => {
        qc.invalidateQueries({ queryKey: ["accounts"] });
        qc.invalidateQueries({ queryKey: ["connections"] });
      }} />
      </DemoLock>
      </At>
      <At sec="household" card="activity"><ActivityCard /></At>
      {/* cards an add-on mounts in the household section belong to the
          owner: the server refuses anyone else, so a member or viewer
          shown one would only ever get an error — mobile also mounts them
          for the owner only */}
      {owner && ext.householdCards.map((Card, i) => (
      <DemoLock key={i} on={demo} shared={lockGrant}>
      <Card />
      </DemoLock>
      ))}
      </Sec>

      {/* ---- Banks & data: where the money comes from, and taking it out */}
      <Sec id="banks" show={secOn("banks")}>
      <At sec="banks" card="conn">
      <DemoLock on={demo}>
      <ConnectionsCard part="accounts" data={q.data} hosted={hosted}
        onSaved={() => {
          setNotice({ text: "Connection settings updated." });
          // the card patches or refetches ["settings"] itself, per action
          qc.invalidateQueries({ queryKey: ["connections"] });
        }} />
      </DemoLock>
      </At>
      <At sec="banks" card="sources">
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Where your bank data comes from</h2>
        {/* The aggregator runs under the platform's credentials and /api
            refuses a tenant's own keys, so the page must not offer the
            buttons — otherwise the only way to learn that is to fill in
            the form and be told 403. */}
        <p className="mut" style={{ margin: 0 }}>Your banks connect through
          the provider this service uses — there are no keys to add. Link a
          bank from <Link to="/accounts">Accounts</Link>.{" "}
          <Link to="/help?topic=accounts">How this works</Link></p>
      </div>
      </At>
      <At sec="banks" card="sync">
      <DemoLock on={demo}>
      <MaintenanceCard onDone={() => {
        qc.invalidateQueries({ queryKey: ["accounts"] });
        qc.invalidateQueries({ queryKey: ["connections"] });
        qc.invalidateQueries({ queryKey: ["today"] });
      }} />
      </DemoLock>
      </At>
      {/* the plan may not include the cross-check; the server refuses the
          setting then, so the box is not offered */}
      {meQ.data?.features?.plaid_recurring !== false && (
      <At sec="banks" card="plaidrecurring">
      <DemoLock on={demo}>
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Check bills with Plaid too</h2>
        <div className="sub" style={{ margin: ".2rem 0 .5rem" }}>
          Plaid detects recurring charges across every spelling of a
          merchant, with more history than this instance may have. Each
          nightly pass offers what it finds as bill proposals beside our
          own — never applied without you.
        </div>
        <label className="check">
          <input type="checkbox"
            checked={switches.on("plaid_recurring", q.data.plaid_recurring)}
            onChange={(e) => switches.set("plaid_recurring", e.target.checked)} />
          Cross-check bills against Plaid's recurring streams
        </label>
      </div>
      </DemoLock>
      </At>)}
      {/* off when the operator opted out of the billed Plaid products */}
      {meQ.data?.features?.enrich !== false && (
      <At sec="banks" card="enrich">
      <DemoLock on={demo}>
      <EnrichCard />
      </DemoLock>
      </At>)}
      <At sec="banks" card="export">
      <DataExportCard part="zip" />
      </At>
      <At sec="banks" card="continuity">
      <DemoLock on={demo}>
      <ContinuityCard />
      </DemoLock>
      </At>
      <At sec="banks" card="invest">
      <DemoLock on={demo}>
      <InvestmentFeesCard data={q.data} />
      </DemoLock>
      </At>
      </Sec>

      {/* ---- App & display: how the app looks and opens */}
      <Sec id="display" show={secOn("display")}>
      <At sec="display" card="theme"><ThemeCard /></At>
      <At sec="display" card="home"><HomePageCard /></At>
      <At sec="display" card="logos">
      <div className="card" style={{ marginTop: "1rem" }}>
        <label className="check">
          <input type="checkbox"
            checked={switches.on("merchant_logos", q.data.merchant_logos)}
            onChange={(e) => {
              // the avatars flip on the tap too, not only the box
              patchQuery<Me>(qc, ["me"], { merchant_logos: e.target.checked });
              switches.set("merchant_logos", e.target.checked);
            }} />
          Show store logos <span className="mut">— on the ledger,
            merchants, spending and accounts; off for a plainer look
            (the daily email never carries images)</span>
        </label>
      </div>
      </At>
      {/* Rules and Merchants are pages of their own; Settings points at
          them rather than holding a second copy of each */}
      <At sec="display" card="categorize">
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Categories &amp; merchants</h2>
        <p className="mut">How a charge gets its category, and what each
          store is called.</p>
        <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap" }}>
          <Link className="btn" to="/rules">Category rules</Link>
          <Link className="btn" to="/merchants">Merchants</Link>
        </div>
      </div>
      </At>
      {/* the guided walkthrough starts by connecting a bank and ends at
          the server's mail settings — both the owner's */}
      <At sec="display" card="wizards"><GuidedSetupCard /></At>
      <At sec="display" card="feedback">
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Feedback page</h2>
        <p className="mut" style={{ marginBottom: ".5rem" }}>The Feedback
          &amp; bug reports page sends feedback and bug reports to the
          maintainer, with the system-health bundle attached. Turn it
          off to hide the page.</p>
        <label className="check">
          <input type="checkbox"
            checked={switches.on("feedback_enabled", q.data.feedback_enabled)}
            onChange={(e) => switches.set("feedback_enabled", e.target.checked)} />
          Show the Feedback &amp; bug reports page
        </label>
      </div>
      </At>
      </Sec>

      {/* ---- Advanced: other programs, and running your own server */}
      <Sec id="advanced" show={secOn("advanced")}>
      <p className="mut" style={{ marginTop: 0 }}>
        {SCREENS.find((sc) => sc.id === "advanced")?.helper}</p>
      <At sec="advanced" card="ai">
      {/* the llm_* keys are demo-door keys — the server
          403s them, so show the card disabled-in-place like SMTP */}
      <DemoLock on={demo} shared={lockGrant}>
      <LlmCard data={q.data} hosted={hosted} onSaved={() => {
        // the card seeds ["settings"] from the save response itself
        setNotice({ text: "AI settings saved." });
      }} />
      </DemoLock>
      </At>
      <At sec="advanced" card="tokens">
      <DemoLock on={demo} shared={lockGrant}>
      <ScriptTokensCard />
      </DemoLock>
      </At>
      <At sec="advanced" card="webhooks">
      <DemoLock on={demo} shared={lockGrant}>
      <WebhooksCard />
      </DemoLock>
      </At>
      <At sec="advanced" card="readtokens">
      <DemoLock on={demo} shared={lockGrant}>
      <ScriptTokensCard scope="read" />
      </DemoLock>
      </At>
      <At sec="advanced" card="endpoints">
      <EndpointsCard />
      </At>
      <At sec="advanced" card="keys">
      <DemoLock on={demo}>
      <ConnectionsCard part="keys" data={q.data} hosted={hosted}
        onSaved={() => {
          setNotice({ text: "Connection settings updated." });
          qc.invalidateQueries({ queryKey: ["connections"] });
        }} />
      </DemoLock>
      </At>
      {/* Hosted sends the mail. /api 403s the smtp_* group and withholds
          it from GET, so there is nothing to render and nothing to render
          it from. */}
      <At sec="advanced" card="smtp">
      <DemoLock on={demo} shared={lockGrant}>
      <SmtpCard data={q.data} onSaved={() => {
        setNotice({ text: "Email server settings saved." });
        // the card seeds ["settings"] from the save response itself; the
        // mail-delivery health check is the one other thing that moved
        qc.invalidateQueries({ queryKey: ["doctor"] });
      }} />
      </DemoLock>
      </At>
      {/* credentials bundle is a SELF-HOST migration tool — hosted owns
          the providers, so there is nothing of the user's to bundle and
          the card would only invite confusion */}
      <At sec="advanced" card="move">
      <DemoLock on={demo} shared={lockGrant}>
      <ConnectionsBackupCard onImported={() => {
        setNotice({ text: "Connections imported — run a sync to pull accounts." });
        // restores provider config and bank links, and nothing the ledger
        // reads until the sync it asks for — so only those move (the
        // restored config can carry AI routes)
        qc.invalidateQueries({ queryKey: ["settings"] });
        qc.invalidateQueries({ queryKey: ["connections"] });
        qc.invalidateQueries({ queryKey: ["accounts"] });
        invalidateAiRoute(qc);
      }} />
      </DemoLock>
      </At>
      {/* System health is a page of its own; Settings links to it and says
          what it found, rather than running a second copy of its checks */}
      <At sec="advanced" card="system">
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>System health</h2>
        <p className="mut">Checks on the server you run: the database, the
          sync, mail delivery, scripts.{" "}
          {doctorQ.data && (doctorQ.data.ok
            ? <b>All checks passing.</b>
            : <b style={{ color: "var(--amber)" }}>
                {doctorQ.data.checks.filter((c) => !c.ok).length} failing.
              </b>)}</p>
        <Link className="btn" to="/doctor">Open System health</Link>
      </div>
      </At>
      <At sec="advanced" card="dump">
      <DataExportCard part="dump" />
      </At>
      </Sec>

      {AccountCard && (
      <Sec id="billing" show={secOn("billing")}>
      <At sec="billing" card="account">
      <DemoLock on={demo}>
      <AccountCard />
      </DemoLock>
      </At>
      </Sec>
      )}

      </fieldset>
      </div>)}
      </div>
    </CardsShown.Provider>
    </SecHeadingShown.Provider>
  );
}

/** "Take off the list", asked in words read from a FRESH copy of the
 *  list: the copy on screen may be from before another device took the
 *  other addresses off, and then the question would say others stay on
 *  it while the removal empties it (and an empty list mails everyone who
 *  signs in). A read that fails falls back to the copy on screen — the
 *  server still refuses a removal that would empty the list after a
 *  question that said it would not. */
async function unlistFresh(
    qc: ReturnType<typeof useQueryClient>, email: string,
    recipients: string[],
    invites: NonNullable<SettingsData["email_recipient_status"]>,
    onUnlist: (email: string, last: boolean) => void): Promise<void> {
  let list = recipients, status = invites;
  try {
    const v = await qc.fetchQuery({ queryKey: ["settings"],
                                    queryFn: api.settings, staleTime: 0 });
    list = v.email_recipients ?? [];
    status = v.email_recipient_status ?? invites;
  } catch { /* the copy on screen; the server holds the rule */ }
  const on = listedMember(list, email, status);
  if (!on.listed) return;      // already off, from somewhere else
  confirmThen("unlistMember", { name: email, last: on.last },
              () => onUnlist(email, on.last));
}

/** A member's notices as the owner sees them, under the mail list: the
 *  same switches the member's own "My email and push" writes, so a change
 *  on either side shows on the other. */
function MemberNotices({ sending, onAdd, recipients, invites, onUnlist }: {
  sending: Partial<Record<string, boolean>>;
  // puts a person who signs in on the mail list; absent when adding a
  // destination is refused (the shared demonstration login)
  onAdd?: (email: string) => void;
  // the mail list and each address's invitation, for the people on it:
  // one of them can be taken off the list or sent the invitation again
  // here, where their row is (settingsIndex listedMember)
  recipients: string[];
  invites: NonNullable<SettingsData["email_recipient_status"]>;
  // `last`: the confirm, read from a fresh copy of the list, said theirs
  // was the only address on it
  onUnlist: (email: string, last: boolean) => void;
}) {
  const qc = useQueryClient();
  const again = useInviteResend();
  const members = useQuery({ queryKey: ["members"], queryFn: api.members });
  const status = useQuery({ queryKey: ["notify"], queryFn: api.notifyStatus });
  const notify = useMutation({
    mutationFn: (v: { id: string } & Parameters<typeof api.memberNotify>[1]) =>
      api.memberNotify(v.id, v),
    onSuccess: (r, v) => {
      qc.setQueryData<{ users: Member[]; assignable_roles: string[] }>(
        ["members"], (old) => old && { ...old, users: old.users.map((u) =>
          u.id === v.id ? { ...u, notify: r.notify } : u) });
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (e) => window.alert(errText(e)) });
  if (members.data === undefined)
    return members.isError
      ? <FailedLine q={members} what="the people who sign in" /> : null;
  // an added address is mailed only after it accepts an invitation, which
  // a server with no public address cannot send — the Add box refuses
  // then, and so does this button
  const add = status.data && !status.data.invites_need_base_url
    ? onAdd : undefined;
  // the roster carries each member's notices for the owner (an older
  // server sends none, and the list stays out)
  // the owner aside: their own copy is "My email and push", and a second
  // set of the same switches here would be a second place to get it wrong
  const rows = members.data.users.filter((u) => u.notify && !u.me);
  if (rows.length === 0) return null;
  return (
    <div style={{ marginTop: ".8rem" }}>
      <h3 style={{ margin: "0 0 .2rem" }}>People who sign in</h3>
      {rows.map((u) => {
        const on = listedMember(recipients, u.email, invites);
        return (
        <div key={u.id} className="notify-row" style={{ padding: ".3rem 0" }}>
          <div>{u.email}
            <span className="mut"> · {ROLE_LABEL[u.role] ?? u.role}</span></div>
          <MemberNotifyRow n={u.notify!} sending={sending}
            busy={notify.isPending && notify.variables?.id === u.id}
            onAdd={add && (() => add(u.email))}
            listed={on} resending={again.resending === u.email}
            onResend={() => again.resend.mutate(u.email)}
            onUnlist={() => void unlistFresh(qc, u.email, recipients,
                                               invites, onUnlist)}
            onChange={(body) => notify.mutate({ id: u.id, ...body })} />
          <span className="sub">Can sign in — remove them under{" "}
            <Link to={settingsTo("household", "family")}>Household</Link>.
          </span>
        </div>);
      })}
      {again.resendMsg && (
        <Note as="p" tone={again.resendMsg.bad ? "bad" : "good"}
              style={{ marginTop: ".3rem" }}
              onDismiss={() => again.setResendMsg(null)}>
          {again.resendMsg.text}</Note>)}
    </div>
  );
}

/** The household's text-message number, or the test push: each its own
 *  card over the same read of what this instance can send. */
function NotifyCard({ part, title, lead }: {
  part: "sms" | "push"; title: string; lead: string;
}) {
  const notify = useQuery({ queryKey: ["notify"], queryFn: api.notifyStatus });
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>{title}</h2>
      <p className="mut">{lead}</p>
      {notify.data === undefined && notify.isError
        ? <FailedLine q={notify} what="the text and push setup" />
        : <NotifyChannels status={notify.data} part={part} />}
    </div>
  );
}

/** The household's time zone: the clock "today", the calendar and every
 *  scheduled send are kept in. It has its own Save because changing it
 *  moves what day it is — the verdict and the calendar are read again. */
function TimeZoneCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const q = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const stored = q.data?.timezone ?? "";
  // "" = follow the server's zone (the server reads "" as clear)
  const [zone, setZone] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const save = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: (timezone: string) => saveSettings(qc, { timezone }),
    onSuccess: () => {
      setZone(null);
      setMsg({ text: "Saved." });
      qc.invalidateQueries({ queryKey: ["me"] });
      qc.invalidateQueries({ queryKey: ["today"] });
      qc.invalidateQueries({ queryKey: ["calendar"] });
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  if (!q.data) return null;
  const value = zone ?? stored;
  const instanceZone = me.data?.instance_timezone ?? "";
  const device = deviceZone();
  const zones = knownZones([value, stored, instanceZone, device]);
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Household time zone</h2>
      {/* A hosted service runs on one clock and its households on many, so
          a 9am there is 2am for a household west of it unless they can say
          where they are. The default is right for a box in your own
          closet. */}
      <p className="mut">The clock your day, your calendar and every
        scheduled email run on. Now:{" "}
        <b>{zoneLine(stored ? zoneLabel(stored) : "",
                     instanceZone ? zoneLabel(instanceZone) : "")}</b>.</p>
      {msg && <Note tone={msg.bad ? "bad" : "good"}
                   onDismiss={() => setMsg(null)}>{msg.text}</Note>}
      <div style={{ display: "flex", gap: ".5rem", alignItems: "center",
                    flexWrap: "wrap" }}>
        <select aria-label="Household time zone" value={value}
                onChange={(e) => setZone(e.target.value)}>
          <option value="">
            {zoneLine("", instanceZone ? zoneLabel(instanceZone) : "")}
          </option>
          {zones.map((z) => <option key={z} value={z}>{zoneLabel(z)}</option>)}
        </select>
        {device && device !== value && (
          <button type="button" onClick={() => setZone(device)}>
            Use this device's ({zoneLabel(device)})
          </button>
        )}
        <button className="pri" disabled={value === stored || save.isPending}
                onClick={() => save.mutate(value)}>
          {save.isPending ? "saving…" : "Save"}</button>
      </div>
    </div>
  );
}

/** Light, dark, or whatever the device uses. The shell owns the theme (its
 *  nav control cycles the same value), so the pick goes through it: the
 *  owner's is the household's and is stored; anyone else's stays in this
 *  browser. */
function ThemeCard() {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [theme, setTheme] = useState<Theme>(
    (readStore("local", "oiko-theme") as Theme) || "auto");
  useEffect(() => {
    const on = (e: Event) => setTheme((e as CustomEvent<Theme>).detail);
    window.addEventListener(THEME_APPLIED, on);
    return () => window.removeEventListener(THEME_APPLIED, on);
  }, []);
  // a person who has never picked here is following the owner's choice
  const own = readStore("local", THEME_OWN_KEY) === "1";
  const following = themeRule(me.data, own).followsHousehold
    && me.data?.role !== "owner";
  // someone who picked for this browser can go back to the household's
  const [, redraw] = useState(0);
  const canFollow = themePick(me.data) === "device" && own;
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Theme</h2>
      <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap" }}>
        {([["light", "Light"], ["dark", "Dark"],
           ["auto", "Match device"]] as [Theme, string][]).map(([t, label]) => (
          <button key={t} className={theme === t ? "pri" : ""}
                  aria-pressed={theme === t}
                  onClick={() => chooseTheme(t)}>{label}</button>))}
      </div>
      <p className="mut" style={{ margin: ".5rem 0 0" }}>
        {themeScopeLine(me.data)}
        {following ? " Until you pick, this browser follows the owner's "
                     + "choice." : ""}</p>
      {canFollow && (
        <button style={{ marginTop: ".5rem" }}
                onClick={() => { followHouseholdTheme(); redraw((n) => n + 1); }}>
          Follow the household</button>)}
    </div>
  );
}

// script tokens — bearer credentials for host-side collector
// scripts. The plaintext exists only in the mint response; shown once.
function EnrichCard() {
  // Plaid Enrich for imported history: what Plaid could still describe,
  // this month's cap, and a button that sends the next batch. Billed per
  // row, so it never runs on its own.
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["enrich-status"], queryFn: api.enrichStatus });
  const [last, setLast] = useState<string | null>(null);
  const run = useMutation({
    mutationFn: () => api.enrichRun(100),
    onSuccess: (r) => {
      setLast(r.error === "already running" ? "An Enrich run is already in progress."
        : r.error ? `Plaid said: ${r.error}`
        : r.cap_hit ? "This month's cap is used up."
        : `Sent ${r.sent}, described ${r.enriched}.`);
      qc.invalidateQueries({ queryKey: ["enrich-status"] });
      qc.invalidateQueries({ queryKey: ["txns"] });
    },
    onError: (e) => setLast(errText(e)),
  });
  const d = q.data;
  // the cap is the only thing on this card that is a setting rather than an
  // action; null draft = untouched, so the box follows the server until the
  // moment someone types in it
  const [capDraft, setCapDraft] = useState<string | null>(null);
  const capValue = capDraft ?? (d ? String(d.cap) : "");
  const capNum = Number.parseInt(capValue, 10);
  const capOk = Number.isFinite(capNum) && capNum >= 0
    && !!d && capNum !== d.cap;
  const saveCap = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: (cap: number) => saveSettings(qc, { plaid_enrich_cap: cap }),
    onSuccess: (_v, cap) => {
      // the box follows the cached status once the draft clears, so the
      // new cap lands in the cache BEFORE the draft goes, or it snaps back
      // to the old number until the refetch; `remaining` is the server's
      // to recompute, hence the refetch still follows
      patchQuery(qc, ["enrich-status"], { cap });
      setCapDraft(null); setLast("Monthly cap saved.");
      qc.invalidateQueries({ queryKey: ["enrich-status"] });
    },
    onError: (e) => setLast(errText(e)),
  });
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <b>Describe imported history with Plaid</b>
      <div className="sub" style={{ margin: ".2rem 0 .5rem" }}>
        Rows from files and other providers have none of Plaid's merchant
        resolution — no logo, no location, no confidence. Plaid Enrich can
        describe them the same way, {" "}
        <b>billed per row</b>, so it runs only when you press the button,
        newest rows first, inside a monthly cap.
      </div>
      {d && (
        <div className="sub" style={{ marginBottom: ".5rem" }}>
          {d.candidates.toLocaleString()} row{d.candidates === 1 ? "" : "s"} still
          undescribed · {d.used.toLocaleString()} of {d.cap.toLocaleString()} used
          this month{!d.plaid_configured && " · Plaid is not configured"}
          {d.awaits_confirm && " · confirm your email address to start"}
        </div>
      )}
      <button className="pri" disabled={!d || !d.plaid_configured
                || d.candidates === 0 || d.remaining === 0 || run.isPending}
              onClick={() => run.mutate()}>
        {run.isPending ? "sending…" : "Describe the next 100 rows"}</button>
      <div className="sub" style={{ marginTop: ".6rem" }}>
        <label>Monthly cap (rows){" "}
          <input type="number" min={0} step={100} value={capValue}
                 onChange={(e) => setCapDraft(e.target.value)}
                 style={{ width: "7rem" }} /></label>{" "}
        <button disabled={!capOk || saveCap.isPending}
                onClick={() => saveCap.mutate(capNum)}>
          {saveCap.isPending ? "saving…" : "Save"}</button>
      </div>
      {last && <div className="sub" style={{ marginTop: ".4rem" }}>{last}</div>}
    </div>
  );
}


function InvestmentFeesCard({ data }: { data: SettingsData }) {
  // The Net Worth page's fee estimate and money-in anchors. A robo-advisor
  // takes its fee out of the balance and exports no fee rows, so the only
  // honest number is an estimate from a rate the household states; and a
  // feed's cost basis is near zero for lots transferred in-kind, so the
  // money actually put in is stated here too. Accounts are named by their
  // last digits because that is all an aggregator reports. Owner-only, as
  // the server is: it refuses these keys from a member's save.
  const qc = useQueryClient();
  // null = untouched, so the rows follow the settings view (a refetch, or
  // another device's save) until someone edits; from the first edit the
  // draft keeps the view it started from, so a refetch cannot throw away
  // rows being typed into and Save can tell which sections were edited.
  // `seen` is the stored sections that view held, which Save sends as the
  // base so a section another device changed since is refused, not lost.
  const [draft, setDraft] = useState<{ base: InvestForm; form: InvestForm;
                                       seen: InvestSeen } | null>(null);
  const form = draft?.form ?? investFormOf(data);
  const setForm = (f: (o: InvestForm) => InvestForm) => setDraft((d) => ({
    base: d?.base ?? investFormOf(data), seen: d?.seen ?? investSeenOf(data),
    form: f(d?.form ?? investFormOf(data)) }));
  const [note, setNote] = useState<{ text: string; bad?: boolean } | null>(
    null);
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) => saveSettings(qc, body),
    scope: SETTINGS_SAVES,
    onSuccess: () => {
      // saveSettings seeded ["settings"], so dropping the draft shows what
      // the server stored (it lowercases names and rounds amounts); the
      // reports that read these keys — fees and the invested-vs-value
      // panels — are the only other things that moved
      setDraft(null);
      setNote({ text: "Saved — the Net Worth page now uses these." });
      qc.invalidateQueries({ queryKey: ["report"] });
    },
    onError: (e) => {
      // another device changed a section this tab edited: drop the draft
      // so the rows follow the settings view again, and fetch the current
      // ones for the person to redo the change on
      if (String(e instanceof Error ? e.message : e)
            .startsWith(`${INVEST_STALE_STATUS}`)) {
        setDraft(null);
        qc.invalidateQueries({ queryKey: ["settings"] });
      }
      setNote({ text: errText(e), bad: true });
    },
  });
  const submit = () => {
    // only the sections edited since the form opened: each one replaces
    // its stored key whole, so an untouched one would put back this tab's
    // copy over anything saved elsewhere since
    const r = investChanges(draft?.base ?? form, form,
                            draft?.seen ?? investSeenOf(data));
    if (!r.ok) { setNote({ text: r.error, bad: true }); return; }
    if (!Object.keys(r.body).length) {
      setDraft(null);
      setNote({ text: "Nothing to save — no changes." });
      return;
    }
    setNote(null);
    save.mutate(r.body);
  };
  const setFee = (i: number, p: Partial<FeeRow>) =>
    setForm((f) => ({ ...f, fees: f.fees.map((r, j) => j === i ? { ...r, ...p } : r) }));
  const setBasis = (i: number, p: Partial<BasisRow>) =>
    setForm((f) => ({ ...f, basis: f.basis.map((r, j) => j === i ? { ...r, ...p } : r) }));
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <b>Investment fees &amp; basis</b>
      <div className="sub" style={{ margin: ".2rem 0 .5rem" }}>
        Used by the Net Worth page. Robo-advisors take their fee out of the
        balance without a fee row, so name the institution and its yearly
        rate and the fee is estimated from the managed balance.
      </div>
      <h3 style={{ margin: ".6rem 0 .3rem" }}>Advisory fees</h3>
      {form.fees.map((r, i) => (
        <div key={i} style={{ display: "flex", gap: ".4rem", flexWrap: "wrap",
                              marginBottom: ".3rem" }}>
          <input placeholder="Institution name contains" value={r.inst}
                 aria-label="Institution name contains"
                 onChange={(e) => setFee(i, { inst: e.target.value })}
                 style={{ flex: "1 1 12rem" }} />
          <label className="sub">Yearly fee %{" "}
            <input inputMode="decimal" placeholder="0.25" value={r.pct}
                   onChange={(e) => setFee(i, { pct: e.target.value })}
                   style={{ width: "5rem" }} /></label>
          <button title="Remove this fee"
                  onClick={() => setForm((f) => ({
                    ...f, fees: f.fees.filter((_r, j) => j !== i) }))}>
            remove</button>
        </div>
      ))}
      <button onClick={() => setForm((f) => ({
                ...f, fees: [...f.fees, { inst: "", pct: "" }] }))}>
        + Add institution</button>
      <div className="sub" style={{ marginTop: ".7rem" }}>
        <label>Fee-free accounts (last characters, comma-separated){" "}
          {/* a numeric pad has no comma or space key, so a phone could
              never type a second account */}
          <input inputMode="text" autoComplete="off" value={form.exempt}
                 placeholder="1234, 5678"
                 onChange={(e) => setForm((f) => ({ ...f, exempt: e.target.value }))}
                 style={{ width: "12rem" }} /></label>
        <div>Self-directed accounts at those institutions that pay no
          advisory fee.</div>
      </div>
      <h3 style={{ margin: "1rem 0 .3rem" }}>Money-in overrides</h3>
      <div className="sub" style={{ marginBottom: ".4rem" }}>
        Where the feed's cost basis is wrong — shares transferred in arrive
        with almost none — state the dollars actually put into the account.
      </div>
      {form.basis.map((r, i) => (
        <div key={i} style={{ display: "flex", gap: ".4rem", flexWrap: "wrap",
                              marginBottom: ".3rem" }}>
          {/* text, not a number pad: some banks' masks carry letters */}
          <input placeholder="Account last characters" value={r.mask}
                 aria-label="Account last characters" inputMode="text"
                 autoComplete="off"
                 onChange={(e) => setBasis(i, { mask: e.target.value })}
                 style={{ width: "9rem" }} />
          <label className="sub">Money in ${" "}
            <input inputMode="decimal" placeholder="0" value={r.amount}
                   onChange={(e) => setBasis(i, { amount: e.target.value })}
                   style={{ width: "8rem" }} /></label>
          <button title="Remove this override"
                  onClick={() => setForm((f) => ({
                    ...f, basis: f.basis.filter((_r, j) => j !== i) }))}>
            remove</button>
        </div>
      ))}
      <button onClick={() => setForm((f) => ({
                ...f, basis: [...f.basis, { mask: "", amount: "" }] }))}>
        + Add account</button>
      <div style={{ marginTop: ".8rem" }}>
        <button className="pri" disabled={save.isPending} onClick={submit}>
          {save.isPending ? "saving…" : "Save"}</button>
      </div>
      {note && (
        <div className="sub" style={{ marginTop: ".4rem",
                                      color: note.bad ? "var(--red)" : undefined }}>
          {note.text}</div>
      )}
    </div>
  );
}

// One card, two scopes. Connections renders the push half (a collector's
// credential); Integrations renders the read half (a scraper's, a sensor's,
// an MCP server's). Same list, same doors; the scope decides which rows
// show and which words explain them.
function ScriptTokensCard({ scope = "push" }: { scope?: TokenScope }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["tokens"], queryFn: api.tokens });
  const [name, setName] = useState("");
  const [fresh, setFresh] = useState<{ name: string; token: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const read = scope === "read";
  // the scripts these tokens feed: how often each is expected, and its
  // stale email, are set on the collectors list — a hosted household's
  // only way there
  const scripts = useQuery({ queryKey: ["doctor-scripts"],
                             queryFn: api.doctorScripts, enabled: !read });
  // a durable credential — the server wants an elevated session, and the
  // request wrapper's sheet collects the proof when it is not
  const minted = useMutation({
    mutationFn: () => api.tokenMint(name.trim(), scope),
    onSuccess: (r) => {
      setErr(null); setFresh({ name: r.name, token: r.token });
      setName("");
      // the mint response IS the new row (minus the plaintext, and never
      // used or revoked yet): append it so the table grows at once, then
      // confirm the list
      const row: ApiToken = { id: r.id, name: r.name, created_at: r.created_at,
        last_used_at: null, revoked_at: null, scope: r.scope ?? scope };
      qc.setQueryData<{ tokens: ApiToken[] }>(["tokens"],
        (old) => old && { tokens: [...old.tokens, row] });
      qc.invalidateQueries({ queryKey: ["tokens"] });
    },
    onError: (e) => setErr(errText(e)),
  });
  const mintOnce = useSingleFlight(minted);
  const revoke = useMutation({
    // identity is the elevation sheet's job; a plain confirm here keeps a
    // stray click from killing a running collector
    mutationFn: (id: string) => {
      if (!window.confirm("Revoke this token? Scripts using it stop working."))
        throw new Error("cancelled");
      return api.tokenRevoke(id);
    },
    // the row leaves the table on the response — the server has already
    // revoked it, and the refetch only confirms
    onSuccess: (_r, id) => {
      removeFromList<{ tokens: ApiToken[] }, ApiToken>(
        qc, ["tokens"], "tokens", (t) => t.id === id);
      qc.invalidateQueries({ queryKey: ["tokens"] });
    },
    onError: (e) => { if (!String(e).includes("cancelled")) setErr(errText(e)); },
  });
  // an older row carries no scope and was minted when push was the only kind
  const rows = (q.data?.tokens ?? [])
    .filter((t) => !t.revoked_at && (t.scope ?? "push") === scope);
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>{read ? "Integration tokens" : "Script tokens"}</h2>
      {read ? (
        <p className="mut">Read-only credentials for the programs that
          watch your money. A read token can read the
          integrations endpoints — nothing else: it can't import a row,
          change a setting or see a credential.{" "}
          <Link to="/help?topic=integrations">How this works</Link></p>
      ) : (
        <p className="mut">Credentials for your own collector scripts.
          A token can push data through the import
          endpoints — nothing else: it can't read your ledger or change
          settings.{" "}
          <Link to="/help?topic=community-scripts">How this works</Link></p>
      )}
      {!read && (scripts.data?.scripts.length ?? 0) > 0 && (
        <p className="mut">Retired a script, or want an email when one goes
          quiet?{" "}
          <Link to="/doctor">Set what is expected of each collector</Link></p>
      )}
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
      {fresh && (
        <div className="note good" style={{ display: "block" }}>
          <div><b>{fresh.name}</b> — copy this token now; it won't be shown
            again:<ReloadHold /></div>
          <input aria-label={`${fresh.name} token`}
                 readOnly value={fresh.token} style={{ width: "100%",
              marginTop: ".4rem", fontFamily: "monospace", fontSize: 12 }}
            onFocus={(e) => e.target.select()} />
        </div>
      )}
      {/* a failed read is not "no tokens": the failed line sits where the
          table would */}
      <StaleLine query={q} />
      {q.data === undefined && q.isError && (
        <FailedLine q={q} what="the tokens" />)}
      {rows.length > 0 && (
        <table style={{ marginTop: ".5rem" }}>
          <thead><tr><th>Name</th><th>Created</th><th>Last used</th>
            <th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.id}>
                <td>{t.name}</td>
                <td>{mmdd(t.created_at)}</td>
                <td>{t.last_used_at ? mmdd(t.last_used_at)
                  : <span className="mut">never</span>}</td>
                <td><button onClick={() => revoke.mutate(t.id)}
                            disabled={revoke.isPending && revoke.variables === t.id}>
                  {revoke.isPending && revoke.variables === t.id
                    ? "revoking…" : "revoke"}</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div style={{ display: "flex", gap: ".5rem", marginTop: ".6rem",
                    flexWrap: "wrap" }}>
        <input aria-label={read ? "What will use it" : "Script name"}
               placeholder={read ? "what will use it (e.g. grafana)"
                                 : "script name (e.g. payroll-plan)"}
               value={name} onChange={(e) => setName(e.target.value)} />
        <button disabled={minted.isPending || !name.trim()}
                onClick={() => mintOnce()}>
          {minted.isPending ? "creating…" : "Create token"}</button>
      </div>
    </div>
  );
}

// ---- Integrations: webhooks out, the read doors in -----------------------

const ALL_EVENTS = "*";

function EventPicker({ events, value, onChange }: {
  events: WebhookEvent[]; value: string[]; onChange: (v: string[]) => void;
}) {
  const all = value.includes(ALL_EVENTS);
  return (
    <div style={{ display: "grid", gap: ".15rem", marginTop: ".4rem" }}>
      <label className="check">
        <input type="checkbox" checked={all}
               onChange={(e) => onChange(e.target.checked ? [ALL_EVENTS] : [])} />
        <b>Every event</b> — including ones added in later versions
      </label>
      {events.map((ev) => (
        <label className="check" key={ev.name}
               style={all ? { opacity: 0.5 } : undefined}>
          <input type="checkbox" disabled={all}
                 checked={all || value.includes(ev.name)}
                 onChange={(e) => onChange(e.target.checked
                   ? [...value, ev.name]
                   : value.filter((v) => v !== ev.name))} />
          <code>{ev.name}</code>
          <span className="mut" style={{ marginLeft: ".4rem" }}>
            {ev.description}</span>
        </label>
      ))}
    </div>
  );
}

function SecretOnce({ label, secret, onDone }: {
  label: string; secret: string; onDone: () => void;
}) {
  useReloadHold();
  return (
    <div className="note good" style={{ display: "block" }}>
      <div><b>{label}</b> — copy the signing secret now; it won't be shown
        again. Your receiver checks <code>X-Oikonome-Signature</code> with
        it.</div>
      <input aria-label={`${label} signing secret`} readOnly value={secret} style={{ width: "100%",
          marginTop: ".4rem", fontFamily: "monospace", fontSize: 12 }}
        onFocus={(e) => e.target.select()} />
      <button className="dismiss" onClick={onDone}
              style={{ marginTop: ".3rem" }}>done</button>
    </div>
  );
}

function DeliveryLog({ id }: { id: string }) {
  const q = useQuery({ queryKey: ["webhook-deliveries", id],
                       queryFn: () => api.webhookDeliveries(id) });
  const rows: WebhookDelivery[] = q.data?.deliveries ?? [];
  if (q.isPending) return <div className="mut">loading…</div>;
  if (q.data === undefined) return <FailedLine q={q} what="the delivery log" />;
  if (!rows.length) return <div className="mut">nothing sent yet</div>;
  return (
    <table style={{ marginTop: ".3rem", fontSize: 12 }}>
      <thead><tr><th>When</th><th>Event</th><th>State</th><th>Tries</th>
        <th>Reply</th></tr></thead>
      <tbody>
        {rows.map((d) => (
          <tr key={d.id}>
            <td>{mmdd(d.created_at)}</td>
            <td><code>{d.event}</code></td>
            <td><span className={"pill " + (d.state === "delivered" ? "g"
                  : d.state === "failed" ? "r" : "a")}>{d.state}</span></td>
            <td>{d.attempts}</td>
            <td className="mut">{d.last_error
              ?? (d.response_status ? `HTTP ${d.response_status}` : "")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function WebhookRow({ hook, events }: { hook: Webhook; events: WebhookEvent[] }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [url, setUrl] = useState(hook.url);
  const [name, setName] = useState(hook.name);
  const [evs, setEvs] = useState<string[]>(hook.events);
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const patch = (row: Webhook) =>
    qc.setQueryData<{ webhooks: Webhook[]; events: WebhookEvent[] }>(
      ["webhooks"], (old) => old && { ...old,
        webhooks: old.webhooks.map((w) => (w.id === row.id ? row : w)) });
  const update = useMutation({
    mutationFn: (body: Parameters<typeof api.webhookUpdate>[1]) =>
      api.webhookUpdate(hook.id, body),
    onSuccess: (row) => { patch(row); setMsg(null); setEditing(false); },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const test = useMutation({
    mutationFn: () => api.webhookTest(hook.id),
    onSuccess: (r) => {
      setMsg(r.ok ? { text: `Delivered — the receiver answered HTTP ${r.status}.` }
                  : { text: `Not delivered: ${r.error ?? "no answer"}`, bad: true });
      qc.invalidateQueries({ queryKey: ["webhooks"] });
      qc.invalidateQueries({ queryKey: ["webhook-deliveries", hook.id] });
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const rotate = useMutation({
    mutationFn: () => {
      if (!window.confirm("Rotate the signing secret? The receiver must be "
                          + "given the new one before deliveries verify again."))
        throw new Error("cancelled");
      return api.webhookRotate(hook.id);
    },
    onSuccess: (r) => { setSecret(r.secret); setMsg(null); },
    onError: (e) => { if (!String(e).includes("cancelled"))
      setMsg({ text: errText(e), bad: true }); },
  });
  const remove = useMutation({
    mutationFn: () => {
      if (!window.confirm("Delete this webhook? Nothing further will be sent "
                          + "to it.")) throw new Error("cancelled");
      return api.webhookDelete(hook.id);
    },
    onSuccess: () => {
      removeFromList<{ webhooks: Webhook[] }, Webhook>(
        qc, ["webhooks"], "webhooks", (w) => w.id === hook.id);
      qc.invalidateQueries({ queryKey: ["webhooks"] });
    },
    onError: (e) => { if (!String(e).includes("cancelled"))
      setMsg({ text: errText(e), bad: true }); },
  });
  const busy = update.isPending || test.isPending || rotate.isPending
    || remove.isPending;
  return (
    <div style={{ borderTop: "1px solid var(--line)", padding: ".6rem 0" }}>
      <div style={{ display: "flex", gap: ".6rem", alignItems: "center",
                    flexWrap: "wrap" }}>
        <label className="check" style={{ margin: 0 }}>
          <input type="checkbox" checked={hook.enabled} disabled={busy}
                 onChange={(e) => update.mutate({ enabled: e.target.checked })} />
          <b>{hook.name || "webhook"}</b>
        </label>
        <code style={{ fontSize: 12, wordBreak: "break-all" }}>{hook.url}</code>
        <span style={{ flex: 1 }} />
        {hook.disabled_reason
          ? <span className="pill r">switched off</span>
          : hook.last_status == null
            ? <span className="pill m">never sent</span>
            : hook.last_error
              ? <span className="pill a">last: {hook.last_error.slice(0, 40)}</span>
              : <span className="pill g">last HTTP {hook.last_status}</span>}
      </div>
      <div className="sub" style={{ marginTop: ".2rem" }}>
        {hook.events.includes(ALL_EVENTS) ? "every event"
          : hook.events.map((e) => <code key={e}
              style={{ marginRight: ".4rem" }}>{e}</code>)}
        {hook.last_attempt_at && <> · last attempt {mmdd(hook.last_attempt_at)}</>}
        {hook.failures > 0 && !hook.disabled_reason
          && <> · {hook.failures} failed in a row</>}
      </div>
      {hook.disabled_reason && (
        <Note tone="bad" style={{ marginTop: ".3rem" }}>
          {hook.disabled_reason} — fix the receiver, then tick the box to
          turn it back on.</Note>
      )}
      {msg && <Note tone={msg.bad ? "bad" : "good"}
                   style={{ marginTop: ".3rem" }}
                   onDismiss={() => setMsg(null)}>{msg.text}</Note>}
      {secret && <SecretOnce label="New secret" secret={secret}
                             onDone={() => setSecret(null)} />}
      <div style={{ display: "flex", gap: ".4rem", marginTop: ".4rem",
                    flexWrap: "wrap" }}>
        <button disabled={busy} onClick={() => test.mutate()}>
          {test.isPending ? "sending…" : "Send a test"}</button>
        <button disabled={busy} onClick={() => setEditing((v) => !v)}>
          {editing ? "cancel" : "edit"}</button>
        <button disabled={busy} onClick={() => setOpen((v) => !v)}>
          {open ? "hide deliveries" : "deliveries"}</button>
        <button disabled={busy} onClick={() => rotate.mutate()}>rotate secret</button>
        <button disabled={busy} onClick={() => remove.mutate()}
                style={{ marginLeft: "auto" }}>delete</button>
      </div>
      {editing && (
        <div style={{ marginTop: ".5rem", display: "grid", gap: ".4rem" }}>
          <input aria-label="Webhook name" value={name} onChange={(e) => setName(e.target.value)}
                 placeholder="name" />
          <input aria-label="Webhook URL" value={url} onChange={(e) => setUrl(e.target.value)}
                 placeholder="https://…" style={{ fontFamily: "monospace" }} />
          <EventPicker events={events} value={evs} onChange={setEvs} />
          <div>
            <button disabled={busy || !evs.length || !url.trim()}
                    onClick={() => update.mutate({
                      name, events: evs,
                      // a new URL is a step-up; an unchanged one is not sent
                      ...(url.trim() !== hook.url ? { url: url.trim() } : {}),
                    })}>
              {update.isPending ? "saving…" : "Save"}</button>
          </div>
        </div>
      )}
      {open && <DeliveryLog id={hook.id} />}
    </div>
  );
}

function WebhooksCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["webhooks"], queryFn: api.webhooks });
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [evs, setEvs] = useState<string[]>([]);
  const [adding, setAdding] = useState(false);
  const [fresh, setFresh] = useState<{ name: string; secret: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const events = q.data?.events ?? [];
  // the ledger gets posted to this URL — a step-up door, like a token
  const create = useMutation({
    mutationFn: () => api.webhookCreate({ url: url.trim(), events: evs,
                                          name: name.trim() }),
    onSuccess: (r) => {
      const { secret, ...row } = r;
      setFresh({ name: row.name || row.url, secret });
      setErr(null); setUrl(""); setName(""); setEvs([]); setAdding(false);
      qc.setQueryData<{ webhooks: Webhook[]; events: WebhookEvent[] }>(
        ["webhooks"], (old) => old && { ...old,
          webhooks: [...old.webhooks, row as Webhook] });
      qc.invalidateQueries({ queryKey: ["webhooks"] });
    },
    onError: (e) => setErr(errText(e)),
  });
  const createOnce = useSingleFlight(create);
  const hooks = q.data?.webhooks ?? [];
  return (
    <div className="card">
      <h2>Webhooks</h2>
      <p className="mut">Tell another program when something happens: a
        sync that brought new charges, an alert, the daily verdict, a bill
        someone edited.{" "}
        <Link to="/help?topic=integrations">How this works</Link></p>
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
      {fresh && <SecretOnce label={fresh.name} secret={fresh.secret}
                            onDone={() => setFresh(null)} />}
      <StaleLine query={q} />
      {q.data === undefined && q.isError && (
        <FailedLine q={q} what="the webhooks" />)}
      {hooks.map((h) => <WebhookRow key={h.id} hook={h} events={events} />)}
      {!hooks.length && q.data !== undefined && (
        <div className="mut" style={{ marginTop: ".4rem" }}>No webhooks yet.</div>
      )}
      {adding ? (
        <div style={{ marginTop: ".6rem", display: "grid", gap: ".4rem" }}>
          <input aria-label="Webhook name" placeholder="name (e.g. home-assistant)" value={name}
                 onChange={(e) => setName(e.target.value)} />
          <input aria-label="Webhook URL" placeholder="https://receiver.example/hook" value={url}
                 onChange={(e) => setUrl(e.target.value)}
                 style={{ fontFamily: "monospace" }} />
          <EventPicker events={events} value={evs} onChange={setEvs} />
          <div style={{ display: "flex", gap: ".4rem" }}>
            <button disabled={create.isPending || !url.trim() || !evs.length}
                    onClick={() => createOnce()}>
              {create.isPending ? "creating…" : "Create webhook"}</button>
            <button onClick={() => setAdding(false)}>cancel</button>
          </div>
        </div>
      ) : (
        <button style={{ marginTop: ".6rem" }} onClick={() => setAdding(true)}>
          Add a webhook</button>
      )}
    </div>
  );
}

// where the read doors are, with this instance's own address filled in —
// the three snippets a person pastes: a Prometheus scrape job, a Home
// Assistant REST sensor, an MCP server entry for their assistant
function EndpointsCard() {
  const base = window.location.origin;
  const prom = `scrape_configs:
  - job_name: oikonome
    scheme: ${base.startsWith("https") ? "https" : "http"}
    metrics_path: /metrics
    authorization:
      credentials: oik_…   # a read token from the card above
    static_configs:
      - targets: ["${base.replace(/^https?:\/\//, "")}"]`;
  const ha = `rest:
  - resource: ${base}/api/integrations/summary
    headers:
      Authorization: Bearer oik_…   # a read token
    scan_interval: 900
    sensor:
      - name: "Money left today"
        value_template: "{{ value_json.today.left }}"
        unit_of_measurement: "$"
      - name: "Budget verdict"
        value_template: "{{ value_json.verdict }}"
      - name: "Net worth"
        value_template: "{{ value_json.net_worth.total }}"
        unit_of_measurement: "$"`;
  const mcp = `{
  "mcpServers": {
    "oikonome": {
      "command": "python3",
      "args": ["/path/to/integrations/mcp/oikonome_mcp.py"],
      "env": { "OIKONOME_URL": "${base}", "OIKONOME_TOKEN": "oik_…" }
    }
  }
}`;
  const Snip = ({ title, text }: { title: string; text: string }) => (
    <details className="disclosure" style={{ marginTop: ".5rem" }}>
      <summary>{title}</summary>
      <pre style={{ overflowX: "auto", fontSize: 12, marginTop: ".3rem" }}>
        <code>{text}</code></pre>
    </details>
  );
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Read endpoints</h2>
      <p className="mut">Every one takes a read token as a bearer.{" "}
        <Link to="/help?topic=integrations">How this works</Link></p>
      <table style={{ fontSize: 12.5 }}>
        <tbody>
          <tr><td><code>GET {base}/api/integrations/summary</code></td>
              <td className="mut">the picture, as JSON</td></tr>
          <tr><td><code>GET {base}/metrics</code></td>
              <td className="mut">Prometheus text</td></tr>
          <tr><td><code>GET {base}/api/integrations/transactions?q=…</code></td>
              <td className="mut">search the ledger</td></tr>
          <tr><td><code>GET {base}/api/integrations/{"{"}accounts,spending,bills,alerts,networth{"}"}</code></td>
              <td className="mut">the rest of the read doors</td></tr>
        </tbody>
      </table>
      <Snip title="Prometheus scrape job" text={prom} />
      <Snip title="Home Assistant REST sensors" text={ha} />
      <Snip title="MCP server for your assistant" text={mcp} />
    </div>
  );
}

// the household's data leaving the instance: full-data ZIP (every table
// as CSV, receipt images included) and, self-hosted, the exact database
// dump. Both are downloads, but never plain links — a plain link on any
// other site could start one against the signed-in owner. The server
// wants an elevated session first and hands back a one-shot URL good for
// a minute; the browser then navigates to it and saves the file. The
// ticket is a FRESH-elevation route: the sheet asks again even inside an
// open window, so the confirm here is only the are-you-sure.
// how long the export card keeps asking for the ZIP's restore warnings
const EXPORT_WARN_WAIT_MS = 120_000;

function DataExportCard({ part }: {
  /** everything as a ZIP (Banks & data), or the exact database dump a
   *  self-hosted server restores from (Advanced) */
  part: "zip" | "dump";
}) {
  const [err, setErr] = useState<string | null>(null);
  // what the server says a restore of the ZIP just saved would refuse
  const [warn, setWarn] = useState<string[]>([]);
  // a newer click or leaving the page ends an earlier poll
  const polls = useRef(0);
  useEffect(() => () => { polls.current += 1; }, []);
  const get = useMutation({
    mutationFn: async (kind: "zip" | "dump") => {
      if (!window.confirm("Download everything? This is your whole "
                          + "household's data leaving the instance."))
        throw new Error("cancelled");
      const r = await api.exportTicket(kind);
      // A refusal at the download itself would replace this page with a
      // bare error, so the same checks are asked first, here.
      await api.exportPrecheck(kind, r.token);
      // Both save straight from the navigation, so a large archive goes to
      // disk instead of browser memory. The ZIP's restore warnings are read
      // afterwards: the export before this one is noted first, so a newer
      // record can be told apart without trusting this device's clock.
      const before = kind === "zip" ? await api.exportLast() : null;
      window.location.assign(r.url);
      return before;
    },
    onMutate: () => { setErr(null); setWarn([]); polls.current += 1; },
    onSuccess: (before) => {
      if (!before) return;
      // The server records the warnings only once the whole archive is
      // built, which for a large household with receipt images takes well
      // past a few seconds, so the look backs off and keeps going for two
      // minutes rather than reading a slow build as a clean one.
      const run = polls.current;
      const until = Date.now() + EXPORT_WARN_WAIT_MS;
      let wait = 1500;
      const look = async () => {
        if (run !== polls.current) return;
        const now = await api.exportLast();
        if (run !== polls.current) return;
        if (now?.at && now.at !== before.at) { setWarn(now.warnings); return; }
        wait = Math.min(wait * 1.5, 15_000);
        if (Date.now() + wait <= until) window.setTimeout(look, wait);
      };
      window.setTimeout(look, wait);
    },
    onError: (e) => { if (!String(e).includes("cancelled")) setErr(errText(e)); },
  });
  const ready = !get.isPending;
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>{part === "zip" ? "Download all my data" : "Database dump"}</h2>
      <p className="mut">{part === "zip"
        ? <>Everything the household has here, as one ZIP of plain files.</>
        : <>The exact database, for moving or restoring this server —
            restore one with{" "}
            <code>./oikonome.sh restore &lt;file&gt;</code>.</>}
        {" "}You'll confirm it's you before the download starts — it is
        your whole household's data leaving the server.
      </p>
      <div style={{ marginTop: ".8rem", display: "flex", gap: ".5rem",
                    flexWrap: "wrap" }}>
        <button className={part === "zip" ? "pri" : ""} disabled={!ready}
          onClick={() => get.mutate(part)}>
          {get.isPending ? "preparing…"
            : part === "zip" ? "Download all my data"
            : "Download database dump (.sql.gz)"}
        </button>
      </div>
      {warn.length > 0 && (
        <Note style={{ display: "block", marginTop: ".6rem" }}>
          <div><b>Downloaded, but a restore would refuse this file:</b></div>
          {warn.map((w) => <div key={w}>{w}</div>)}
        </Note>
      )}
      {err && <p style={{ color: "var(--red)", marginTop: ".6rem" }}>{err}</p>}
    </div>
  );
}

// The continuity packet: the household's money on paper for whoever is
// left to run it — every account and where it is held, the balances that
// day, the bills and what pays them, the income, the businesses, and a
// note in the owner's words about where the rest is (the password
// manager, the will, the lawyer). No credential is in it. The PDF rides
// the same one-shot ticket as the ZIP (fresh elevation); the emailed copy
// steps up the same way and, on hosted, goes only to a household member.
function ContinuityCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["continuity"], queryFn: api.continuity });
  // mailing the packet sends to a member: not the shared login's to do
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  const sendLock = sharedLock(meQ.data, "grant");
  // null = untouched since the last load; the Save button reads dirtiness
  const [note, setNote] = useState<string | null>(null);
  const [who, setWho] = useState<string | null>(null);
  const [to, setTo] = useState("");
  const [msg, setMsg] = useState<{ text: string; bad?: boolean } | null>(null);
  const d = q.data;
  const noteNow = note ?? d?.note ?? "";
  const whoNow = who ?? d?.prepared_for ?? "";
  const dirty = !!d && (noteNow !== d.note || whoNow !== d.prepared_for);
  // The PDF and the email are printed from the SAVED note, so an edit
  // still in the box is saved first — otherwise the packet handed to
  // someone would carry the old words while the screen shows the new ones.
  const persist = async () => {
    const r = await api.continuitySave({ note: noteNow, prepared_for: whoNow });
    qc.setQueryData<typeof d>(["continuity"], (o) => o && { ...o, ...r });
    setNote(null); setWho(null);
  };
  const save = useMutation({
    mutationFn: persist,
    onSuccess: () => setMsg({ text: "Saved." }),
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const get = useMutation({
    mutationFn: async () => {
      if (dirty) await persist();
      const r = await api.exportTicket("continuity");
      // asked first, so a refusal shows here rather than as a bare page
      await api.exportPrecheck("continuity", r.token);
      return r;
    },
    onSuccess: (r) => { setMsg(null); window.location.assign(r.url); },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  const mail = useMutation({
    mutationFn: async () => {
      if (!window.confirm(`Email the continuity packet to ${to}? It is the `
                          + "whole shape of the household's money."))
        throw new Error("cancelled");
      if (dirty) await persist();
      return api.continuityEmail(to);
    },
    onSuccess: (r) => setMsg({ text: `Sent to ${r.to}.` }),
    onError: (e) => { if (!String(e).includes("cancelled"))
                        setMsg({ text: errText(e), bad: true }); },
  });
  const busy = save.isPending || get.isPending || mail.isPending;
  const inputStyle = { width: "100%", padding: ".5rem",
                       background: "var(--hover)", color: "var(--ink)",
                       border: "1px solid var(--line)", borderRadius: 6,
                       font: "inherit", boxSizing: "border-box" as const };
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Continuity packet</h2>
      <p className="mut">One PDF, printed from what Oikonome already
        knows, for the person left running the household if something
        happens to you. It holds no passwords.{" "}
        <Link to="/help?topic=continuity-packet">How this works</Link></p>
      {/* the note says where the will and the passwords are: the server
          sends its text to the owner alone, and anyone else is told only
          that one is written — so they get no box to type over it in */}
      {d?.note_readable === false ? (
        <p className="mut" style={{ marginTop: ".8rem" }}>
          Only the household owner can read this note.</p>
      ) : (<>
      <label style={{ display: "block", marginTop: ".8rem" }}>
        <span className="mut">Prepared for (optional)</span>
        <input value={whoNow} placeholder="a name, e.g. Sam"
          maxLength={120} style={{ ...inputStyle, marginTop: ".3rem" }}
          onChange={(e) => setWho(e.target.value)} />
      </label>
      <label style={{ display: "block", marginTop: ".6rem" }}>
        <span className="mut">Where the rest is — printed as the first
          section</span>
        <textarea rows={5} value={noteNow}
          maxLength={d?.note_max ?? 4000}
          placeholder={"Passwords: in the family password manager; the "
                       + "recovery kit is in the safe.\nWill and life "
                       + "insurance: top drawer of the desk; the lawyer is…\n"
                       + "Call…"}
          style={{ ...inputStyle, marginTop: ".3rem" }}
          onChange={(e) => setNote(e.target.value)} />
      </label>
      </>)}
      <div style={{ marginTop: ".6rem", display: "flex", gap: ".5rem",
                    flexWrap: "wrap", alignItems: "center" }}>
        {d?.note_readable !== false && (
        <button disabled={!dirty || busy} onClick={() => save.mutate()}>
          {save.isPending ? "saving…" : "Save"}
        </button>
        )}
        <button className="pri" disabled={busy || !d}
          onClick={() => get.mutate()}>
          {get.isPending ? "preparing…" : "Download PDF"}
        </button>
        {dirty && <span className="mut" style={{ fontSize: 13 }}>
          Your edits are saved before the PDF or email goes out.</span>}
      </div>
      {d && (
        <div style={{ marginTop: ".9rem" }}>
          <span className="mut">Email a copy{d.members_only
            ? " to someone in the household"
            : ""}</span>
          <div style={{ marginTop: ".3rem", display: "flex", gap: ".5rem",
                        flexWrap: "wrap", alignItems: "center" }}>
            {d.members_only ? (
              <select aria-label="Member to hand over to"
                      value={to} onChange={(e) => setTo(e.target.value)}
                style={{ ...inputStyle, width: "auto", minWidth: "16rem" }}>
                <option value="">choose a member…</option>
                {d.members.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            ) : (
              <input aria-label="Their email address"
                     type="email" value={to} list="continuity-members"
                placeholder="their email address"
                style={{ ...inputStyle, width: "auto", minWidth: "16rem" }}
                onChange={(e) => setTo(e.target.value)} />
            )}
            {!d.members_only && (
              <datalist id="continuity-members">
                {d.members.map((m) => <option key={m} value={m} />)}
              </datalist>
            )}
            <button disabled={busy || !to.trim() || !d.mail_configured
                              || !!sendLock}
              title={sendLock ?? undefined}
              onClick={() => mail.mutate()}>
              {mail.isPending ? "sending…" : "Email the packet"}
            </button>
          </div>
          {!d.mail_configured && (
            <p className="mut" style={{ marginTop: ".4rem" }}>
              Email isn't configured on this instance — download the PDF and
              hand it over instead.</p>
          )}
          {d.members_only && (
            <p className="mut" style={{ marginTop: ".4rem" }}>
              Hosted mails the household's finances only to an address with
              an account here. Invite them under{" "}
              <Link to="/settings/household">Household</Link> first, or download
              the PDF and hand it over.</p>
          )}
        </div>
      )}
      {msg && <p style={{ color: msg.bad ? "var(--red)" : "var(--mut)",
                          marginTop: ".6rem" }}>{msg.text}</p>}
    </div>
  );
}

// move a whole environment's config to a fresh install. Unlike the
// db dump, the sealed bundle survives a different master key — provider keys,
// LLM + SMTP secrets, and live bank tokens re-encrypt under the destination.
function ConnectionsBackupCard({ onImported }: { onImported: () => void }) {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [pass, setPass] = useState("");
  const [confirm, setConfirm] = useState("");
  const [importPass, setImportPass] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  // both doors are elevation-gated — what crosses here is every credential
  // the tenant has. Export is a FRESH route (the sheet asks again even
  // inside an open window), so the confirm is only the are-you-sure.

  const exp = useMutation({
    mutationFn: () => {
      if (!window.confirm("Download the connections bundle? It carries "
                          + "every credential this instance holds."))
        throw new Error("cancelled");
      return api.connectionsExport(pass);
    },
    onSuccess: ({ blob, filename }) => {
      setErr(null);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = filename;
      document.body.appendChild(a); a.click(); a.remove();
      URL.revokeObjectURL(url);
      setPass(""); setConfirm("");
      setOk("Bundle downloaded. Keep it and its passphrase safe.");
    },
    onError: (e) => { if (String(e).includes("cancelled")) return;
                      setOk(null); setErr(errText(e)); },
  });
  const imp = useMutation({
    mutationFn: () => api.connectionsImport(file as File, importPass),
    onSuccess: (r) => {
      setErr(null);
      const grp = r.config.length ? r.config.join(", ") : "none";
      // a key or password whose address the bundle moved was not kept
      const dropped = droppedCredentialsNote(r.credentials_dropped);
      setOk(`Imported ${r.items} bank link(s); config restored: ${grp}.`
            + (dropped ? ` ${dropped}` : ""));
      setImportPass(""); setFile(null);
      onImported();
    },
    onError: (e) => { setOk(null); setErr(errText(e)); },
  });

  // owner-only, and FAIL CLOSED while /api/me is in flight — spelled the
  // other way round, this would render the credential-migration card to
  // anyone until the role arrived (see role.ts)
  if (!isOwner(me)) return null;
  const passOk = pass.length >= 8 && pass === confirm;

  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Move to a fresh environment</h2>
      <p className="mut">A passphrase-sealed bundle of your instance
        credentials — Plaid/MX provider keys, the LLM endpoint + key, SMTP
        mail settings, and every live bank link.</p>

      {/* this is the whole credential set leaving (or entering) the
          instance — either door confirms it's you first (passkey, or
          password + code), so a stolen session cookie alone gets nothing */}
      <h3 style={{ marginTop: ".8rem", marginBottom: ".3rem" }}>Export</h3>
      <div className="field-grid">
        <label>Passphrase (8+ chars)
          <input type="password" value={pass}
            onChange={(e) => setPass(e.target.value)}
            placeholder="you'll need this on the other side" />
        </label>
        <label>Confirm passphrase
          <input type="password" value={confirm}
            onChange={(e) => setConfirm(e.target.value)} />
        </label>
      </div>
      <button className="pri" style={{ marginTop: ".5rem" }}
        disabled={!passOk || exp.isPending}
        title={passOk ? "" : "passphrases must match and be 8+ chars"}
        onClick={() => exp.mutate()}>
        {exp.isPending ? "sealing…" : "Download connections bundle"}
      </button>

      <h3 style={{ marginTop: "1.1rem", marginBottom: ".3rem" }}>Import</h3>
      <div className="field-grid">
        <label>Bundle file (.oikx)
          <input type="file" accept=".oikx,application/octet-stream"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        <label>Passphrase
          <input type="password" value={importPass}
            onChange={(e) => setImportPass(e.target.value)} />
        </label>
      </div>
      <button style={{ marginTop: ".5rem" }}
        disabled={!file || !importPass || imp.isPending}
        onClick={() => imp.mutate()}>
        {imp.isPending ? "importing…" : "Import connections"}
      </button>

      {err && <p style={{ color: "var(--red)", marginTop: ".6rem" }}>{err}</p>}
      {ok && <p className="pill g" style={{ marginTop: ".6rem" }}>{ok}</p>}
    </div>
  );
}

/** After a lost answer to a change that replaces the recovery codes: the
 *  security cards show what the server holds now, not what they held when
 *  the button was pressed. */
function lostSheetRefetch(qc: QueryClient) {
  for (const k of ["me", "passkeys", "sessions", "devices"])
    qc.invalidateQueries({ queryKey: [k] });
}

// passkeys — optional WebAuthn sign-in for this account.
// Needs a secure context (https or localhost); plain-http LAN installs
// get an explanation instead of a broken button.
function PasskeysCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  // hosted only (the card renders nothing elsewhere), so only asked there
  const q = useQuery({ queryKey: ["passkeys"], queryFn: api.passkeys,
                       enabled: !!me.data?.hosted });
  const [err, setErr] = useState<string | null>(null);
  // adding or removing a factor is elevation-gated, so a stolen session
  // can't enroll its own key (or strip yours) and keep access — the sheet
  // collects the proof when the window is not open
  // one-time recovery codes returned when a passkey is the FIRST strong
  // factor — shown once for lockout protection (mirrors the TOTP card)
  const [recovery, setRecovery] = useState<string[] | null>(null);
  // a first passkey is a credential change, and can pause the text number
  const [note, setNote] = useState<string | null>(null);
  // removing the key this session signed in with ends the session; when
  // that removal also minted a new sheet, sign-in waits until it is saved
  const [signedOut, setSignedOut] = useState(false);
  const available = typeof window !== "undefined" && window.isSecureContext &&
    !!window.PublicKeyCredential;
  const add = useMutation({
    mutationFn: async () => {
      const { startRegistration } = await import("@simplewebauthn/browser");
      // the elevation check comes first: the server refuses to start the
      // ceremony unelevated, so the authenticator never creates a
      // credential the server then rejects
      const o = await api.passkeyRegisterOptions();
      const cred = await startRegistration({
        optionsJSON: ((o.options as { publicKey?: unknown }).publicKey ??
          o.options) as never });
      const label = window.prompt(
        "Name this passkey (e.g. 'laptop', 'phone'):") ?? "";
      try {
        return await api.passkeyRegister(o.challenge_id, cred, label);
      } catch (e) {
        // only this request can have replaced or minted a sheet
        if (!answerLost(e)) throw e;
        const was = qc.getQueryData<Me>(["me"]);
        setRecovery(null);
        lostSheetRefetch(qc);
        throw new Error(sheetAnswerLost(was));
      }
    },
    onSuccess: (r) => { setErr(null);
                        if (r?.recovery_codes && r.recovery_codes.length)
                          setRecovery(r.recovery_codes);
                        setNote((smsPauseNote(qc, r)
                                 + membersRemovedNote(qc, r)).trim() || null);
                        // the response carries only the id, so the list is
                        // refetched; what ["me"] learns from a new factor
                        // is known here — the second-factor requirement is
                        // met, and a first-factor enrolment's code count
                        patchQuery<Me>(qc, ["me"], {
                          needs_2fa: false,
                          ...(r?.recovery_codes?.length
                            ? { recovery_codes_left: r.recovery_codes.length }
                            : {}) });
                        qc.invalidateQueries({ queryKey: ["passkeys"] });
                        invalidateAfterRotation(qc); },
    onError: (e) => {
      if (!String(e).includes("NotAllowedError")) setErr(errText(e));
    },
  });
  const del = useMutation({
    // identity is the elevation sheet's job; a plain confirm here keeps one
    // stray click from stripping a sign-in method
    mutationFn: (id: string) => {
      // the page does not know which key signed this session in, so the
      // warning covers the case where removing it ends the session too
      if (!window.confirm("Remove this passkey? If this is the passkey you "
                          + "signed in with, you will be signed out."))
        throw new Error("cancelled");
      return api.passkeyDelete(id);
    },
    // the removed key leaves the list on the response; the refetch confirms
    onSuccess: (reply, id) => {
      // a reissue sweeps what the old sheet could have reached, and says
      // so in the same fields turning 2FA off answers with
      const r = reply as typeof reply & SheetSweep;
      // Another factor stays, so the old recovery sheet was voided and
      // this is the one that stands. Shown before anything else — even
      // when the removal signed this session out, the sheet is the only
      // place these codes ever appear.
      const fresh = r.recovery_codes?.length ? r.recovery_codes : null;
      // The key had signed this session in, so the server ended the
      // session with it: say why before the sign-in page, instead of
      // letting the refetch meet a bare 401.
      if (r.signed_out) {
        if (fresh) {
          // the session is gone, so the next ["me"] refetch (a tab switch
          // to a password manager, a reconnect) would 401 and send the
          // page to sign-in with the sheet unread. Nothing on this page
          // can load again anyway; dismissing the sheet reloads to /login.
          focusManager.setEventListener(() => () => undefined);
          onlineManager.setEventListener(() => () => undefined);
          // and no fetch at all from here on: a whole-cache invalidate
          // (a sync finishing, any other write's refetch) would otherwise
          // still reach ["me"]. Offline, every query keeps what it holds.
          onlineManager.setOnline(false);
          setRecovery(fresh);
          setSignedOut(true);
          // worded without refetching: this session is gone, and a
          // refetch would 401 the page to sign-in with the sheet unread
          setNote("That passkey signed you in, so you were signed out. "
                  + "Save your new recovery codes, then sign in again."
                  + smsPauseNote(inertClient, r)
                  + membersRemovedNote(inertClient, r));
          return;
        }
        window.alert("That passkey signed you in, so you were signed out.");
        window.location.href = "/login";
        return;
      }
      if (fresh) {
        setRecovery(fresh);
        patchQuery<Me>(qc, ["me"], { recovery_codes_left: fresh.length });
        // the old sheet's holders are signed out with it, and what they
        // could have planted is removed
        setNote(((r.other_sessions_signed_out
          ? "Your other browsers and devices were signed out." : "")
          + smsPauseNote(qc, r) + membersRemovedNote(qc, r)).trim() || null);
        invalidateAfterSweep(qc);
      }
      setErr(null);
      removeFromList<{ passkeys: { id: string }[] }, { id: string }>(
        qc, ["passkeys"], "passkeys", (p) => p.id === id);
      qc.invalidateQueries({ queryKey: ["passkeys"] });
    },
    onError: (e) => {
      const m = String(e instanceof Error ? e.message : e);
      if (m.includes("cancelled")) return;
      if (answerLost(e)) {
        setRecovery(null);
        lostSheetRefetch(qc); setErr(SHEET_ANSWER_LOST); return;
      }
      setErr(m.includes("last_factor")
        ? "This is your only two-factor method — add another passkey or an "
          + "authenticator app before removing it."
        : errText(e));
    },
  });
  // passkeys are offered in hosted mode — absent on self-hosted
  // installs
  if (!me.data?.hosted || q.isPending) return null;
  // a failed read keeps the card, saying so: gone, it read as "no passkeys"
  if (q.data === undefined)
    return (
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Passkeys</h2>
        <FailedLine q={q} what="the passkeys" />
      </div>);
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Passkeys</h2>
      <p className="mut">Add a fingerprint, face, or security key — at
        sign-in, use either <b>password + app code</b> or{" "}
        <b>passkey alone</b>.{" "}
        <Link to="/help?topic=security">How this works</Link></p>
      {!available && (
        <p className="mut">Passkeys need a <b>secure context</b> — serve
          this instance over https (or open it as <code>localhost</code>).</p>
      )}
      {err && <Note tone="bad" style={{ marginBottom: ".6rem" }}
                   onDismiss={() => setErr(null)}>{err}</Note>}
      {note && <Note tone="good" style={{ marginBottom: ".6rem" }}
                    onDismiss={() => setNote(null)}>{note}</Note>}
      {recovery && (
        <div className="note good" style={{ display: "block" }}>
          <b>Recovery codes</b> — save these somewhere safe. Each works once
          to sign in if you lose your passkey or authenticator; they won't be
          shown again.
          <div style={{ fontFamily: "monospace", fontSize: 14,
               lineHeight: 1.9, userSelect: "all", marginTop: ".4rem" }}>
            {recovery.map((c) => <div key={c}>{c}</div>)}
          </div>
          <RecoverySheetButtons codes={recovery} onErr={setErr}
            onDone={() => { setRecovery(null);
                            if (signedOut) window.location.href = "/login"; }} />
        </div>
      )}
      <StaleLine query={q} />
      {q.data.passkeys.length > 0 ? (
        <table>
          <tbody>
            {q.data.passkeys.map((p) => (
              <tr key={p.id}>
                <td>{p.label || "unnamed passkey"}</td>
                <td className="mut">added {mmdd(p.created_at)}
                  {p.last_used && ` · used ${mmdd(p.last_used)}`}</td>
                <td style={{ textAlign: "right" }}>
                  <button disabled={del.isPending && del.variables === p.id}
                    title="Remove this passkey"
                    onClick={() => del.mutate(p.id)}>
                    {del.isPending && del.variables === p.id
                      ? "removing…" : "remove"}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="mut">No passkeys enrolled yet.</p>
      )}
      {available && (
        <button className="pri" style={{ marginTop: ".65rem" }}
          disabled={add.isPending}
          onClick={() => add.mutate()}>
          {add.isPending ? "waiting for your device…" : "Add a passkey"}
        </button>
      )}
    </div>
  );
}


// three cadences, local-time am/pm pickers (instance timezone)
const HOURS12 = Array.from({ length: 24 }, (_, h) => ({
  h, label: `${h % 12 === 0 ? 12 : h % 12}:00 ${h < 12 ? "am" : "pm"}` }));
// phone verification + this-browser push enrollment + channel
// test buttons — rendered under the cadence matrix.
function NotifyChannels({ status, part }: {
  status?: NotifyStatus;
  /** the household's text-message number, or this browser's push and the
   *  household's test push */
  part: "sms" | "push";
}) {
  const qc = useQueryClient();
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  // A browser subscription and an SMS number are new outbound
  // destinations, which the server refuses the shared demonstration login
  // (the number both set and cleared); checked here so the browser is never
  // asked for a notification permission the server will not use, and no
  // code goes out to a phone that could never be verified.
  const grantLock = sharedLock(meQ.data, "grant");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  // {text,bad} so a failed verify/test reads as an error, not the same muted
  // grey as success (matches every other card in this file).
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  const ok = (text: string) => setMsg({ text, bad: false });
  const err = (e: unknown) => setMsg({ text: errText(e), bad: true });
  // Every control here is keyed on the cached flags — the code box appears
  // on phone_pending, the verified pill on phone_verified — so each write
  // patches the flag it just proved before the refetch confirms the rest
  // (the server's formatting of the number, for one).
  const inval = () => qc.invalidateQueries({ queryKey: ["notify"] });
  const patch = (p: Partial<NotifyStatus>) => {
    patchQuery<NotifyStatus>(qc, ["notify"], p); inval();
  };
  const setP = useMutation({
    mutationFn: () => api.notifyPhone(phone.trim(), smsConsent),
    onSuccess: () => { ok("Code sent — enter it below.");
                       patch({ phone_pending: phone.trim() }); },
    onError: err,
  });
  const verify = useMutation({
    mutationFn: () => api.notifyPhoneVerify(code.trim()),
    onSuccess: () => { ok("Phone verified."); setCode("");
                       patch({ phone: status?.phone_pending ?? phone.trim(),
                               phone_verified: true, phone_pending: null }); },
    onError: err,
  });
  const clearP = useMutation({
    mutationFn: () => api.notifyPhone(""),
    onSuccess: () => { setMsg(null);
                       patch({ phone: null, phone_verified: false,
                               phone_pending: null, phone_paused_at: null }); },
    onError: err,
  });
  const test = useMutation({
    mutationFn: (channel: "sms" | "push") => api.notifyTest(channel),
    onSuccess: () => ok("Test sent."),
    onError: err,
  });
  // Deliberately NOT persisted across reloads: the box must be ticked in the
  // same interaction that submits the number, so the affirmative action and
  // the opt-in are one event rather than a setting someone flipped once.
  // One flag PER MESSAGE PROGRAM — see the consent block below for why.
  const [cSummary, setCSummary] = useState(false);
  // summary only. An 'alerts' program (large-transaction / bill-due texts)
  // is deliberately NOT offered here: nothing in the server sends one, so
  // ticking it would deliver silence forever, and consent copy is a promise
  // to a carrier about what the code sends. It comes back WITH the sender,
  // not before it.
  const smsConsent = cSummary ? ["summary"] : [];
  if (!status) return null;
  return (
    <div style={{ marginTop: ".6rem", fontSize: 14 }}>
      {part !== "sms" ? null : status.sms_available ? (<>
        <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap",
                      alignItems: "center", marginTop: ".3rem" }}>
          <span className="mut">Number:</span>
          {status.phone_verified ? (<>
            <span>{status.phone} <span className="pill g">confirmed</span></span>
            <button onClick={() => test.mutate("sms")}
                    title={grantLock ?? undefined}
                    disabled={test.isPending || !!grantLock}>Send a test text</button>
            <button onClick={() => clearP.mutate()}
                    disabled={clearP.isPending || !!grantLock}
                    title={grantLock ?? ""}>remove</button>
            {grantLock && (
              <span style={{ fontSize: 12, color: "var(--amber)" }}>
                {grantLock}</span>
            )}
          </>) : grantLock ? (
            <span style={{ fontSize: 12, color: "var(--amber)" }}>
              {grantLock}</span>
          ) : (<>
            {status.phone && (<>
              {/* A password, login-address or two-factor change pauses the
                  number until a fresh code sent to it is typed back, so a
                  phone someone else verified stops receiving the summaries.
                  No code goes out by itself: the owner retypes the number
                  (it is only shown masked), or removes one they don't
                  recognise. */}
              <span style={{ fontSize: 12, color: "var(--amber)" }}>
                Texts to {status.phone} are paused
                {/* a timestamp in UTC: the local day it fell on, not
                    the UTC one, which is already tomorrow in the evening
                    west of Greenwich */}
                {status.phone_paused_at
                  ? ` since ${mmdd(localDayOf(status.phone_paused_at))}` : ""} until you
                confirm the number again — type it below and press send
                code.</span>
              <button onClick={() => clearP.mutate()}
                      disabled={clearP.isPending}>remove</button>
            </>)}
            <input value={phone} placeholder="+12175551234"
                   aria-label="SMS phone number"
                   style={{ maxWidth: "11rem" }}
                   onChange={(e) => setPhone(e.target.value)} />
            <button disabled={setP.isPending || !phone.trim()
                              || !smsConsent.length}
                    title={!smsConsent.length
                             ? "Tick at least one SMS consent box first" : ""}
                    onClick={() => setP.mutate()}>
              {status.phone_pending ? "re-send code" : "send code"}</button>
            {status.phone_pending && (<>
              <input value={code} placeholder="6-digit code"
                     aria-label="SMS verification code"
                     inputMode="numeric" style={{ maxWidth: "8rem" }}
                     onChange={(e) => setCode(e.target.value)} />
              <button className="pri" disabled={verify.isPending || !code.trim()}
                      onClick={() => verify.mutate()}>verify</button>
            </>)}
          </>)}
        </div>
        {!status.phone_verified && !grantLock && (
          // Carrier-required SMS consent. Consent must be its OWN
          // affirmative action, specific to SMS, and NOT bundled with
          // Terms/Privacy acceptance: one paragraph reading "by verifying
          // your number you agree…" with the policy links inline presents
          // as a single combined agreement, and carriers reject that.
          // Hence dedicated checkboxes that GATE the send-code button, the
          // message-type/frequency/rates/STOP-HELP disclosure attached to
          // each checkbox, and the policy links on a separate line that is
          // plainly not part of the consent sentence. Carrier verification
          // reviews this block as the opt-in proof, so its wording and
          // layout are compliance surface, not decoration.
          //
          // One checkbox PER MESSAGE PROGRAM: a single box covering two
          // programs is one consent for both, which carriers reject. Each
          // box is independently tickable, carries its own frequency, and
          // is stored and enforced separately (notify/sms.py PROGRAMS) — so
          // ticking only one really does mean only those texts. Keep the
          // wording here in step with the sample messages and use-case
          // description an operator registers with the carrier.
          <div style={{ margin: ".55rem 0 0", maxWidth: "44rem",
                        padding: ".6rem .7rem", borderRadius: 8,
                        border: "1px solid var(--line)" }}>
            <label style={{ display: "flex", gap: ".5rem",
                            alignItems: "flex-start", fontSize: 13,
                            lineHeight: 1.5, cursor: "pointer" }}>
              <input type="checkbox" checked={cSummary}
                     aria-label="Consent to receive budget summary text messages"
                     onChange={(e) => setCSummary(e.target.checked)}
                     style={{ marginTop: 3, flex: "0 0 auto" }} />
              <span>
                <b>Yes, text me my budget verdict.</b> I agree to receive
                recurring automated texts from Oikonome telling me whether I
                am on budget, on the schedule I set below — about one message
                a day, up to ~30/month. Msg &amp; data rates may apply. Reply{" "}
                <b>STOP</b> to cancel or <b>HELP</b> for help.
              </span>
            </label>
            <p className="mut" style={{ margin: ".5rem 0 0", fontSize: 11.5,
                                        lineHeight: 1.5 }}>
              Consent is not a condition of purchase and is not required to
              use Oikonome.
            </p>
            <p className="mut" style={{ margin: ".35rem 0 0", fontSize: 11.5,
                                        lineHeight: 1.5 }}>
              {ext.legal.terms && ext.legal.privacy && (<>
                Separately, our{" "}
                <a href={ext.legal.terms} target="_blank"
                   rel="noreferrer">Terms</a> and{" "}
                <a href={ext.legal.privacy} target="_blank"
                   rel="noreferrer">Privacy Policy</a> apply to your use of
                Oikonome.{" "}
              </>)}
              We never sell or share your phone number.
            </p>
          </div>
        )}
      </>) : status.sms_entitled === false ? (
        // the gate withholds SMS from this household; there is nothing on
        // this page to upgrade to, so this must not offer it.
        <p className="mut" style={{ margin: ".3rem 0 0" }}>Text messages
          aren't available on this account — your daily email and alerts
          arrive by <b> email and push</b>.</p>
      ) : (
        <p className="mut" style={{ margin: ".3rem 0 0" }}>Text messages
          are not set up on this server (it needs Twilio credentials in its
          environment).</p>
      )}
      {/* turning push on for THIS browser is the person's own switch, on
          "My email and push"; here is only the test */}
      {part === "push" && !status.push_subscribed
        && (status.native_push_devices ?? 0) === 0 && (
        <p className="mut" style={{ margin: ".3rem 0 0" }}>None of your
          phones or browsers is registered for push yet — turn it on under
          My email and push, or sign in on the phone app.</p>)}
      {part === "push" && (status.push_subscribed
                           || (status.native_push_devices ?? 0) > 0) && (
        <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap",
                      alignItems: "center", marginTop: ".4rem" }}>
          {grantLock && (
            <span style={{ fontSize: 12, color: "var(--amber)" }}>
              {grantLock}</span>
          )}
          {(status.native_push_devices ?? 0) > 0 && (
            <span className="mut" style={{ fontSize: 12 }}>
              {status.native_push_devices} phone
              {status.native_push_devices === 1 ? "" : "s"} registered via
              the mobile app
            </span>
          )}
          {(status.push_subscribed
            || (status.native_push_devices ?? 0) > 0) && (
            <button onClick={() => test.mutate("push")}
                    title={grantLock ?? undefined}
                    disabled={test.isPending || !!grantLock}>Send a test push</button>
          )}
        </div>
      )}
      {msg && <Note as="p" tone={msg.bad ? "bad" : "good"}
                 style={{ margin: ".4rem 0 0" }}
                 onDismiss={() => setMsg(null)}>{msg.text}</Note>}
    </div>
  );
}

// The zones a browser knows how to name. Intl.supportedValuesOf is the
// honest list (every IANA zone this browser can render); an older browser
// without it gets the device's own zone and the instance's, which is still
// the choice that matters.
function knownZones(extra: string[]): string[] {
  let all: string[] = [];
  try {
    const f = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] })
      .supportedValuesOf;
    if (f) all = f.call(Intl, "timeZone");
  } catch { /* fall through */ }
  return Array.from(new Set([...extra.filter(Boolean), ...all])).sort();
}

/** "America/Los_Angeles" → "Los Angeles (America)" — the name people
 *  recognise first, the region second, underscores gone. */
function zoneLabel(z: string): string {
  const i = z.lastIndexOf("/");
  if (i < 0) return z;
  return `${z.slice(i + 1).split("_").join(" ")} (${z.slice(0, i).split("_").join(" ")})`;
}

/** An owner's password, login-address or second-factor change also removes
 *  the members who joined in the last days through the owner's own
 *  invites. The reply names them; the owner hears it in the same sentence
 *  as the rest of the change, and the roster and the settings banner that
 *  records them are refetched after every such change. Empty when nobody
 *  was removed. (The phone app says the same on its security screen.) */
function membersRemovedNote(
  qc: ReturnType<typeof useQueryClient>,
  r: { members_removed?: { email: string }[] } | null | undefined,
): string {
  qc.invalidateQueries({ queryKey: ["members"] });
  qc.invalidateQueries({ queryKey: ["invites"] });
  qc.invalidateQueries({ queryKey: ["settings"] });
  const gone = r?.members_removed ?? [];
  if (!gone.length) return "";
  return ` Removed ${gone.length} ${gone.length === 1 ? "member" : "members"}`
    + ` who joined through your recent invites: `
    + `${gone.map((m) => m.email).join(", ")} — invite back the ones that `
    + "are yours.";
}

/** What a door that voids the recovery sheet (turning 2FA off, removing a
 *  passkey while another factor stays, regenerating) also swept, in the
 *  reply's own fields. */
type SheetSweep = {
  other_sessions_signed_out?: number;
  sms_number_needs_verify?: boolean;
  members_removed?: { email: string }[];
};

/** The full sweep (turning 2FA off, removing a passkey with a reissue)
 *  signs out every other session, phone and script token, pauses the
 *  caller's webhooks and ends support grants; those lists live on this
 *  page, so they are the keys refetched (the notes refetch the roster and
 *  the text number). A routine regenerate moves only sessions and
 *  devices, and refetches just those. */
function invalidateAfterSweep(qc: ReturnType<typeof useQueryClient>): void {
  for (const k of ["sessions", "devices", "tokens", "webhooks"])
    qc.invalidateQueries({ queryKey: [k] });
  invalidateAfterRotation(qc);
}

/** For wording a note after this session was signed out: refetching then
 *  would only 401. */
const inertClient = { invalidateQueries: () => Promise.resolve() } as
  unknown as ReturnType<typeof useQueryClient>;

/** A credential rotation paused the household's own outbound settings —
 *  the relay, extra recipients, the AI endpoint — until the owner says
 *  they are theirs. The banner names each one, so a relay or an address
 *  the owner does not recognise is caught here, at the one moment it
 *  matters. */
function OutboundPausedBanner({ p, canResume, lock, onResumed, onError }: {
  p: NonNullable<SettingsData["outbound_paused"]>;
  /** only the owner may resume (and not on the shared demonstration
   *  login) — anyone else is told why the mail and the AI changed, with
   *  no button that could only be refused */
  canResume: boolean; lock: string | null;
  onResumed: () => void; onError: (text: string) => void;
}) {
  // resuming re-opens destinations, so the server wants an elevated
  // session; the request wrapper's sheet collects the proof when it is not
  const resume = useMutation({
    // the resume names the record it was shown, so a pause that changed
    // since this page read it is refused rather than confirmed unseen
    mutationFn: () => api.outboundResume(p.version),
    onSuccess: onResumed,
    onError: (e) => {
      if (String(e instanceof Error ? e.message : e).startsWith("409")) {
        onResumed();      // refetches the record
        onError("The paused record changed since this page loaded — reload "
                + "and check it again before resuming.");
        return;
      }
      onError(errText(e));
    },
  });
  const what: string[] = [];
  if (p.smtp) what.push("the mail relay saved in Settings");
  if (p.recipients.length)
    what.push(`${p.recipients.length === 1 ? "the extra recipient" : "the extra recipients"} ${p.recipients.join(", ")}`);
  if (p.llm) what.push("the AI endpoint");
  // the household's own Plaid / MX keys are not in the paused list —
  // they keep serving every sync of the banks already linked — but new
  // links on them are HELD (a new link, a re-auth, the MX widget) until
  // the owner confirms the keys or removes them; the owner is shown which
  // client, anyone else only that links are held
  const heldKeys = (p.aggregator_keys ?? []).map((k) =>
    `${k.provider === "mx" ? "MX" : "Plaid"} client ${k.client_id} (${k.env}, `
    + (k.saved_at ? `saved ${mmdd(localDayOf(k.saved_at))}` : "saved before this record")
    + ")");
  const byoKeys = !p.aggregator ? ""
    : heldKeys.length
    ? ` New bank links are held: ${heldKeys.join("; ")}.`
    : " New bank links are held until the owner confirms the bank-connection keys saved in Settings (Plaid / MX).";
  // an owner's recovery also removes members its recent invites created;
  // a non-owner is told how many, not who
  const removed = p.removed_members ?? [];
  const removedCount = removed.length || (p.removed_members_count ?? 0);
  // a password, login-email or second-factor change removes them too, and the
  // record says which change it was
  const withWhat = p.reason === "recovery" ? "with the recovery"
    : "with the password, login-email or second-factor change";
  const removedText = removed.length
    ? ` Removed ${withWhat}, because they joined in the last days through the owner's invites: ${removed.map((m) => `${m.email} (${m.role}, joined ${mmdd(localDayOf(m.joined))})`).join(", ")}.`
    : removedCount
    ? ` ${removedCount} ${removedCount === 1 ? "member was" : "members were"} removed ${withWhat}, because they joined in the last days through the owner's invites.`
    : "";
  if (!canResume)
    return (
      <div className="note" style={{ borderColor: "var(--amber)", color: "var(--amber)" }}>
        {what.length > 0 && <>
          <b>Paused since {mmdd(localDayOf(p.at))} after
            {p.reason === "recovery" ? " the owner's account was recovered" : " the owner's password, login email or second factor changed"}:</b>{" "}
          {what.join("; ")}. Mail goes through the instance's own relay and the
          AI runs on the instance's own backend until the owner confirms these
          are theirs.</>}{byoKeys}{removedText}{lock ? ` ${lock}` : ""}
      </div>
    );
  return (
    <div className="note" style={{ borderColor: "var(--amber)", color: "var(--amber)" }}>
      {what.length > 0 && <>
        <b>Paused since {mmdd(localDayOf(p.at))} after
          {p.reason === "recovery" ? " your account was recovered" : " your password, login email or second factor changed"}:</b>{" "}
        {what.join("; ")}. Mail goes through the instance's own relay and the AI
        runs on the instance's own backend until you confirm these are yours. If
        you don't recognise one, change it below first.</>}
      {byoKeys && `${byoKeys} If these are yours, resume; if not, disconnect those banks and remove the keys below.`}
      {removed.length > 0 && <>
        {" "}<b>Removed when {p.reason === "recovery"
          ? "your account was recovered"
          : "your password, login email or second factor changed"}</b>, because they
        joined in the last days through your invites:{" "}
        {removed.map((m) => `${m.email} (${m.role}, joined ${mmdd(localDayOf(m.joined))})`).join(", ")}.
        Invite again the ones that are yours.</>}{" "}
      <button onClick={() => resume.mutate()} disabled={resume.isPending}
              style={{ marginLeft: ".4rem" }}>
        {resume.isPending ? "resuming…"
          : what.length || p.aggregator ? "These are mine — resume" : "Got it"}
      </button>
    </div>
  );
}

function CadenceEditor({ sched, reach, onChange }: {
  /** who each saved cadence reaches — the server's (notify/reach) */
  reach?: SettingsData["email_reach"];
  sched: { daily: { on: boolean; hour: number; sms: boolean; push: boolean;
                    summary: boolean };
           monthly: { on: boolean; hour: number; sms: boolean; push: boolean };
           yearly: { on: boolean; hour: number; sms: boolean; push: boolean } };
  onChange: (s: typeof sched) => void;
}) {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  // the zone the hours are kept in: the household's own, else the server's
  const household = me.data?.timezone_source === "household"
    ? (me.data.timezone ?? "") : "";
  const instanceZone = me.data?.instance_timezone ?? "";
  // Not a cadence × channel checkbox matrix — a control cluster you would
  // have to READ to learn the current value. Each cadence is a row that
  // states what it does in words, and the controls open in place behind
  // "change"; every channel is still there, just not at rest.
  const notify = useQuery({ queryKey: ["notify"], queryFn: api.notifyStatus });
  // The shared demonstration login cannot switch a scheduled text or push
  // ON (the server refuses it); a channel already on can still be turned off.
  const smsOk = !!notify.data?.sms_available && !!notify.data?.phone_verified
    && !sharedLock(me.data, "grant");
  // push means browser push OR the mobile apps through the relay — a
  // household whose phones can receive it must be able to tick the box on
  // an instance that never configured VAPID keys. The shared demonstration
  // login cannot register a new device (the server refuses it a new outbound
  // destination) and cannot switch a scheduled push on.
  const pushLock = sharedLock(me.data, "grant");
  const pushOk = !pushLock && (!!notify.data?.push_available
                                || !!notify.data?.native_push_available
                                || (notify.data?.native_push_devices ?? 0) > 0);
  // why SMS is off, only from a read that answered: an unread setup is not
  // "isn't configured" (the failed line sits under the schedule)
  const smsWhy = pushLock ? pushLock
    : notify.data === undefined ? ""
    : !notify.data.sms_available
    ? "Text messages aren't set up on this server."
    : notify.data?.phone && !notify.data.phone_verified
      ? "Texts are paused until you confirm the number under Text messages."
    : !notify.data?.phone_verified
      ? "Add a phone number under Text messages first." : "";
  const [openCad, setOpenCad] = useState<string | null>(null);
  const hourSel = (value: number, set: (h: number) => void, label: string) => (
    <select aria-label={label} value={value}
            onChange={(e) => set(Number(e.target.value))}>
      {HOURS12.map((o) => <option key={o.h} value={o.h}>{o.label}</option>)}
    </select>
  );
  type Cad = keyof typeof sched;
  const setFlag = (cad: Cad, key: "on" | "sms" | "push", v: boolean) =>
    onChange({ ...sched, [cad]: { ...sched[cad], [key]: v } });

  const rows: { cad: Cad; label: string; when: string; edit: ReactNode }[] = [
    { cad: "daily", label: MAIL_NAMES.daily,
      when: `every day at ${hourLabel(sched.daily.hour)}`,
      edit: <>at {hourSel(sched.daily.hour, (hour) =>
        onChange({ ...sched, daily: { ...sched.daily, hour } }),
        `${MAIL_NAMES.daily} time`)}</> },
    { cad: "monthly", label: MAIL_NAMES.monthly,
      when: `on the 1st at ${hourLabel(sched.monthly.hour)}`,
      edit: <>on the 1st at {hourSel(sched.monthly.hour, (hour) =>
        onChange({ ...sched, monthly: { ...sched.monthly, hour } }),
        `${MAIL_NAMES.monthly} time`)}</> },
    { cad: "yearly", label: MAIL_NAMES.yearly,
      when: `on Jan 1 at ${hourLabel(sched.yearly.hour)}`,
      edit: <>on Jan 1 at {hourSel(sched.yearly.hour, (hour) =>
        onChange({ ...sched, yearly: { ...sched.yearly, hour } }),
        `${MAIL_NAMES.yearly} time`)}</> },
  ];

  // what a row says at rest: the channels it actually reaches you on
  const channels = (cad: Cad) => [
    sched[cad].on
      ? cad === "daily"
        ? `email (${EMAIL_STYLES[sched.daily.summary ? "summary" : "detail"]})`
        : "email"
      : null,
    sched[cad].sms ? "text message" : null,
    sched[cad].push ? "push" : null,
  ].filter(Boolean).join(", ");

  const chanBox = (cad: Cad, key: "on" | "sms" | "push", label: string,
                   ok: boolean, why: string) => (
    <label className="sub" style={{ cursor: ok || sched[cad][key]
                                    ? "pointer" : "not-allowed" }}
           title={key !== "on" && !ok ? why : ""}>
      <input type="checkbox" checked={sched[cad][key]}
        style={{ verticalAlign: "middle" }}
        disabled={key !== "on" && !ok && !sched[cad][key]}
        onChange={(e) => setFlag(cad, key, e.target.checked)} />
      {" "}{label}
    </label>
  );

  return (
    <div style={{ gridColumn: "1 / -1" }}>
      <span className="mut" style={{ fontSize: 13 }}>Times are in{" "}
        <b>{zoneLine(household ? zoneLabel(household) : "",
                     instanceZone ? zoneLabel(instanceZone) : "")}</b> —{" "}
        <Link to="/settings/household?card=timezone">change under
          Household</Link>.</span>
      <div style={{ marginTop: ".35rem" }}>
        {rows.map(({ cad, label, when, edit }) => {
          const chans = channels(cad);
          const open = openCad === cad;
          return (
            <div key={cad} className="setrow">
              <span className="lab">{label}</span>
              <span className="val">{chans
                ? `${when} · ${chans}` : "Off"}
                {/* and what keeps the list's addresses off it, in the
                    server's words (absent from an older server) */}
                {reach?.[cad].warn && (
                  <span style={{ color: "var(--amber)" }}>
                    {" "}· nobody receiving it
                    {reach[cad].why ? ` — ${reach[cad].why}` : ""}</span>)}</span>
              <span className="act">
                <button style={{ fontSize: 13 }}
                        aria-expanded={open}
                        onClick={() => setOpenCad(open ? null : cad)}>
                  {open ? "Done" : chans ? "Change" : "Turn on"}</button>
              </span>
              {open && (
                <div style={{ flexBasis: "100%", display: "flex", gap: ".8rem",
                              flexWrap: "wrap", alignItems: "center",
                              padding: ".4rem 0 .1rem" }}>
                  <span className="sub">{edit}</span>
                  {chanBox(cad, "on", "Email", true, "")}
                  {/* daily only: the email's own summary/detail choice —
                      summary = the verdict card alone,
                      detail = the full report. Deliberately NOT linked to
                      the Today page's toggle: what lands in the inbox and
                      what the page opens to are separate preferences. */}
                  {cad === "daily" && (
                    <label className="sub"
                           title="short = the verdict card alone (left to spend, pinned bills); full = the whole report (plan, money map, cash timeline)">
                      {EMAIL_STYLE_LABEL}{" "}
                      <select value={sched.daily.summary ? "summary" : "detail"}
                        disabled={!sched.daily.on}
                        onChange={(e) => onChange({ ...sched, daily:
                          { ...sched.daily,
                            summary: e.target.value === "summary" } })}>
                        <option value="summary">{EMAIL_STYLES.summary}</option>
                        <option value="detail">{EMAIL_STYLES.detail}</option>
                      </select>
                    </label>
                  )}
                  {chanBox(cad, "push", "Push", pushOk,
                           pushLock ?? (notify.data === undefined ? ""
                             : "Push needs a supported browser "
                               + "over HTTPS, or the mobile app."))}
                  {chanBox(cad, "sms", "Text message", smsOk, smsWhy)}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {notify.data === undefined && notify.isError
        && <FailedLine q={notify} what="the text and push setup" />}
    </div>
  );
}

/** One member's notices on the roster: their email switches — on the
 *  household's mail, muted, which kinds reach them — and their push switch
 *  with the devices it governs. Every box here writes the same place the
 *  member's own Settings page writes, so a change on either side shows on
 *  the other. */
function MemberNotifyRow({ n, busy, sending, onChange, onAdd, listed,
                           resending, onResend, onUnlist }: {
  n: MemberNotify; busy: boolean;
  // puts this person on the household's mail list, where that is offered
  onAdd?: () => void;
  // their address is on the list (settingsIndex listedMember): it can be
  // taken off, and the invitation sent again while that would help
  listed?: ReturnType<typeof listedMember>;
  resending?: boolean;
  onResend?: () => void;
  onUnlist?: () => void;
  // which kinds the household sends at all; one it does not send reads as
  // off here, whatever this person chose for it
  sending?: Partial<Record<string, boolean>>;
  onChange: (body: Parameters<typeof api.memberNotify>[1]) => void;
}) {
  const devices = [
    n.push_browsers ? `${n.push_browsers} browser${n.push_browsers === 1 ? "" : "s"}` : null,
    n.push_phones ? `${n.push_phones} phone${n.push_phones === 1 ? "" : "s"}` : null,
  ].filter(Boolean).join(", ") || "no device registered";
  return (
    <div style={{ display: "flex", gap: "1.2rem", flexWrap: "wrap",
                  alignItems: "center", fontSize: 13, opacity: busy ? 0.6 : 1 }}>
      <span style={{ display: "flex", gap: ".6rem", flexWrap: "wrap",
                     alignItems: "center" }}>
        <span className="mut">email</span>
        {!n.on_mail && !n.mail_listed ? (<>
          <span className="mut" title="not on the household's mail list — add them under Who gets household email and push">
            not on the mail list</span>
          {onAdd && (
            <button disabled={busy} onClick={onAdd}
                    style={{ padding: ".1rem .5rem", fontSize: 12 }}>
              Add to the list</button>)}
        </>) : (<>
          {!n.on_mail && (
            <span className="mut" title="on the list, but no mail goes to them yet: their invite is unanswered, the household's mail is paused, or the address is not confirmed">
              listed, not receiving yet</span>
          )}
          <label className="check" title="receive none of the household's email">
            <input type="checkbox" checked={!n.email_muted} disabled={busy}
                   onChange={(e) => onChange({ email_muted: !e.target.checked })} />
            on
          </label>
          {!n.email_muted && EMAIL_KINDS.map((k) => {
            const off = sending ? kindOffNote(k, sending) : null;
            return (
            <label key={k} className="check" title={off ?? undefined}>
              <input type="checkbox" checked={!off && prefOn(n.email_prefs, k)}
                     disabled={busy || !!off}
                     onChange={(e) => onChange({ email_pref: { kind: k, on: e.target.checked } })} />
              {EMAIL_KIND_LABEL[k]}
              {off && <span className="mut"> (off)</span>}
            </label>);
          })}
          {!n.email_muted && (
            <label className="check" title="send this person's email as plain text, with no formatting or images">
              <input type="checkbox" checked={plainOn(n.email_prefs)}
                     disabled={busy}
                     onChange={(e) => onChange({ email_pref: { kind: PLAIN_KIND, on: e.target.checked } })} />
              {PLAIN_LABEL}
            </label>
          )}
          {listed?.listed && listed.resend && onResend && (
            <button disabled={busy || resending} onClick={onResend}
                    title="Send the invitation to this person again"
                    style={{ padding: ".1rem .5rem", fontSize: 12 }}>
              {resending ? "sending…" : listed.resend}</button>)}
          {listed?.listed && onUnlist && (
            <button disabled={busy} onClick={onUnlist}
                    style={{ padding: ".1rem .5rem", fontSize: 12,
                             background: "none", border: "none",
                             color: "var(--mut)" }}>
              {TAKE_OFF_LIST}</button>)}
        </>)}
      </span>
      <span style={{ display: "flex", gap: ".6rem", flexWrap: "wrap",
                     alignItems: "center" }}>
        <span className="mut">push</span>
        <label className="check" title="the household's push notices to this person's browsers and phones">
          <input type="checkbox" checked={!n.push_muted} disabled={busy}
                 onChange={(e) => onChange({ push_muted: !e.target.checked })} />
          on
        </label>
        <span className="mut">{devices}</span>
      </span>
    </div>
  );
}

// What each role is called on screen. One spelling, so the roster, the
// invite picker and the pending-invite row cannot describe the same grant
// three ways.
// what each role is called, on both clients (settingsIndex)
const ROLE_LABEL = ROLE_WORDS;

// The household's activity log: who changed which category, bill, note,
// split, rule… and when. Everyone reads it (everyone sees everything);
// the server composes each sentence, so this card only puts the person
// and the time in front of it. Filters by person and by kind; pages by
// the last row's timestamp.
const KIND_LABEL: Record<string, string> = {
  category: "categories", split: "splits", note: "notes", bill: "bills",
  rule: "rules", receipt: "receipts", reimbursement: "reimbursements",
  business: "business", merchant: "merchants", account: "accounts",
  settings: "settings",
};

function when(iso: string): string {
  // MM/DD/YY HH:MM in the viewer's own clock — the log is read by the
  // people in the house, whose clocks agree
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}/${p(d.getDate())}/${String(d.getFullYear()).slice(2)}`
    + ` ${p(d.getHours())}:${p(d.getMinutes())}`;
}

// rows the activity log opens on before "show more"
const ACTIVITY_SHORT = 10;

function ActivityCard() {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [who, setWho] = useState("");
  const [kind, setKind] = useState("");
  // pages already fetched, oldest cursor last; a filter change starts over
  const [pages, setPages] = useState<ActivityPage[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const params: Record<string, string> = {};
  if (who) params.who = who;
  if (kind) params.kind = kind;
  if (cursor) params.before = cursor;
  const q = useQuery({
    queryKey: ["activity", params],
    queryFn: () => api.activity(params),
    placeholderData: (prev) => prev,
  });
  useEffect(() => {
    if (!q.data) return;
    setPages((prev) => cursor ? [...prev, q.data] : [q.data]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q.data]);
  const reset = () => { setPages([]); setCursor(null); };
  const first = pages[0] ?? q.data;
  const rows = pages.flatMap((p) => p.rows);
  const last = pages[pages.length - 1];
  const mine = me.data?.email?.toLowerCase();
  const nameOf = (a: string) => a === mine ? "you"
    : a.startsWith("script:") ? `the ${a.slice(7)} script` : a;
  // In a household of one every row would open with the same name, so the
  // name goes; a script's rows keep theirs — they are not that person.
  const members = useQuery({ queryKey: ["members"], queryFn: api.members });
  const solo = members.data?.users.length === 1;
  const actorOf = (a: string) => solo && !a.startsWith("script:")
    ? null : nameOf(a);
  // the log opens on its latest few; the rest is one tap away, and the
  // server's own "show older" pages past what is loaded
  const more = useShowMore(rows, ACTIVITY_SHORT);
  if (q.isPending && !first) return null;
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Activity</h2>
      <p className="mut">Who changed what, and when — categories, splits,
        notes, bills, rules, receipts, merchant names, settings.{" "}
        <Link to="/help?topic=security">How this works</Link></p>
      <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap",
                    marginBottom: ".6rem" }}>
        {(first?.actors?.length ?? 0) > 1 && (
        <select aria-label="Who" value={who} title="who"
          onChange={(e) => { setWho(e.target.value); reset(); }}>
          <option value="">everyone</option>
          {(first?.actors ?? []).map((a) => (
            <option key={a} value={a}>{nameOf(a)}</option>))}
        </select>)}
        <select aria-label="What" value={kind} title="what"
          onChange={(e) => { setKind(e.target.value); reset(); }}>
          <option value="">everything</option>
          {(first?.kinds ?? []).map((k) => (
            <option key={k} value={k}>{KIND_LABEL[k] ?? k}</option>))}
        </select>
      </div>
      {q.isError && <FailedLine q={q} what="the activity log" />}
      {/* a filtered log that answered empty says so, not that the log is
          (the phone's words) */}
      {rows.length === 0 && !q.isError && (who || kind
        ? <p className="mut">{EMPTY_LINES.filtered}</p>
        : <p className="mut">Nothing yet — the first category you correct,
            note you leave or bill you edit lands here, with your name on
            it.</p>)}
      {rows.length > 0 && (
        <table>
          <tbody>
            {more.shown.map((r) => {
              const who = actorOf(r.actor);
              return (
              <tr key={r.id}>
                <td className="mut" style={{ whiteSpace: "nowrap",
                                             verticalAlign: "top" }}>
                  {when(r.at)}</td>
                <td style={{ verticalAlign: "top" }}>
                  {who ? <><b>{who}</b> {r.summary}</>
                    : r.summary.charAt(0).toUpperCase() + r.summary.slice(1)}
                </td>
              </tr>);
            })}
          </tbody>
        </table>)}
      <ShowAllButton {...more} noun="entries"
        more={last?.more ? "Show more activity" : undefined} />
      {(more.all || rows.length <= ACTIVITY_SHORT) && last?.more && last.next && (
        <button style={{ marginTop: ".5rem" }} disabled={q.isFetching}
          onClick={() => setCursor(last.next)}>
          {q.isFetching ? "loading…" : "show older"}</button>)}
    </div>
  );
}

// household members + one-time invite links. Everyone sees the
// member list (shared truth); only the owner mints/revokes invites,
// removes members, and decides what each of them may do.
/** The people the household's money is for. Not the roster above: a login
 *  is who may sign in, a person is whom a charge belongs to, and a child is
 *  a person with no login. Anything given to nobody is Shared, which is
 *  why Shared is never a row here. Every rule (unique names, the bounds,
 *  who may be removed) is the server's; the card shows its words. */
function PeopleCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const edit = canEdit(me);
  const key = ["people"];
  const q = useQuery({ queryKey: key, queryFn: api.people });
  const [err, setErr] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const [showArchived, setShowArchived] = useState(false);
  // the short setup, opened by the add that made the second person (the
  // server says so) or by the "no person yet" line
  const [setup, setSetup] = useState(false);
  // the setup ends when by person stops being shown (archived down to one)
  useEffect(() => {
    if (q.data && !q.data.shown) setSetup(false);
  }, [q.data]);
  // a reply carrying one person patches that row; one carrying the whole
  // list replaces it. Either way the list is refetched to confirm.
  const patchOne = (p: Person) => {
    qc.setQueryData<People>(key, (old) => old && {
      ...old, people: old.people.some((x) => x.id === p.id)
        ? old.people.map((x) => (x.id === p.id ? p : x))
        : [...old.people, p] });
    // whether by person is shown, and who is listed, can move with it:
    // the live day is read again once the list says which
    void qc.invalidateQueries({ queryKey: key }).then(() => byPersonChanged(qc));
  };
  const patchAll = (r: People) => {
    qc.setQueryData<People>(key, (old) => old && {
      ...old, people: r.people, roles: r.roles, shown: r.shown,
      // a second role change before the refetch lands sends this version
      role_timeline: r.role_timeline, role_version: r.role_version,
      roles_set: r.roles_set });
    // whether by person is shown, and who is listed, can move with it:
    // the live day is read again once the list says which
    void qc.invalidateQueries({ queryKey: key }).then(() => byPersonChanged(qc));
  };
  const onError = (e: unknown) => setErr(errText(e));
  const add = useMutation({
    mutationFn: () => api.personAdd(newName),
    onSuccess: (r) => {
      setErr(null); setNewName(""); patchOne(r.person);
      if (r.setup) setSetup(true);
    },
    onError });
  const save = useMutation({
    mutationFn: (v: { id: string; name?: string; colour?: string }) =>
      api.personEdit(v.id, { name: v.name, colour: v.colour }),
    onSuccess: (r) => { setErr(null); setRenaming(null); patchOne(r.person); },
    onError });
  const order = useMutation({
    mutationFn: (ids: string[]) => api.peopleOrder(ids),
    onSuccess: (r) => { setErr(null); patchAll(r); }, onError });
  const archive = useMutation({
    mutationFn: (v: { id: string; archived: boolean }) =>
      api.personArchive(v.id, v.archived),
    // the count of active people moves, and with it whether by person is
    // shown: patchOne refetches the whole list
    // bringing back the second active person opens the setup, as an add
    onSuccess: (r) => {
      setErr(null); patchOne(r.person); if (r.setup) setSetup(true);
    }, onError });
  const remove = useMutation({
    mutationFn: (id: string) => {
      if (!window.confirm("Remove this person for good?"))
        throw new Error("cancelled");
      return api.personRemove(id);
    },
    onSuccess: (_r, id) => {
      setErr(null);
      qc.setQueryData<People>(key, (old) => old && {
        ...old, people: old.people.filter((p) => p.id !== id) });
      void qc.invalidateQueries({ queryKey: key })
        .then(() => byPersonChanged(qc));
    },
    onError: (e) => { if (!String(e).includes("cancelled")) onError(e); } });
  if (q.isPending) return null;
  if (q.data === undefined)
    return (
      <div className="card" style={{ marginTop: "1rem" }}>
        <FailedLine q={q} what="the household's people" />
      </div>);
  const live = q.data.people.filter((p) => !p.archived);
  const archived = q.data.people.filter((p) => p.archived);
  const move = (i: number, by: number) => {
    const ids = live.map((p) => p.id);
    const j = i + by;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    order.mutate(ids);
  };
  const busy = add.isPending || save.isPending || order.isPending
    || archive.isPending || remove.isPending;
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h3 style={{ marginTop: 0 }}>People</h3>
      <p className="mut" style={{ marginTop: 0 }}>Who the household's money
        is for. Anything not given to a person is Shared.</p>
      {live.length === 0 && (
        <p className="mut">No one yet — everything is Shared.</p>)}
      {live.length > 0 && (
      <table>
        <tbody>
          {live.map((p, i) => (
            <tr key={p.id}>
              <td style={{ width: "2rem" }}>
                <input type="color" aria-label={`Colour for ${p.name}`}
                  value={p.colour} disabled={!edit || busy}
                  onChange={(e) => save.mutate({ id: p.id, colour: e.target.value })}
                  style={{ width: 28, height: 22, padding: 0, border: 0 }} />
              </td>
              <td>
                {renaming?.id === p.id ? (
                  <form onSubmit={(e) => { e.preventDefault();
                    save.mutate({ id: p.id, name: renaming.name }); }}>
                    <input aria-label={`New name for ${p.name}`} autoFocus
                      value={renaming.name} maxLength={q.data!.bounds.name_max}
                      onChange={(e) => setRenaming({ id: p.id, name: e.target.value })} />
                    {" "}<button type="submit" disabled={busy}>Save</button>
                    {" "}<button type="button" onClick={() => setRenaming(null)}>
                      Cancel</button>
                  </form>
                ) : (<>
                  {p.name}
                  {q.data!.roles.primary === p.id && <span className="pill" style={{ marginLeft: 6 }}>primary earner</span>}
                  {q.data!.roles.spouse === p.id && <span className="pill" style={{ marginLeft: 6 }}>spouse</span>}
                </>)}
              </td>
              <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                {edit && renaming?.id !== p.id && (<>
                  <button className="link" aria-label={`Move ${p.name} up`}
                    disabled={busy || i === 0} onClick={() => move(i, -1)}>Move up</button>
                  {" · "}
                  <button className="link" aria-label={`Move ${p.name} down`}
                    disabled={busy || i === live.length - 1}
                    onClick={() => move(i, 1)}>Move down</button>
                  {" · "}
                  <button className="link" disabled={busy}
                    onClick={() => setRenaming({ id: p.id, name: p.name })}>Rename</button>
                  {" · "}
                  <button className="link" disabled={busy}
                    onClick={() => archive.mutate({ id: p.id, archived: true })}>
                    Archive</button>
                </>)}
              </td>
            </tr>))}
        </tbody>
      </table>)}
      {/* one person shows nothing by person yet; say what turns it on
          (the same words as the phone's card) */}
      {live.length === 1 && !q.data.shown && (
        <p className="mut">Add a second person to see spending, budgets and bills by person.</p>)}
      {edit && (
        <form style={{ marginTop: ".6rem" }} onSubmit={(e) => {
          e.preventDefault(); if (newName.trim()) add.mutate(); }}>
          <input aria-label="Add a person" placeholder="Name"
            value={newName} maxLength={q.data.bounds.name_max}
            onChange={(e) => setNewName(e.target.value)} />
          {" "}<button type="submit" disabled={busy || !newName.trim()}>
            Add a person</button>
        </form>)}
      <RoleRows data={q.data} edit={edit} onSaved={patchAll} />
      {q.data.shown && (
        <HouseholdAccounts people={q.data.people} open={q.data.open?.accounts ?? 0}
          openCards={q.data.open?.card_users ?? 0}
          edit={edit} setup={setup} onSetup={setSetup} />)}
      {q.data.shown && <HouseholdAmazon people={q.data.people} edit={edit} />}
      {q.data.shown && <HouseholdRules people={q.data.people} edit={edit} />}
      {archived.length > 0 && (
        <div style={{ marginTop: ".8rem" }}>
          <button className="link" onClick={() => setShowArchived(!showArchived)}>
            {showArchived ? "Hide archived" : `Archived (${archived.length})`}</button>
          {showArchived && (
            <table style={{ marginTop: ".4rem" }}>
              <tbody>
                {archived.map((p) => (
                  <tr key={p.id}>
                    <td style={{ width: "2rem" }}>
                      <span aria-hidden style={{ display: "inline-block", width: 12,
                        height: 12, borderRadius: 6, background: p.colour }} />
                    </td>
                    <td className="mut">{p.name}</td>
                    <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                      {edit && (<>
                        <button className="link" disabled={busy}
                          onClick={() => archive.mutate({ id: p.id, archived: false })}>
                          Unarchive</button>
                        {" · "}
                        <button className="link" disabled={busy}
                          onClick={() => remove.mutate(p.id)}>Remove</button>
                      </>)}
                    </td>
                  </tr>))}
              </tbody>
            </table>)}
        </div>)}
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
    </div>);
}

// The setup's steps, in order; each is a filtered view of a list the
// Household card always shows, and writes through that list's own door.
const PEOPLE_SETUP_STEPS = [
  { key: "accounts", title: "Whose is each account?",
    done: "Every account has its person." },
  { key: "cards", title: "Who uses each card?",
    done: "Every card user has its person." },
] as const;

// A card user as the list shows it: its letter on its card, never a name
// ("Card user A on Blue card: 31 charges, latest Corner Gym $40.00 on 11/02")
const cardUserWords = (u: PeopleCardUser) =>
  `${u.label}: ${u.charges} charge${u.charges === 1 ? "" : "s"}`
  + (u.latest ? `, latest ${u.latest.what} ${money(u.latest.amount, true)}`
      + ` on ${mmdd(u.latest.date).slice(0, 5)}` : "");

const cardKey = (u: PeopleCardUser) => `${u.account_id}|${u.token}`;

// Whose each account's charges are: one list of every account the
// household counts, each in one state (a person, Shared on purpose, or not
// answered yet), changed through one door at any time. The short setup's
// first step is this list's unanswered rows as they were when it opened:
// a row answered there stays on screen with its new state, so a wrong pick
// is picked again at once.
function HouseholdAccounts({ people, open, openCards, edit, setup, onSetup }: {
  people: Person[]; open: number; openCards: number; edit: boolean;
  setup: boolean; onSetup: (on: boolean) => void }) {
  const qc = useQueryClient();
  // under ["accounts"]: a hide, an exclusion, a link or a relink that
  // invalidates the account lists refreshes this one too
  const key = ["accounts", "people"];
  const q = useQuery({ queryKey: key, queryFn: api.peopleAccounts });
  const [err, setErr] = useState<string | null>(null);
  const [moved, setMoved] = useState<string | null>(null);
  const [showList, setShowList] = useState(false);
  const [rows, setRows] = useState<string[] | null>(null);
  const [step, setStep] = useState(0);
  const accounts = q.data?.accounts ?? [];
  // who uses each card: one list of every card user the bank named, named
  // or not; the setup's second step is its unnamed rows as they were when
  // the setup opened, kept on screen as they are answered
  const ckey = ["accounts", "people", "card-users"];
  const cq = useQuery({ queryKey: ckey, queryFn: api.peopleCardUsers });
  const cards = cq.data?.card_users ?? [];
  const [cardRows, setCardRows] = useState<string[] | null>(null);
  const [showCards, setShowCards] = useState(false);
  const cardOpening = useRef(false);
  const cardRefetch = cq.refetch;
  useEffect(() => {
    if (setup && cardRows === null && !cardOpening.current) {
      cardOpening.current = true;
      void cardRefetch().then((res) => {
        cardOpening.current = false;
        setCardRows((res.data?.card_users ?? [])
          .filter((u) => u.state === "unnamed").map(cardKey));
      });
    }
    if (!setup && cardRows !== null) setCardRows(null);
  }, [setup, cardRows, cardRefetch]);
  // the rows the step keeps while it is open: those unanswered when it
  // opened (read once the list is here)
  // opened from a fresh read, never a cached one; once per opening
  const opening = useRef(false);
  const { refetch } = q;
  useEffect(() => {
    if (setup && rows === null && !opening.current) {
      opening.current = true;
      void refetch().then((res) => {
        opening.current = false;
        setRows((res.data?.accounts ?? [])
          .filter((a) => a.state === "unanswered").map((a) => a.id));
      });
    }
    if (!setup && rows !== null) { setRows(null); setStep(0); }
  }, [setup, rows, refetch]);
  const live = people.filter((p) => !p.archived);
  const nameOf = (id: string | null | undefined) =>
    people.find((p) => p.id === id)?.name ?? "someone";
  const pick = useMutation({
    mutationFn: (v: { id: string; member: string | null; count: boolean }) =>
      api.accountPersonSet(v.id, v.member, v.count),
    onSuccess: (r, v) => {
      setErr(null);
      setMoved(v.count && r.would_move
        ? `${r.would_move} charge${r.would_move === 1 ? "" : "s"} changed person.`
        : null);
      qc.setQueryData<typeof q.data>(key, (old) => old && {
        ...old, accounts: (old.accounts ?? []).map((a) => a.id === v.id
          ? { ...a, member: r.member ?? null,
              state: r.member ? "person" : "shared" } : a) });
      qc.invalidateQueries({ queryKey: key });
      qc.invalidateQueries({ queryKey: ["people"] });
      byPersonChanged(qc);
    },
    onError: (e) => setErr(errText(e)) });
  const pickCard = useMutation({
    mutationFn: (v: { u: PeopleCardUser; member: string | null }) =>
      api.cardUserSet(v.u.account_id, v.u.token, v.member),
    onSuccess: (r, v) => {
      setErr(null);
      qc.setQueryData<typeof cq.data>(ckey, (old) => old && {
        ...old, card_users: (old.card_users ?? []).map((u) =>
          cardKey(u) === cardKey(v.u)
            ? { ...u, member: r.member ?? null,
                state: r.member ? "person" : "shared" } : u) });
      qc.invalidateQueries({ queryKey: ckey });
      qc.invalidateQueries({ queryKey: ["people"] });
      byPersonChanged(qc);
    },
    onError: (e) => setErr(errText(e)) });
  if (q.isPending) return null;
  if (q.data === undefined)
    return <FailedLine q={q} what="the household's accounts" />;
  const cardAnswer = (u: PeopleCardUser) =>
    u.state === "person"
      ? `${nameOf(u.member)}${people.find((p) => p.id === u.member)?.archived
          ? " (archived)" : ""}`
      : u.state === "shared" ? "Shared" : "not named yet";
  const cardPicker = (u: PeopleCardUser) => (
    <select aria-label={`Who is ${u.label}?`}
      disabled={!edit || pickCard.isPending}
      value={u.state === "person" ? u.member ?? "" : u.state === "shared"
        ? "shared" : ""}
      onChange={(e) => e.target.value && pickCard.mutate({ u,
        member: e.target.value === "shared" ? null : e.target.value })}>
      {u.state === "unnamed" && <option value="">— not named yet —</option>}
      <option value="shared">Shared</option>
      {live.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      {u.state === "person" && !live.some((p) => p.id === u.member) && (
        <option value={u.member ?? ""}>{nameOf(u.member)} (archived)</option>)}
    </select>);
  const keptCards = (cardRows ?? []).map((k) => cards.find((u) => cardKey(u) === k))
    .filter((u): u is PeopleCardUser => !!u);
  const knownFrom = cq.data?.known_from;
  const noCards = "None of your cards has said who used it yet"
    + (knownFrom ? ` — card users are known from ${mmdd(knownFrom)}.` : ".");
  const openWords = [
    open > 0 && `${open} account${open === 1 ? "" : "s"}`,
    openCards > 0 && `${openCards} card user${openCards === 1 ? "" : "s"}`,
  ].filter(Boolean).join(" and ");
  const answer = (a: PeopleAccount) =>
    a.state === "person"
      ? `${nameOf(a.member)}${people.find((p) => p.id === a.member)?.archived
          ? " (archived)" : ""}'s`
      : a.state === "shared" ? "Shared" : "not answered yet";
  const picker = (a: PeopleAccount, count: boolean) => (
    <select aria-label={`Whose is ${a.name}?`} disabled={!edit || pick.isPending}
      value={a.state === "person" ? a.member ?? "" : a.state === "shared"
        ? "shared" : ""}
      onChange={(e) => e.target.value && pick.mutate({ id: a.id, count,
        member: e.target.value === "shared" ? null : e.target.value })}>
      {a.state === "unanswered" && <option value="">— not answered yet —</option>}
      <option value="shared">Shared</option>
      {live.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      {a.state === "person" && !live.some((p) => p.id === a.member) && (
        <option value={a.member ?? ""}>{nameOf(a.member)} (archived)</option>)}
    </select>);
  const label = (a: PeopleAccount) =>
    <>{a.name}{a.mask && <span className="mut"> ··{a.mask}</span>}</>;
  const s = PEOPLE_SETUP_STEPS[step];
  const kept = (rows ?? []).map((id) => accounts.find((a) => a.id === id))
    .filter((a): a is PeopleAccount => !!a);
  const last = step === PEOPLE_SETUP_STEPS.length - 1;
  const next = () => (last ? onSetup(false) : setStep(step + 1));
  return (
    <div style={{ marginTop: ".8rem" }}>
      {setup && edit ? (
        <div className="card" style={{ margin: ".4rem 0" }}>
          <div className="sub" style={{ marginBottom: ".4rem" }}>
            Step {step + 1} of {PEOPLE_SETUP_STEPS.length}</div>
          <div style={{ display: "flex", gap: ".45rem", alignItems: "center",
                        marginBottom: ".8rem" }}>
            {PEOPLE_SETUP_STEPS.map((x, n) => (
              <span key={x.key} title={`${n + 1}. ${x.title}`}
                style={{ width: 10, height: 10, borderRadius: 5,
                         display: "inline-block",
                         background: n === step ? "var(--amber, #e6b159)"
                           : n < step ? "var(--green, #4a4)" : "var(--line)" }} />))}
          </div>
          <h4 style={{ marginTop: 0 }}>{s.title}</h4>
          {s.key === "cards" && cardRows !== null && keptCards.length === 0 && (
            <p className="mut">{cards.length === 0 ? noCards : s.done}</p>)}
          {s.key === "cards" && keptCards.length > 0 && (
            <table>
              <tbody>
                {keptCards.map((u) => (
                  <tr key={cardKey(u)}>
                    <td>{cardUserWords(u)}
                      {u.state !== "unnamed" && (
                        <span className="mut"> — Saved — {cardAnswer(u)}</span>)}</td>
                    <td style={{ textAlign: "right" }}>{cardPicker(u)}</td>
                  </tr>))}
              </tbody>
            </table>)}
          {s.key === "accounts" && rows !== null && kept.length === 0 && (
            <p className="mut">{s.done}</p>)}
          {s.key === "accounts" && kept.length > 0 && (
            <table>
              <tbody>
                {kept.map((a) => (
                  <tr key={a.id}>
                    <td>{label(a)}
                      {a.state !== "unanswered" && (
                        <span className="mut"> — Saved — {answer(a)}</span>)}</td>
                    <td style={{ textAlign: "right" }}>{picker(a, false)}</td>
                  </tr>))}
              </tbody>
            </table>)}
          <div style={{ marginTop: ".6rem", display: "flex", gap: ".5rem" }}>
            <button className="pri" onClick={next}>{last ? "Done" : "Next"}</button>
            <button onClick={next}>Skip for now</button>
          </div>
        </div>
      ) : (edit && openWords && (
        <p style={{ margin: ".2rem 0" }}>
          {openWords} {open + openCards === 1 ? "has" : "have"} no person yet —{" "}
          <button className="link" onClick={() => onSetup(true)}>answer them</button>
        </p>))}
      <button className="link" onClick={() => { if (!showList) void refetch(); setShowList(!showList); }}>
        {showList ? "Hide accounts" : `Accounts (${accounts.length})`}</button>
      {showList && (
        <table style={{ marginTop: ".4rem" }}>
          <tbody>
            {accounts.map((a) => (
              <tr key={a.id}>
                <td>{label(a)}</td>
                <td style={{ textAlign: "right" }}>
                  {edit ? picker(a, true) : <span className="mut">{answer(a)}</span>}
                </td>
              </tr>))}
          </tbody>
        </table>)}
      {cards.length > 0 && (<>
        {" · "}
        <button className="link" onClick={() => {
          if (!showCards) void cardRefetch(); setShowCards(!showCards); }}>
          {showCards ? "Hide card users" : `Card users (${cards.length})`}</button>
      </>)}
      {showCards && (
        <table style={{ marginTop: ".4rem" }}>
          <tbody>
            {cards.map((u) => (
              <tr key={cardKey(u)}>
                <td>{cardUserWords(u)}</td>
                <td style={{ textAlign: "right" }}>
                  {edit ? cardPicker(u) : <span className="mut">{cardAnswer(u)}</span>}
                </td>
              </tr>))}
          </tbody>
        </table>)}
      {moved && <p className="mut" style={{ margin: ".3rem 0" }}>{moved}</p>}
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
    </div>);
}

// An Amazon account as the list shows it: its label as the order import
// names it, with its orders ("amz-one: 12 orders, 11 charges")
const amazonWords = (a: PeopleAmazonAccount) =>
  `Amazon ${a.account}: ${a.orders} order${a.orders === 1 ? "" : "s"}, `
  + `${a.charges} charge${a.charges === 1 ? "" : "s"}`;

// An Amazon account's answer with the day it starts, when it has one
// ("Sam from 01/15/25 — earlier orders follow the card")
const amazonStartWords = (who: string, starts: string | null | undefined) =>
  starts ? `${who} from ${mmdd(starts)} — earlier orders follow the card`
    : who;

// Whose each Amazon account is: every charge matched to one of its orders
// is that person's, above the card user and the store rules. One list of
// every account, named or not, the ones not named yet first and prompted.
function HouseholdAmazon({ people, edit }: { people: Person[]; edit: boolean }) {
  const qc = useQueryClient();
  const key = ["people", "amazon-accounts"];
  const q = useQuery({ queryKey: key, queryFn: api.peopleAmazonAccounts });
  const [err, setErr] = useState<string | null>(null);
  const [moved, setMoved] = useState<string | null>(null);
  const [show, setShow] = useState(false);
  const live = people.filter((p) => !p.archived);
  const nameOf = (id: string | null | undefined) =>
    people.find((p) => p.id === id)?.name ?? "someone";
  const pick = useMutation({
    mutationFn: (v: { a: PeopleAmazonAccount; member: string | null;
                      starts: string | null }) =>
      // the version the row showed: an answer changed since elsewhere is
      // refused, never half overwritten by the half this row filled in
      api.amazonAccountSet(v.a.account, v.member, v.starts, v.a.version),
    onSuccess: (r, v) => {
      setErr(null);
      setMoved(r.would_move
        ? `${r.would_move} charge${r.would_move === 1 ? "" : "s"} changed person.`
        : null);
      qc.setQueryData<typeof q.data>(key, (old) => old && {
        ...old, amazon_accounts: (old.amazon_accounts ?? []).map((a) =>
          a.account === v.a.account
            ? { ...a, member: r.member ?? null, starts: r.starts ?? null,
                state: r.member ? "person" : "shared",
                version: r.version ?? a.version } : a) });
      qc.invalidateQueries({ queryKey: key });
      byPersonChanged(qc);
    },
    onError: (e) => {
      setErr(errText(e));
      // changed elsewhere (or busy): reload the list as it is now
      if (String(e instanceof Error ? e.message : e).startsWith("409"))
        qc.invalidateQueries({ queryKey: key });
    } });
  const accounts = q.data?.amazon_accounts ?? [];
  if (accounts.length === 0) return null;
  const unnamed = accounts.filter((a) => a.state === "unnamed" && a.orders > 0)
    .length;
  const answer = (a: PeopleAmazonAccount) =>
    a.state === "person"
      ? `${nameOf(a.member)}${people.find((p) => p.id === a.member)?.archived
          ? " (archived)" : ""}`
      : a.state === "shared" ? "Shared" : "not named yet";
  // the person a save of the day alone sends: the row's answer as it is
  // (undefined: no single answer to date)
  const current = (a: PeopleAmazonAccount) =>
    a.state === "shared" ? null : a.state === "person" && a.member
      ? a.member : undefined;
  const picker = (a: PeopleAmazonAccount) => (
    <select aria-label={`Whose is Amazon ${a.account}?`}
      disabled={!edit || pick.isPending}
      value={a.state === "person" ? a.member ?? "" : a.state === "shared"
        ? "shared" : ""}
      onChange={(e) => e.target.value && pick.mutate({ a,
        member: e.target.value === "shared" ? null : e.target.value,
        starts: a.starts ?? null })}>
      {(a.state === "unnamed" || (a.state === "person" && !a.member)) && (
        <option value="">— not named yet —</option>)}
      <option value="shared">Shared</option>
      {live.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      {a.state === "person" && a.member && !live.some((p) => p.id === a.member) && (
        <option value={a.member}>{nameOf(a.member)} (archived)</option>)}
    </select>);
  // the day the answer starts: blank for every order. Saved when the
  // field is left (or Enter), never per keystroke: a year typed digit by
  // digit passes through days nobody meant
  const from = (a: PeopleAmazonAccount) => {
    const who = current(a);
    // a half-typed day reads as blank: it is not a clear
    const commit = (el: HTMLInputElement) => {
      const v = el.validity.badInput ? undefined : el.value;
      if (who !== undefined && v !== undefined
          && (v || null) !== (a.starts ?? null))
        pick.mutate({ a, member: who, starts: v || null });
    };
    return (
      <label className="mut" style={{ marginLeft: ".4rem" }}>From{" "}
        <input type="date" aria-label={`Amazon ${a.account} from`}
          key={a.starts ?? ""} defaultValue={a.starts ?? ""}
          disabled={!edit || pick.isPending || who === undefined}
          onBlur={(e) => commit(e.target)}
          onKeyDown={(e) => { if (e.key === "Enter")
            commit(e.target as HTMLInputElement); }} />
      </label>);
  };
  return (
    <div style={{ marginTop: ".4rem" }}>
      {edit && unnamed > 0 && !show && (
        <p style={{ margin: ".2rem 0" }}>
          {unnamed} Amazon account{unnamed === 1 ? " has" : "s have"} no person
          yet —{" "}
          <button className="link" onClick={() => setShow(true)}>answer them</button>
        </p>)}
      <button className="link" onClick={() => {
        if (!show) void q.refetch(); setShow(!show); }}>
        {show ? "Hide Amazon accounts" : `Amazon accounts (${accounts.length})`}</button>
      {show && (
        <table style={{ marginTop: ".4rem" }}>
          <tbody>
            {accounts.map((a) => (
              <tr key={a.account}>
                <td>{amazonWords(a)}
                  {edit && a.starts && a.state !== "unnamed" && (
                    <span className="mut"> — {amazonStartWords(answer(a),
                      a.starts)}</span>)}</td>
                <td style={{ textAlign: "right" }}>
                  {edit ? <>{picker(a)}{from(a)}</>
                    : <span className="mut">{amazonStartWords(answer(a),
                        a.starts)}</span>}
                </td>
              </tr>))}
          </tbody>
        </table>)}
      {moved && <p className="mut" style={{ margin: ".3rem 0" }}>{moved}</p>}
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
    </div>);
}

function FamilyCard({ onMemberRemoved }: {
  onMemberRemoved?: () => void } = {}) {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const members = useQuery({ queryKey: ["members"], queryFn: api.members });
  const owner = me.data?.role === "owner";
  const invites = useQuery({ queryKey: ["invites"], queryFn: api.invites,
                             enabled: owner });
  const [label, setLabel] = useState("");
  // What the invite will create. View-only is the default because it is
  // the smaller grant: an owner who does not read the dropdown hands out
  // the safer of the two.
  const [invRole, setInvRole] = useState("viewer");
  const [invErr, setInvErr] = useState<string | null>(null);
  // What the mint actually did, not just the link it may or may not have
  // handed back. Hosted keeps the URL — it mails the claim link to the
  // address on the invite, and holding a claimable link is the only
  // mailbox proof the pre-auth claim door gets — so a card rendering
  // `url` alone would draw nothing at all there, leaving the owner unable
  // to tell a sent invitation from a dead button. Read the outcome off the
  // response rather than off the hosted flag: the response is what
  // actually happened. Mirrored in mobile's `inviteOutcome`.
  const [fresh, setFresh] = useState<
    { url: string | null; label: string; emailed: boolean } | null>(null);
  const hosted = !!me.data?.hosted;
  // An invite op moves the invite list and a member op the member list —
  // never both, so each refetches only its own. Rows leave or change on
  // the response; the refetch confirms.
  const invKey = ["invites"];
  const memKey = ["members"];
  const create = useMutation({
    // a durable principal grant — elevation-gated; the sheet collects the
    // proof (passkey, or password + code) when the window is not open
    mutationFn: () => api.inviteCreate(label, invRole),
    onSuccess: (r) => {
      setInvErr(null); setFresh(r); setLabel("");
      // the response has no token hash (the link carries the secret), so
      // the new row only arrives with the refetch
      qc.invalidateQueries({ queryKey: invKey });
    },
    onError: (e) => setInvErr(errText(e)),
  });
  const createOnce = useSingleFlight(create);
  const revoke = useMutation({
    mutationFn: (h: string) => api.inviteRevoke(h),
    onSuccess: (_r, h) => {
      removeFromList<{ invites: Invite[] }, Invite>(
        qc, invKey, "invites", (i) => i.token_hash === h);
      qc.invalidateQueries({ queryKey: invKey });
    } });
  // Changing what somebody may do is a durable grant — elevation-gated,
  // the same proof removing them asks for.
  const setRole = useMutation({
    mutationFn: ({ id, role }: { id: string; role: string }) =>
      api.memberSetRole(id, role),
    // the picker is bound to the cached role, so the pick shows the old
    // value until the cache says otherwise — patch it from the response
    onSuccess: (r, v) => {
      qc.setQueryData<{ users: Member[]; assignable_roles: string[] }>(
        memKey, (old) => old && { ...old, users: old.users.map((u) =>
          u.id === v.id ? { ...u, role: r.role ?? v.role } : u) });
      qc.invalidateQueries({ queryKey: memKey });
    },
    onError: (e) => { if (!String(e).includes("cancelled"))
      window.alert(errText(e)); } });
  const remove = useMutation({
    // identity is the elevation sheet's job; a plain confirm here keeps one
    // stray click from kicking somebody out
    mutationFn: (id: string) => {
      if (!window.confirm("Remove this person from the household?"))
        throw new Error("cancelled");
      return api.memberRemove(id);
    },
    onSuccess: (_r, id) => {
      removeFromList<{ users: Member[] }, Member>(
        qc, memKey, "users", (u) => u.id === id);
      qc.invalidateQueries({ queryKey: memKey });
      // the server also took them off the mail lists
      qc.invalidateQueries({ queryKey: ["settings"] });
      onMemberRemoved?.();
    },
    onError: (e) => { if (!String(e).includes("cancelled"))
      window.alert(errText(e)); } });
  if (members.isPending) return null;
  // a failed roster keeps the card, saying so: gone, it read as nobody
  if (members.data === undefined)
    return (
      <div className="card" style={{ marginTop: "1rem" }}>
        <FailedLine q={members} what="the household's people" />
      </div>);
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>People who can sign in</h2>
      <p className="mut" style={{ marginTop: 0 }}>Everyone here
        sees everything; what differs is
        what they can change.
        {owner && " “Can edit” changes the money; connections, exports, "
                + "billing, who is in the household and deleting the "
                + "account stay yours. Invitations are one-time and "
                + "expire in 7 days."}
        {" "}<Link to="/help?topic=security">How this works</Link>
      </p>
      <table>
        <tbody>
          {members.data.users.map((u) => (<Fragment key={u.id}>
            <tr>
              <td>{u.email}{u.me &&
                <span className="pill g" style={{ marginLeft: 6 }}>you</span>}</td>
              <td className="mut">{ROLE_LABEL[u.role] ?? u.role}
                {/* a timestamp: the day it was in this device's zone */}
                {" · joined "}{mmdd(localDayOf(u.created_at))}</td>
              <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                {owner && !u.me && (<>
                  {/* the picker offers only what an owner may hand out —
                      the server names the list, so the two cannot drift */}
                  <select aria-label={`Role for ${u.email}`} value={u.role}
                    disabled={setRole.isPending && setRole.variables?.id === u.id}
                    title="what this person can do"
                    style={{ marginRight: ".4rem" }}
                    onChange={(e) => setRole.mutate(
                      { id: u.id, role: e.target.value })}>
                    {(members.data.assignable_roles
                      ?? ["member", "viewer"]).map((r) => (
                      <option key={r} value={r}>
                        {ROLE_LABEL[r] ?? r}</option>
                    ))}
                  </select>
                  <button disabled={remove.isPending && remove.variables === u.id}
                    onClick={() => remove.mutate(u.id)}>
                    {remove.isPending && remove.variables === u.id
                      ? "removing…" : "remove"}</button>
                </>)}
              </td>
            </tr>
          </Fragment>))}
          {owner && invites.data === undefined && invites.isError && (
            <tr><td colSpan={3}>
              <FailedLine q={invites} what="the invitations" /></td></tr>)}
          {owner && (invites.data?.invites ?? []).map((i) => (
            <tr key={i.token_hash}>
              <td className="mut">{i.label || "pending invite"}</td>
              <td className="mut">invited · {ROLE_LABEL[i.role] ?? i.role}
                {" · expires "}{mmdd(i.expires_at)}</td>
              <td style={{ textAlign: "right" }}>
                <button disabled={revoke.isPending
                                  && revoke.variables === i.token_hash}
                  onClick={() => confirmThen("revokeInvite",
                    { name: i.label || "" },
                    () => revoke.mutate(i.token_hash))}>
                  {revoke.isPending && revoke.variables === i.token_hash
                    ? "cancelling…" : "Cancel invitation"}</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {owner && (
        <>
          {fresh && (
            <div className="note" style={{ margin: ".6rem 0",
                  background: "rgba(92,181,107,.10)",
                  borderColor: "rgba(92,181,107,.4)",
                  wordBreak: "break-all" }}>
              {fresh.url ? (<>
                Share this one-time link (shown once)<ReloadHold />
                {fresh.emailed
                  ? <>. We also emailed it to <b>{fresh.label}</b>.</>
                  : ":"}<br />
                <b>{fresh.url}</b>{" "}
                <button style={{ marginLeft: 6 }} onClick={async () => {
                  // the link stays on screen; a refused copy says so
                  if (!(await copyText(fresh.url ?? "")))
                    setInvErr("Couldn't copy — select the link and copy "
                              + "it by hand.");
                }}>copy</button>
              </>) : (<>
                Invitation emailed to <b>{fresh.label}</b>. The link works
                once, expires in 7 days, and only that address can use
                it.{" "}
                <button style={{ marginLeft: 6 }}
                  onClick={() => setFresh(null)}>dismiss</button>
              </>)}
            </div>
          )}
          {invErr && <Note tone="bad"
            onDismiss={() => setInvErr(null)}>{invErr}</Note>}
          <div style={{ display: "flex", gap: ".5rem", marginTop: ".6rem",
                        flexWrap: "wrap" }}>
            {/* Hosted mints must NAME an address — the link is mailed
                there and nowhere else — so ask for one on the field
                instead of letting the owner learn it from a refusal. */}
            <input aria-label={hosted ? "Their email address" : "Label"}
                   value={label} type={hosted ? "email" : "text"}
              placeholder={hosted ? "their email address"
                                  : "who's it for? (name or email)"}
              onChange={(e) => setLabel(e.target.value)}
              style={{ flex: 1, minWidth: "12rem", padding: ".5rem",
                       background: "var(--hover)", color: "var(--ink)",
                       border: "1px solid var(--line)",
                       borderRadius: "var(--rs)" }} />
            <select aria-label="What this person can do"
                    value={invRole} title="what this person can do"
              onChange={(e) => setInvRole(e.target.value)}
              style={{ padding: ".5rem", background: "var(--hover)",
                       color: "var(--ink)", border: "1px solid var(--line)",
                       borderRadius: "var(--rs)" }}>
              <option value="viewer">{ROLE_LABEL.viewer}</option>
              <option value="member">{ROLE_LABEL.member}</option>
            </select>
            <button className="pri"
              disabled={create.isPending}
              onClick={() => createOnce()}>
              {create.isPending ? (hosted ? "sending…" : "creating…")
                : hosted ? "Send invitation" : "Create invite link"}</button>
          </div>
          {create.isError && (
            <p style={{ color: "var(--red)" }}>{errText(create.error)}</p>
          )}
        </>
      )}
    </div>
  );
}


// per-provider status + key management, reusing the connect
// hub's guided flows. Secrets stay write-only (presence flags).
function ConnectionsCard({ part, data, hosted = false, onSaved }: {
  /** the linked accounts (Banks & data), or the provider keys a
   *  self-hosted server holds (Advanced) */
  part: "accounts" | "keys";
  data: SettingsData; hosted?: boolean; onSaved: () => void;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState<string | null>(null);
  const conns = useQuery({ queryKey: ["connections"],
                           queryFn: api.connections });
  // Clearing a provider's keys drops exactly the presence flags this card
  // renders, so the row reads "not configured" on the response — the
  // server returns no view to seed from, hence the explicit fields.
  // the server refuses to clear keys while live connections still depend
  // on them (they could never be released upstream afterwards) — that
  // refusal names the institutions, so it must be shown, not swallowed
  const [clearErr, setClearErr] = useState<string | null>(null);
  const clearPlaid = useMutation({ mutationFn: api.plaidKeysClear,
    onSuccess: () => {
      setClearErr(null);
      patchQuery<SettingsData>(qc, ["settings"], {
        plaid_client_id: null, plaid_secret_set: false, plaid_env: null });
      onSaved();
    },
    onError: (e) => setClearErr(errText(e)) });
  const clearMx = useMutation({ mutationFn: api.mxKeysClear,
    onSuccess: () => {
      setClearErr(null);
      patchQuery<SettingsData>(qc, ["settings"], {
        mx_client_id: null, mx_api_key_set: false, mx_env: null });
      onSaved();
    },
    onError: (e) => setClearErr(errText(e)) });
  // a guided flow finished: it wrote keys, links, and accounts of its own
  const done = () => { setOpen(null); onSaved();
                       qc.invalidateQueries({ queryKey: ["settings"] });
                       qc.invalidateQueries({ queryKey: ["accounts"] }); };
  const sfin = (conns.data?.connections ?? []).filter(
    (c) => c.aggregator === "simplefin");
  const row = (label: string, status: React.ReactNode,
               actions: React.ReactNode) => (
    <tr><td style={{ whiteSpace: "nowrap" }}><b>{label}</b></td>
      <td>{status}</td>
      <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>{actions}</td>
    </tr>
  );
  if (part === "accounts")
    return (
      <div className="card" style={{ marginTop: "1rem" }}>
        {/* the account workbench, always open — not minimized, and not a
            copy of the Accounts page: settings up front. Purpose-built
            management rows, every control visible, no pencil to find. The
            Accounts page stays the balances/holdings view. */}
        <h2>Bank connections</h2>
        <p className="mut" style={{ margin: "0 0 .2rem" }}>
          Rename, retype, set primary or excluded, hide, remove — per
          account; sync, fix and shared-accounts per connection.{" "}
          <Link to="/help?topic=accounts">How this works</Link></p>
        <ManageAccounts />
      </div>);
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Data sources &amp; keys</h2>
      <p className="mut" style={{ marginTop: 0 }}>Provider credentials and live feeds — keys are
        stored encrypted and never shown back.{" "}
        <Link to="/help?topic=accounts">How this works</Link></p>
      {clearErr && <p style={{ color: "var(--red)" }}>{clearErr}</p>}
      <table style={{ fontSize: 14 }}>
        <tbody>
          {!hosted && row("Plaid",
            data.plaid_client_id
              ? <>keys set <span className="mut">({data.plaid_client_id.slice(0, 8)}… · {data.plaid_env ?? "production"})</span></>
              : <span className="mut">no keys</span>,
            <>
              <button onClick={() => setOpen(open === "plaid" ? null : "plaid")}>
                {data.plaid_client_id ? "replace keys" : "set up"}</button>
              {data.plaid_client_id && (
                <button style={{ marginLeft: 6 }} disabled={clearPlaid.isPending}
                  onClick={() => clearPlaid.mutate()}>clear</button>)}
            </>)}
          {!hosted && row("MX",
            data.mx_client_id
              ? <>keys set <span className="mut">({data.mx_client_id.slice(0, 8)}… · {data.mx_env ?? "production"})</span></>
              : <span className="mut">no keys</span>,
            <>
              <button onClick={() => setOpen(open === "mx" ? null : "mx")}>
                {data.mx_client_id ? "replace keys" : "set up"}</button>
              {data.mx_client_id && (
                <button style={{ marginLeft: 6 }} disabled={clearMx.isPending}
                  onClick={() => clearMx.mutate()}>clear</button>)}
            </>)}
          {!hosted && row("SimpleFIN",
            sfin.length
              ? <>connected <span className="mut">({sfin.length} bridge{sfin.length > 1 ? "s" : ""})</span></>
              : <span className="mut">not connected</span>,
            <button onClick={() => setOpen(open === "simplefin" ? null : "simplefin")}>
              {sfin.length ? "add / replace token" : "set up"}</button>)}
          {row("API / community scripts",
            <span className="mut">push-based — health under System health</span>,
            <Link className="btn" to="/doctor">System health</Link>)}
        </tbody>
      </table>
      {open === "plaid" && <div style={{ marginTop: "1rem" }}><PlaidFlow onDone={done} /></div>}
      {open === "mx" && <div style={{ marginTop: "1rem" }}><MxFlow onDone={done} /></div>}
      {open === "simplefin" && <div style={{ marginTop: "1rem" }}><SimplefinFlow onDone={done} /></div>}
    </div>
  );
}

// email delivery (SMTP) via the web UI — no docker/.env editing.
// Host anchors the group (clearing it reverts to the operator's env
// fallback); the password is write-only like the LLM key.
function SmtpCard({ data, onSaved }: {
  data: SettingsData; onSaved: () => void;
}) {
  const [host, setHost] = useState(data.smtp_host ?? "");
  const [port, setPort] = useState(String(data.smtp_port ?? 587));
  const [user, setUser] = useState(data.smtp_user ?? "");
  const [from, setFrom] = useState(data.smtp_from ?? "");
  const [pw, setPw] = useState("");             // never prefilled
  const [tls, setTls] = useState(data.smtp_starttls !== false);
  const [err, setErr] = useState<string | null>(null);
  const qc = useQueryClient();
  const save = useMutation({
    scope: SETTINGS_SAVES,
    // seeds ["settings"] from the response — the password-set flag and
    // the sender line read from there
    mutationFn: () => saveSettings(qc, {
      smtp_host: host.trim(), smtp_port: port.trim(),
      smtp_user: user.trim(), smtp_from: from.trim(),
      smtp_starttls: tls,
      ...(pw.trim() ? { smtp_password: pw.trim() } : {}),
    }),
    // the username box takes the saved login's masked form back: a mask
    // left over once the login is gone stands for nothing
    onSuccess: (v) => {
      setErr(null); setPw(""); setUser(v.smtp_user ?? ""); onSaved();
    },
    onError: (e) => setErr(errText(e)),
  });
  const test = useMutation({
    mutationFn: api.smtpTest,
    onSuccess: () => setErr(null),
    onError: (e) => setErr(errText(e)),
  });
  const input = (v: string, set: (s: string) => void, ph: string,
                 type = "text") => (
    <input aria-label={ph} type={type} value={v} placeholder={ph}
      onChange={(e) => set(e.target.value)}
      style={{ width: "100%", padding: ".5rem", background: "var(--hover)",
               border: "1px solid var(--line)", borderRadius: "var(--rs)",
               color: "var(--ink)" }} />
  );
  // Collapsed. Most installs never set this — they fall back to
  // OIKONOME_SMTP_* and work — so six fields sitting open above the
  // recipients they exist to serve are six fields in the way. Open when it
  // IS configured here, because then it is state worth reading.
  return (
    <details className="card disclosure" style={{ marginTop: "1rem" }}
             open={!!data.smtp_host}>
      <summary>
        <b>Email delivery (SMTP)</b>
        <span className="sub">{data.smtp_host
          ? `${data.smtp_host}:${data.smtp_port ?? 587}`
          : "using the operator's OIKONOME_SMTP_* settings"}</span>
      </summary>
      <p className="mut">Where the daily verdict, alerts, invites, and
        feedback emails go out through — any provider works (Proton,
        Fastmail, Gmail app-password…).{" "}
        <Link to="/help?topic=quickstart">How this works</Link></p>
      {err && <p style={{ color: "var(--red)" }}>{err}</p>}
      <div className="field-grid">
        <label>SMTP host{input(host, setHost, "smtp.fastmail.com")}</label>
        <label>Port{input(port, setPort, "587")}</label>
        {/* some relays take their token as the username, so the read
            carries it masked; left as shown it keeps the stored one */}
        <label>Username <span className="sub">
          {data.smtp_user_set ? "(one is set — replace to change)" : ""}</span>
          {input(user, setUser, "you@example.com")}</label>
        <label>Password <span className="sub">
          {data.smtp_password_set
            ? "(one is set — type to replace)" : ""}</span>
          {input(pw, setPw, data.smtp_password_set ? "••••••••" : "",
                 "password")}</label>
        <label>From address{input(from, setFrom, "oikonome@example.com")}</label>
      </div>
      {/* resolve_smtp reads this, so it must be writable here: without the
          control the UI path forces STARTTLS and the documented
          OIKONOME_SMTP_STARTTLS escape hatch stops existing the moment you
          configure SMTP here. */}
      <label style={{ display: "flex", alignItems: "center", gap: ".4rem",
                      marginTop: ".6rem" }}>
        <input type="checkbox" checked={tls}
               onChange={(e) => setTls(e.target.checked)} />
        Use STARTTLS
        <span className="sub">— turn off only for a plain relay on your own
          network that doesn't offer it</span>
      </label>
      <div style={{ display: "flex", gap: ".5rem", marginTop: ".6rem" }}>
        <button className="pri" disabled={save.isPending}
          onClick={() => save.mutate()}>
          {save.isPending ? "saving…" : "Save SMTP settings"}</button>
        <button disabled={test.isPending} onClick={() => test.mutate()}>
          {test.isPending ? "sending…" : "Send test email"}</button>
        {/* every recipient is named, and a partial failure is shown as a
            failure — a single "sent ✓" cannot say WHO got it, which is the
            only question this button is ever pressed to answer. */}
        {test.isSuccess && (
          <span style={{ alignSelf: "center" }}
                className={test.data.failed?.length ? "bad" : "mut"}>
            sent to {test.data.sent_to.join(", ") || "nobody"} via{" "}
            {test.data.via} {test.data.failed?.length ? "" : "✓"}
            {/* the button is pressed to answer "did adding this person
                work?" — an address it deliberately skipped has to be
                named, or the green tick answers a question nobody asked */}
            {test.data.skipped?.map((sk) => (
              <div key={sk.email} className="sub">
                {sk.email} — not sent: {sk.reason}</div>
            ))}
            {test.data.failed?.map((f) => (
              <div key={f.email} style={{ color: "var(--red)" }}>
                {f.email} failed — {f.error}</div>
            ))}</span>
        )}
      </div>
    </details>
  );
}
// ONE place for every AI setting: named backends —
// several at once, local or cloud — and a per-task routing table
// (assistant / categorization / receipts & documents). The bundled env
// backend shows as a built-in row; the legacy single-endpoint keys
// surface as a "Custom endpoint" entry so there is one list to manage,
// and the server folds their stored key in on first save. API keys are
// write-only: the server reports presence, never the value.
// Hosted: only public HTTPS APIs (localhost / LAN blocked by SSRF) —
// copy and placeholders must not suggest Ollama-on-this-machine.
type LlmBackendRow = {
  id: string; name: string; url: string; model: string;
  // extra_body mirrors the api_key contract: the server reports only
  // presence (extra_body_set), "" on save keeps the stored JSON, and an
  // explicit null clears it
  vision_model: string; extra_body: string | null;
  extra_body_set: boolean; api_key_set: boolean;
  api_key?: string;                     // present only when (re)typed
};
const LLM_TASKS: [string, string][] = [
  ["assistant", "Assistant"],
  ["categorize", "Categorization & tags"],
  ["vision", "Receipts & documents"],
];

function LlmCard({ data, hosted = false, onSaved }: {
  data: SettingsData; hosted?: boolean; onSaved: () => void;
}) {
  const seed = (v: SettingsData): LlmBackendRow[] => {
    const rows: LlmBackendRow[] = (v.llm_backends ?? []).map((b) => ({
      id: b.id, name: b.name, url: b.url, model: b.model,
      vision_model: b.vision_model, extra_body: b.extra_body,
      extra_body_set: b.extra_body_set, api_key_set: b.api_key_set,
    }));
    if (!rows.length && v.llm_url) {
      // the legacy JSON options are masked like the per-backend twin, so
      // presence comes from the flag and the value starts blank —
      // "" keeps whatever is stored, and only the clear switch sends null
      rows.push({ id: "legacy", name: "Custom endpoint", url: v.llm_url,
                  model: v.llm_model ?? "",
                  vision_model: v.llm_vision_model ?? "",
                  extra_body: "",
                  extra_body_set: !!v.llm_extra_body_set,
                  api_key_set: v.llm_api_key_set });
    }
    return rows;
  };
  const [backends, setBackends] = useState<LlmBackendRow[]>(() => seed(data));
  const [roles, setRoles] = useState<Record<string, string>>(
    { ...(data.llm_roles ?? {}) });
  // the view the rows on screen were built from: its list versions go
  // with the save, so a list another device saved since is merged rather
  // than replaced. `data` itself moves on every refetch; this does not.
  const [basis, setBasis] = useState<SettingsData>(data);
  // the yes to sending tax documents and checks, held as the endpoints it
  // was given for: a draft that sends them elsewhere shows the box
  // unticked, and going back to where they went shows it ticked again
  const storedRoute = (v: SettingsData) =>
    documentRoute(v.llm_url, seed(v), v.llm_roles ?? {});
  const yesOf = (v: SettingsData) =>
    v.taxdocs_allow_remote_llm ? storedRoute(v) : null;
  const [yesFor, setYesFor] = useState<string | null>(() => yesOf(data));
  const route = documentRoute(basis.llm_url, backends, roles,
                              !(basis.llm_backends ?? []).length);
  const routeMoved = route !== storedRoute(basis);
  const taxOk = yesFor === route;
  const [editing, setEditing] = useState<string | null>(null);
  // vision model for the bundled/env default backend — the top-level
  // config key the receipt reader falls back to when no added backend is
  // routed. The per-backend vision_model fields don't cover it, so a
  // bundled-Ollama-only install needs this input or the value is
  // unreachable from the UI.
  const [bundledVision, setBundledVision] =
    useState(data.llm_vision_model ?? "");
  const reseed = (v: SettingsData) => {
    setBasis(v); setBackends(seed(v)); setRoles({ ...(v.llm_roles ?? {}) });
    setYesFor(yesOf(v)); setBundledVision(v.llm_vision_model ?? "");
  };
  const [err, setErr] = useState<string | null>(null);
  const qc = useQueryClient();
  const save = useMutation({
    scope: SETTINGS_SAVES,
    // seeds ["settings"] from the response; the key-set flags and the
    // bundled-model line read from there
    mutationFn: () => saveSettings(qc, {
      llm_backends: backends.map(
        ({ api_key_set, extra_body_set, ...rest }) => rest),
      llm_roles: roles,
      ...(removesCustomEndpoint(basis, backends) ? { llm_url: "" } : {}),
      // sent only when it was changed here: an import can withdraw the
      // consent while this card is open, and saving something else must
      // not give it back
      ...(taxOk !== !!basis.taxdocs_allow_remote_llm
        ? { taxdocs_allow_remote_llm: taxOk ? "1" : "" } : {}),
      // and said again when the documents go somewhere new: the server
      // drops a stored yes there unless this save carries one
      ...(taxOk && routeMoved ? { taxdocs_allow_remote_llm: "1" } : {}),
      // empty clears; only sent when the input is shown, so installs
      // without a bundled backend never touch the key, and only when it
      // was changed here, so a value saved on another device stands. The
      // save that folds the single custom endpoint into the list retires
      // the key, so that one always says it.
      ...(data.llm_bundled && (basis.llm_url
          || bundledVision.trim() !== (basis.llm_vision_model ?? ""))
        ? { llm_vision_model: bundledVision.trim() } : {}),
    }, basis),
    // the reply is the stored view: the next save is based on it, and the
    // key-set flags show presence instead of a typed secret
    onSuccess: (v) => { setErr(null); setEditing(null); reseed(v); onSaved(); },
    onError: (e) => {
      // moved twice: the stored rows go on screen, as the sentence says
      if (e instanceof SettingsMovedError && e.latest)
        reseed(e.latest as SettingsData);
      setErr(errText(e));
    },
  });
  if (data !== basis && !save.isPending) {
    const follows = aiCardFollows(
      editing !== null || yesFor !== yesOf(basis)
      || JSON.stringify(backends) !== JSON.stringify(seed(basis))
      || JSON.stringify(roles) !== JSON.stringify(basis.llm_roles ?? {})
      || bundledVision !== (basis.llm_vision_model ?? ""), basis, data);
    if (follows === "all") reseed(data);
    else if (follows === "consent") {
      // a tick not saved yet is theirs and stays
      if (yesFor === yesOf(basis)) setYesFor(yesOf(data));
      setBasis({ ...basis,
                 taxdocs_allow_remote_llm: data.taxdocs_allow_remote_llm });
    }
  }
  const isLocal = (url: string) => {
    const h = (url.split("//")[1] ?? "").split(/[/:]/)[0].toLowerCase();
    return !!h && (h === "localhost" || h.endsWith(".local")
      || !h.includes(".") || /^(10\.|192\.168\.|127\.|172\.(1[6-9]|2\d|3[01])\.)/.test(h));
  };
  const pill = (local: boolean) => (
    <span className={"pill " + (local ? "g" : "a")}>
      {local ? "local" : "cloud"}</span>);
  const upsert = (row: LlmBackendRow) => {
    setBackends((bs) => bs.some((b) => b.id === row.id)
      ? bs.map((b) => (b.id === row.id ? row : b)) : [...bs, row]);
    setEditing(null);
  };
  const remove = (id: string) => {
    setBackends((bs) => bs.filter((b) => b.id !== id));
    setRoles((r) => Object.fromEntries(
      Object.entries(r).filter(([, v]) => v !== id)));
  };
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <p className="mut" style={{ marginTop: 0 }}>Optional — everything core works without AI.
        Add one or more OpenAI-compatible backends{hosted
          ? <> — <b>public</b> APIs only (OpenAI, OpenRouter, a cloud
            endpoint you run…); a model on your laptop or home network is
            not reachable from this server</>
          : <> — local (Ollama, LM Studio…, no API key needed) or cloud —
            and pick which one handles each task</>}.{" "}
        <Link to="/help?topic=assistant">How this works</Link></p>
      <p className="mut" style={{ fontSize: 13 }}>
        Free options that work here: <b>Google Gemini</b>, <b>Groq</b>,
        and <b>OpenRouter</b>'s free-routed models. Free tiers generally
        reserve the right to use what you send them to improve their
        models — and what this sends is merchant names from your
        transactions. Read the provider's data policy first.</p>
      {err && <p style={{ color: "var(--red)" }}>{err}</p>}

      <h3 style={{ margin: ".6rem 0 .3rem" }}>Backends</h3>
      {data.llm_bundled && (
        <>
          <div style={{ display: "flex", gap: ".5rem",
                        alignItems: "baseline",
                        padding: ".25rem 0", flexWrap: "wrap" }}>
            <b>{bundledName(data.llm_bundled)}</b>
            <span className="sub">
              {data.llm_bundled.model || "(no model)"}</span>
            {pill(data.llm_bundled.local)}
            <span className="sub">{data.llm_bundled.local
              ? "built-in · managed by the install"
              : `${data.llm_bundled.url} · set by the install`}</span>
          </div>
          <p style={{ margin: ".15rem 0 .4rem" }}><label>
            <span className="sub">Vision model</span>{" "}
            <span className="sub">— reads receipts and documents when the
              bundled (or environment-default) backend handles them;
              backends you add below carry their own vision model.
              Bundled Ollama: <code>./oikonome.sh llm vision</code> pulls
              qwen2.5vl:3b. Empty turns it off.</span><br />
            <input type="text" value={bundledVision}
              placeholder="qwen2.5vl:3b"
              onChange={(e) => setBundledVision(e.target.value)}
              style={{ width: "14rem", padding: ".45rem",
                       background: "var(--hover)",
                       border: "1px solid var(--line)",
                       borderRadius: "var(--rs)", color: "var(--ink)" }} />
          </label></p>
        </>
      )}
      {backends.map((b) => (
        <Fragment key={b.id}>
          <div style={{ display: "flex", gap: ".5rem", alignItems: "baseline",
                        padding: ".25rem 0", flexWrap: "wrap" }}>
            <b>{b.name}</b>
            <span className="sub">{b.model}{b.vision_model
              ? ` · vision ${b.vision_model}` : ""}</span>
            {pill(isLocal(b.url))}
            <span className="sub" style={{ overflow: "hidden",
              textOverflow: "ellipsis", maxWidth: "16rem" }}>{b.url}</span>
            <span style={{ marginLeft: "auto", whiteSpace: "nowrap" }}>
              <button onClick={() =>
                setEditing(editing === b.id ? null : b.id)}>
                {editing === b.id ? "cancel" : "edit"}</button>{" "}
              <button onClick={() => remove(b.id)}>remove</button>
            </span>
          </div>
          {editing === b.id && (
            <LlmBackendForm initial={b} hosted={hosted} onDone={upsert}
                            onCancel={() => setEditing(null)} />
          )}
        </Fragment>
      ))}
      {editing === "new"
        ? <LlmBackendForm hosted={hosted} onDone={upsert}
                          onCancel={() => setEditing(null)} />
        : <p style={{ margin: ".3rem 0" }}>
            <button onClick={() => setEditing("new")}>+ Add backend</button>
          </p>}

      <h3 style={{ margin: ".8rem 0 .3rem" }}>What uses what</h3>
      {/* categorization is NOT LLM-owned: seed rules, the nightly
          per-household model and the trained local classifier run first;
          the routed backend only sees the merchants they all abstain on
          (plus tags and Amazon summaries) */}
      {/* the per-household overlay needs no operator setup — it trains
          from the household's own corrections whether or not a shipped
          model file is mounted, so this line renders unconditionally:
          hiding it on installs without categorizer_active would leave the
          one "what uses what" panel silent about a layer acting nightly */}
      <p className="sub" style={{ margin: "0 0 .35rem", fontSize: 12.5 }}>
        Each night this instance also retrains a small per-household model
        from your accumulated category corrections — it categorizes new
        lookalike merchants on this machine, before any backend below is
        consulted, and your data never leaves the instance.
      </p>
      {data.categorizer_active && (
        <p className="sub" style={{ margin: "0 0 .35rem", fontSize: 12.5 }}>
          A built-in trained classifier also categorizes merchants on this
          machine, after the per-household model — the backend routed to
          Categorization only handles what both abstain on, plus proposal
          tags and Amazon summaries.
        </p>
      )}
      {LLM_TASKS.map(([role, label]) => {
        const eff = data.llm_effective?.[role];
        return (
          <p key={role} style={{ display: "flex", gap: ".6rem",
                                 alignItems: "baseline", flexWrap: "wrap",
                                 margin: ".25rem 0" }}>
            <span style={{ minWidth: "11rem" }}>{label}</span>
            <select aria-label={label} value={roles[role] ?? ""}
                    onChange={(e) => setRoles((r) => {
                      const next = { ...r };
                      if (e.target.value) next[role] = e.target.value;
                      else delete next[role];
                      return next;
                    })}>
              <option value="">
                default{eff ? ` (${eff.model || eff.url})` : " (off)"}
              </option>
              {data.llm_bundled && (
                <option value="bundled">
                  {bundledName(data.llm_bundled)} — {data.llm_bundled.model}
                </option>
              )}
              {backends.map((b) => (
                <option key={b.id} value={b.id}>{b.name} — {b.model}</option>
              ))}
            </select>
            {eff && pill(eff.local)}
          </p>
        );
      })}

      {/* W-2s, 1040s and check images carry a full SSN or bank
          account/routing number, and the vision path sends the whole
          page. That must not ride the consent given for coffee receipts.
          Only meaningful for a REMOTE endpoint — a local model never
          leaves the machine. */}
      <p><label className="mut" style={{ cursor: "pointer" }}>
        <input type="checkbox" checked={taxOk}
               onChange={(e) => setYesFor(e.target.checked ? route : null)}
        />{" "}
        Allow sensitive documents to be sent to my remote model
        {routeMoved && !taxOk && !!basis.taxdocs_allow_remote_llm && (
          <div style={{ marginLeft: "1.4rem", color: "var(--amber)" }}>
            These documents would now go to a different endpoint, so tick
            this again if you want them sent there.
          </div>
        )}
        <div className="sub" style={{ marginLeft: "1.4rem" }}>
          Off by default. W-2 and 1040 imports send an image of the whole
          document, <b>including your Social Security number</b>; reading a
          photographed check sends its face, <b>including the full bank
          routing and account number</b>. Leave this off unless the routed
          endpoint is one you trust with that; it has no effect when the
          model runs locally.
        </div>
      </label></p>
      <button className="pri" disabled={save.isPending || editing !== null}
              title={editing !== null
                ? "finish or cancel the open backend form first" : undefined}
              onClick={() => save.mutate()}>
        {save.isPending ? "saving…" : "Save AI settings"}</button>
    </div>
  );
}

// add/edit one backend. The key field is write-only: a set key shows as
// dots, typing replaces it, and leaving it untouched keeps the stored one.
function LlmBackendForm({ initial, hosted, onDone, onCancel }: {
  initial?: LlmBackendRow; hosted: boolean;
  onDone: (row: LlmBackendRow) => void; onCancel: () => void;
}) {
  const [name, setName] = useState(initial?.name ?? "");
  const [url, setUrl] = useState(initial?.url ?? "");
  const [model, setModel] = useState(initial?.model ?? "");
  const [vision, setVision] = useState(initial?.vision_model ?? "");
  // the stored JSON never comes back from the server (it can carry
  // credentials), so the field starts blank; blank keeps, typing
  // replaces, and the explicit switch clears — the api_key contract
  const [extra, setExtra] = useState(initial?.extra_body || "");
  const [key, setKey] = useState("");            // never prefilled
  // explicit "drop the stored key" switch — a blank field always means
  // "keep", so clearing needs its own control. A row already carrying a
  // pending clear (api_key === "") re-opens with it on.
  const [clearKey, setClearKey] = useState(initial?.api_key === "");
  const [clearExtra, setClearExtra] =
    useState(initial?.extra_body === null);
  const field = (v: string, set: (s: string) => void, ph: string,
                 type = "text", disabled = false) => (
    <input aria-label={ph} type={type} value={v} placeholder={ph} disabled={disabled}
      onChange={(e) => set(e.target.value)}
      style={{ width: "100%", padding: ".45rem", background: "var(--hover)",
               border: "1px solid var(--line)", borderRadius: "var(--rs)",
               color: "var(--ink)" }} />
  );
  return (
    <div style={{ border: "1px solid var(--line)", borderRadius: "var(--rs)",
                  padding: ".6rem .7rem", margin: ".3rem 0" }}>
      <p><label>Name<br />
        {field(name, setName, hosted ? "OpenAI" : "Ollama on my LAN")}
      </label></p>
      <p><label>Endpoint URL<br />
        {field(url, setUrl,
          hosted ? "https://api.anthropic.com" : "http://localhost:11434/v1")}
        <span className="sub">Anthropic (api.anthropic.com), OpenAI, or any
          OpenAI-compatible server; a trailing /v1 is fine</span>
      </label></p>
      <p><label>Model<br />
        {field(model, setModel,
               hosted ? "a model id from that provider" : "llama3.1:8b")}
      </label></p>
      <p><label>Vision model <span className="sub">(optional — reads
        receipt images/PDFs{hosted
          ? "; use a vision-capable model from the same API"
          : <>{" "}; bundled Ollama: <code>./oikonome.sh llm vision</code>{" "}
            pulls qwen2.5vl:3b</>})</span><br />
        {field(vision, setVision,
               hosted ? "same id, if it reads images" : "qwen2.5vl:3b")}
      </label></p>
      <p><label>API key <span className="sub">
        {clearKey
          ? "(will be removed when this is applied and saved)"
          : initial?.api_key
            ? "(entered, not saved yet — leave blank to keep it)"
            : initial?.api_key_set
              ? "(one is set — type to replace, leave untouched to keep it)"
              : hosted ? "(required for most cloud providers)"
                       : "(optional — only for cloud providers)"}</span><br />
        {field(key, setKey,
               !clearKey && (initial?.api_key || initial?.api_key_set)
                 ? "••••••••" : "",
               "password", clearKey)}
      </label></p>
      {initial?.api_key_set && (
        <p><label className="mut" style={{ cursor: "pointer" }}>
          <input type="checkbox" checked={clearKey}
                 onChange={(e) => {
                   setClearKey(e.target.checked);
                   if (e.target.checked) setKey("");
                 }} />{" "}
          Remove the stored API key
          <span className="sub"> — this backend keeps working without one;
            leaving the field above blank keeps the current key</span>
        </label></p>
      )}
      <p><label>Extra request body <span className="sub">(advanced, JSON
        merged into every completion call{hosted ? "" : <> — e.g. gemma's{" "}
          {'{"chat_template_kwargs": {"enable_thinking": false}}'}</>})
        </span><br />
        <textarea rows={2} value={extra} disabled={clearExtra}
          placeholder={initial?.extra_body_set
            ? "JSON options set — leave blank to keep them" : ""}
          onChange={(e) => setExtra(e.target.value)}
          style={{ width: "100%", padding: ".5rem",
                   background: "var(--hover)", color: "var(--ink)",
                   border: "1px solid var(--line)",
                   borderRadius: "var(--rs)",
                   fontFamily: "monospace", fontSize: 12 }} />
      </label></p>
      {initial?.extra_body_set && (
        <p><label>
          <input type="checkbox" checked={clearExtra}
                 onChange={(e) => setClearExtra(e.target.checked)} />{" "}
          Remove the stored JSON options
          <span className="sub"> — leaving the field above blank keeps
            them</span>
        </label></p>
      )}
      <button className="pri" disabled={!url.trim() || !model.trim()}
        onClick={() => onDone({
          id: initial?.id ?? Math.random().toString(36).slice(2, 10),
          name: name.trim() || "Backend", url: url.trim(),
          model: model.trim(), vision_model: vision.trim(),
          // "" keeps the stored JSON, null is the explicit clear —
          // mirrored from the api_key switch above
          extra_body: clearExtra ? null : extra.trim(),
          extra_body_set: initial?.extra_body_set ?? false,
          api_key_set: initial?.api_key_set ?? false,
          // blank never means "drop": an unsaved row's just-typed key is
          // carried forward, and only the explicit switch produces the
          // empty string the server treats as "clear the stored key"
          ...(clearKey ? { api_key: "" }
            : key.trim() ? { api_key: key.trim() }
            : initial?.api_key ? { api_key: initial.api_key } : {}),
        })}>
        {initial ? "apply" : "add"}</button>{" "}
      <button onClick={onCancel}>cancel</button>
      <p className="sub" style={{ margin: ".4rem 0 0" }}>
        Nothing is saved until you hit “Save AI settings” below.</p>
    </div>
  );
}


/** Re-run either guided walkthrough on demand.
 *
 *  Welcome needs its per-step marks CLEARED, not just a link: the wizard
 *  resumes at the first unfinished step, so a completed one would open on
 *  "Finish" and teach nothing. The settings endpoint already treats a null
 *  step value as "forget this mark", so this is a normal save, not a new
 *  API. Retire keeps its own state and only needs ?wizard=1.
 */
// Every step mark, cleared. Typed as a Record over the whole step union so
// a step added to the wizard fails the build until it is listed here too —
// a mark left behind makes the restarted wizard skip that step.
const CLEARED_WIZARD_STEPS: Record<WizardStep, null> = {
  appearance: null, connect: null, sync: null, import: null,
  bills: null, budgets: null, email: null, finish: null,
};

function GuidedSetupCard() {
  const qc = useQueryClient();
  const nav = useNavigate();
  // "continue" only while a step is left: Welcome sends a finished
  // household straight back to Today, so the button would do nothing
  const ob = useQuery({ queryKey: ["onboarding"], queryFn: api.onboarding });
  const [msg, setMsg] = useState<string | null>(null);
  const restart = useMutation({
    scope: SETTINGS_SAVES,
    mutationFn: () => saveSettings(qc, {
      wizard_done: false,
      wizard_steps: CLEARED_WIZARD_STEPS,
    }),
    onSuccess: () => {
      // the step marks are a setting (seeded from the response) and the
      // wizard's progress read; nothing else in the app moved
      qc.invalidateQueries({ queryKey: ["onboarding"] });
      nav("/welcome");
    },
    onError: (e) => setMsg(errText(e)),
  });
  return (
    <div className="card">
      <h2>Setup wizards</h2>
      {/* One vocabulary for all three: "<thing> wizard". Naming them
          separately ("Re-run welcome walkthrough", "Set up a business", …)
          gives one kind of thing three names, and the card then reads like
          three unrelated features. */}
      <p className="sub">Run any wizard again — nothing is deleted, and you
        can skip out at any step.</p>
      {msg && <Note tone="bad">{msg}</Note>}
      <div style={{ display: "flex", gap: ".6rem", flexWrap: "wrap",
                    alignItems: "center", marginTop: ".4rem" }}>
        {/* resumes at the first unfinished step, marks kept */}
        {/* the server's test: everything the wizard sets up already
            exists, whatever its marks say */}
        {ob.data && !ob.data.setup_complete && (
          <button onClick={() => nav("/welcome")}>Finish setup</button>
        )}
        <button disabled={restart.isPending}
                onClick={() => restart.mutate()}>
          {restart.isPending ? "starting…" : "Onboarding wizard"}
        </button>
        {/* Never gated: this button is the only way to set a business up, and
            the Business tab stays hidden until one exists — gating the way in
            on having already been in would make the tab unreachable. */}
        <Link to="/business/setup"><button>
          Business wizard
        </button></Link>
        <Link to="/retirement/setup"><button>
          Retirement wizard
        </button></Link>
      </div>
      <p className="sub" style={{ marginTop: ".5rem" }}>
        The onboarding wizard clears its step marks so it starts from the
        beginning; your accounts, budgets and bills are untouched.
      </p>
    </div>
  );
}

// on-demand job triggers: run the worker task bodies for THIS tenant
// right now (POST /api/jobs/sync · /api/jobs/email)
function MaintenanceCard({ onDone }: { onDone: () => void }) {
  const owner = isOwner(useQuery({ queryKey: ["me"], queryFn: api.me }));
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  const sync = useMutation({
    mutationFn: api.jobsSync,
    onSuccess: (r) => {
      const items = Object.entries(r.results);
      // "a sync is already running" and "you have no connections" both
      // arrive as an empty result set, so they must be told apart by
      // `started` — otherwise the second message answers the first case,
      // telling someone to connect a bank they already connected while its
      // data is being pulled.
      if (r.started === false) {
        setMsg({ text: "A sync is already running — this one didn't start. "
                       + "Give it a minute.", bad: false });
      } else if (!items.length) {
        // connecting a bank is the owner's to do
        setMsg({ text: owner
          ? "No synced connections — connect a bank on the Accounts page "
            + "first."
          : "No synced connections — ask the owner to connect a bank.",
                 bad: false });
      } else {
        setMsg({ text: "Synced — " +
                       items.map(([k, v]) => `${k}: ${v}`).join(" · "),
                 bad: items.some(([, v]) => v.startsWith("error")) });
      }
      onDone();
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  // the send-now email button lives on the Daily email card — beside the
  // recipients it goes to, one door per action
  const busy = sync.isPending;
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Sync now</h2>
      <p className="mut">Your banks sync on their own schedule (hourly by
        default) — this runs one now.</p>
      {msg && <Note tone={msg.bad ? "bad" : "good"}
                   onDismiss={() => setMsg(null)}>{msg.text}</Note>}
      <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap" }}>
        <button disabled={busy} onClick={() => sync.mutate()}>
          {sync.isPending ? "syncing…" : "Sync all connections now"}</button>
      </div>
    </div>
  );
}

// who gets the scheduled mail — a list of people, not a line of text.
//
// The alternative is an `<input>` holding "a@x.com, b@y.com". Three things
// are wrong with that, and only the first is cosmetic:
//
//   * It cannot show STATUS. An address that has never been confirmed and
//     one the provider has been refusing for three days would look exactly
//     like one that works. Silence is this feature's whole failure mode, so
//     a control that cannot show it is the wrong control.
//   * Removing someone would mean editing punctuation. Delete the wrong
//     comma and two addresses silently merge into one invalid one.
//   * It hides the owner. The owner is mailed by construction
//     (`worker._recipients`), but such a field lists only the extras — which
//     is how it comes to READ as the whole list, and how filling it in gets
//     understood as replacing the owner rather than adding to them.
//
// Adds apply IMMEDIATELY (auto-save): pressing Add (or Enter) is the save.
// A typed-but-not-added draft says so on screen — the silent-discard
// failure mode, made visible instead of flushed.
/** The status rows of the outside addresses only — the ones this card
 *  lists; the people who sign in have their own rows and switches. */
function outsideStatus(
    status: NonNullable<SettingsData["email_recipient_status"]>,
    recipients: string[],
    people: { email: string; me?: boolean }[] | undefined) {
  const out = new Set(mailList(recipients, people).outside
    .map((x) => x.toLowerCase()));
  return status.filter((r) => out.has(r.email.toLowerCase()));
}

/** Sending an invitation again, for an outside address's row and for a
 *  listed person's alike: which row is sending, and what came of it. */
function useInviteResend() {
  const qc = useQueryClient();
  const [resendMsg, setResendMsg] = useState<
    { text: string; bad: boolean } | null>(null);
  const [resending, setResending] = useState<string | null>(null);
  const resend = useMutation({
    mutationFn: (email: string) => api.recipientInviteResend(email),
    onMutate: (email) => { setResending(email); setResendMsg(null); },
    onSuccess: (r, email) => {
      const held = resendHeld(r, email);
      setResendMsg(held ? { text: held, bad: true }
        : { text: `Invitation re-sent to ${email}.`, bad: false });
      // the response carries the refreshed per-recipient status — the only
      // part of the settings view a resend can move
      patchQuery<SettingsData>(qc, ["settings"],
        { email_recipient_status: r.email_recipient_status });
    },
    onError: (e) => setResendMsg({ text: errText(e), bad: true }),
    onSettled: () => setResending(null),
  });
  return { resend, resending, resendMsg, setResendMsg };
}

function RecipientsEditor({ recipients, muted, status, people, onChange,
                            onMutedChange, addLock = null }: {
  recipients: string[];
  // everyone who signs in: their addresses are not outside addresses.
  // Absent until the roster is read — no row is offered Remove before then
  people: { email: string; me?: boolean }[] | undefined;
  // addresses opted out of the scheduled mail — the per-person off
  // switch, the owner included; an always-on owner would make
  // "partner gets it, I don't" impossible
  muted: string[];
  status: NonNullable<SettingsData["email_recipient_status"]>;
  onChange: (next: string[]) => void;
  onMutedChange: (next: string[]) => void;
  // why adding a recipient is switched off (a new destination for the
  // household's mail, refused to the shared demonstration login), or null
  addLock?: string | null;
}) {
  const isMuted = (e: string) =>
    muted.some((m) => m.toLowerCase() === e.toLowerCase());
  const toggleMuted = (e: string) =>
    onMutedChange(isMuted(e)
      ? muted.filter((m) => m.toLowerCase() !== e.toLowerCase())
      : [...muted, e.toLowerCase()]);
  const [draft, setDraft] = useState("");
  const [err, setErr] = useState<string | null>(null);
  // "they never got it" is the one thing an owner can act on
  // themselves, so it is a button next to the row rather than a support
  // question. Rotates the link; the old one dies with it.
  // A refusal — most often the 10/hour limit, which is exactly what
  // someone clicking twice will hit — must be shown rather than swallowed,
  // and the pending state has to be per ROW: `resend.isPending` is
  // per-hook, so it would disable every row's button at once.
  const { resend, resending, resendMsg, setResendMsg } = useInviteResend();
  const byEmail = new Map(status.map((s) => [s.email.toLowerCase(), s]));
  const owner = status.find((s) => s.owner);
  // an added address is mailed only after it accepts an invitation, and a
  // server with no public address cannot send one — adding would save an
  // address that never receives anything
  const notify = useQuery({ queryKey: ["notify"], queryFn: api.notifyStatus });
  const needBaseUrl = !!notify.data?.invites_need_base_url;
  const add = () => {
    const v = draft.trim();
    if (!v) return;
    if (needBaseUrl) { setErr(NEED_BASE_URL); return; }
    if (!looksLikeMailbox(v)) {
      setErr("That doesn't look like an email address."); return;
    }
    const dupe = recipientDuplicate(v, recipients, owner?.email);
    if (dupe) {
      // not an error worth a red message — say why nothing happened and
      // clear the box, which is what the person meant anyway
      setErr(dupe); setDraft(""); return;
    }
    setErr(null); setDraft("");
    onChange([...recipients, v]);
  };
  // (settingsIndex mailList) only an address that belongs to nobody who
  // signs in is listed here, with Remove; the owner's own copy is "My
  // email and push", and a person who signs in is removed under Household
  const list = mailList(recipients, people);
  const rows = list.outside.map((e) => ({ email: e, removable: true }));
  return (
    <div>
      <label style={{ display: "block" }}>Other addresses</label>
      {/* one track that may shrink below its content, and rows that wrap:
          an address plus its badge and two buttons is wider than a phone,
          and a grid item that cannot shrink widens the whole card */}
      <div style={{ display: "grid", gap: ".35rem", margin: ".35rem 0 .6rem",
                    gridTemplateColumns: "minmax(0, 1fr)" }}>
        {rows.map((r) => {
          const s = byEmail.get(r.email.toLowerCase());
          const rowMuted = isMuted(r.email);
          return (
            <div key={r.email}
                 style={{ display: "flex", alignItems: "center", gap: ".5rem",
                          flexWrap: "wrap",
                          padding: ".45rem .6rem", background: "var(--hover)",
                          border: "1px solid var(--line)",
                          borderRadius: "var(--rs)",
                          opacity: rowMuted ? 0.6 : 1 }}>
              {/* the per-address switch. Removing a row deletes the
                  address from the list; this keeps it there and just stops
                  its copy. */}
              <input type="checkbox" checked={!rowMuted}
                     aria-label={`${r.email} receives the scheduled email`}
                     title={rowMuted ? "not receiving — tick to resume"
                                     : "receiving — untick to stop their copy"}
                     onChange={() => toggleMuted(r.email)} />
              <span style={{ flex: "1 1 11rem", minWidth: 0, overflow: "hidden",
                             textOverflow: "ellipsis" }}>{r.email}</span>
              {rowMuted
                ? <span style={{ fontSize: 12, whiteSpace: "nowrap",
                                 padding: ".05rem .45rem",
                                 borderRadius: "999px",
                                 border: "1px solid var(--mut)",
                                 color: "var(--mut)" }}
                        title="Opted out of the scheduled email.">
                    not receiving</span>
                : <RecipientBadge status={s} owner={!r.removable} />}
              {/* A failing address needs Resend MOST, so the button cannot
                  hide on invite === "accepted" — that is exactly what a
                  bounced-but-accepted recipient is. Accepting an invite
                  clears the bounce, so re-inviting is the recovery, and it
                  has to be reachable from here. */}
              {r.removable && s && (s.delivery
                || (s.invite !== "accepted" && s.invite !== "declined")) && (
                <button title={`Send the invitation to ${r.email} again`}
                        disabled={resending === r.email}
                        style={{ padding: ".1rem .5rem", lineHeight: 1.4,
                                 fontSize: 12 }}
                        onClick={() => resend.mutate(r.email)}>
                  {resending === r.email ? "sending…"
                    : s.invite ? "Resend" : "Invite"}</button>)}
              {/* a word, not a bare ×: a glyph's meaning lives in a hover
                  title, which a phone never shows, and this is the one
                  control here that cannot be undone by re-typing */}
              {r.removable && (
                <button aria-label={`Remove ${r.email}`}
                        style={{ padding: ".1rem .5rem", lineHeight: 1.4,
                                 fontSize: 12, background: "none",
                                 border: "none", color: "var(--mut)" }}
                        onClick={() => confirmThen("removeRecipient",
                          { name: r.email }, () => onChange(
                            recipients.filter((x) => x !== r.email)))}>Remove</button>)}
            </div>
          );
        })}
      </div>
      {addLock ? (
        <p className="sub" style={{ marginTop: ".3rem",
                                    color: "var(--amber)" }}>{addLock}</p>
      ) : (<>
      <div style={{ display: "flex", gap: ".4rem", flexWrap: "wrap" }}>
        <input value={draft} type="email" placeholder="partner@example.com"
               aria-label="Add an email recipient"
               style={{ flex: "1 1 14rem", minWidth: 0 }}
               onChange={(e) => { setDraft(e.target.value); setErr(null); }}
               // Enter adds — the whole point of this control is that adding
               // someone is one gesture. preventDefault so it can never
               // submit an enclosing form instead.
               onKeyDown={(e) => {
                 if (e.key === "Enter") { e.preventDefault(); add(); }
               }} />
        <button onClick={add} disabled={!draft.trim()}>Add</button>
      </div>
      {/* the failure mode to avoid is a typed address SILENTLY discarded;
          with auto-save there is no Save to flush it, so the truth goes on
          screen instead of a claim of success */}
      {needBaseUrl && !err && (
        <p className="sub" style={{ marginTop: ".3rem",
                                    color: "var(--amber)" }}>{NEED_BASE_URL}</p>
      )}
      {draft.trim() && !err && !needBaseUrl && (
        <p className="sub" style={{ marginTop: ".3rem" }}>
          Not added yet — press Add (or Enter) to save and invite.</p>
      )}
      {err && <Note as="p" tone="bad" style={{ marginTop: ".3rem" }}>{err}</Note>}
      {resendMsg && (
        <Note as="p" tone={resendMsg.bad ? "bad" : "good"} style={{ marginTop: ".3rem" }}
           onDismiss={() => setResendMsg(null)}>{resendMsg.text}</Note>)}
      <p className="sub" style={{ marginTop: ".3rem" }}>
        Adding someone emails them an invitation right away — they start
        receiving the summary once they accept.
      </p>
      {list.warnFixed && (
        <p className="sub" style={{ marginTop: ".3rem",
                                    color: "var(--amber)" }}>
          Right now everyone who can sign in gets household email. Adding
          the first address here makes this a fixed list: the people below
          stop getting email until you add each of them too.</p>)}
      </>)}
    </div>
  );
}

// Which kinds of the household's mail each person on it receives. Each box
// posts the one change it makes and the server applies it to the stored
// choices, so two devices ticking two boxes never undo each other. A muted
// address gets nothing whatever its boxes say, so its row is shown off.
// A cadence the household does not send dims its column — the boxes keep
// their answer for when it is turned on.
function EmailPrefsGrid({ status, sending, onError }: {
  status: NonNullable<SettingsData["email_recipient_status"]>;
  // which cadences the household sends at all
  sending: Partial<Record<string, boolean>>;
  onError: (text: string) => void;
}) {
  const qc = useQueryClient();
  // Taps not yet answered, oldest first. The saves go out one at a time
  // (the scope), and each reply is the whole stored view, which cannot hold
  // a tap still waiting its turn; drawing these over whatever the cache
  // holds keeps a later box from flicking back when an earlier reply lands.
  const [pending, setPending] = useState<
    { id: number; email: string; kind: string; on: boolean }[]>([]);
  const nextId = useRef(0);
  const set = useMutation({
    mutationFn: (v: { email: string; kind: string; on: boolean }) =>
      saveSettings(qc, { email_prefs_set:
        { address: v.email, kind: v.kind, on: v.on } }),
    scope: SETTINGS_SAVES,
    // the box moves on the tap; the reply (the full view) settles it
    onMutate: (v) => {
      const id = ++nextId.current;
      setPending((p) => [...p, { id, ...v }]);
      return { id };
    },
    onError: (e) => {
      onError(errText(e));
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    onSettled: (_r, _e, _v, ctx) =>
      setPending((p) => p.filter((x) => x.id !== ctx?.id)),
  });
  const rows = pending.reduce(
    (acc, x) => withPref(acc, x.email, x.kind, x.on), status);
  if (!rows.length) return null;
  const cell: React.CSSProperties = { padding: ".3rem .4rem",
                                      textAlign: "center" };
  return (
    <div style={{ marginTop: ".8rem", overflowX: "auto" }}>
      <label style={{ display: "block" }}>Who gets which email</label>
      <table style={{ borderCollapse: "collapse", marginTop: ".35rem",
                      fontSize: 13 }}>
        <thead>
          <tr>

              <th style={{ ...cell, textAlign: "left" }}>
                <span className="sr-only">Recipient</span></th>
            {EMAIL_KINDS.map((k) => {
              const off = kindOffNote(k, sending);
              return (
                <th key={k} title={off ?? undefined}
                    style={{ ...cell, fontWeight: 500 }}>
                  {EMAIL_KIND_LABEL[k]}
                  {off && <span className="sub" style={{ display: "block",
                    fontWeight: 400, textTransform: "none" }}>
                    {k === "daily" ? "email off" : "report off"}</span>}
                </th>);
            })}
            <th title="send this address its email as plain text, with no formatting or images"
                style={{ ...cell, fontWeight: 500 }}>{PLAIN_LABEL}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.email} style={{ opacity: r.muted ? 0.6 : 1 }}>
              <td title={r.email}
                  style={{ ...cell, textAlign: "left",
                           maxWidth: "min(16rem, 22vw)",
                           overflow: "hidden", textOverflow: "ellipsis",
                           whiteSpace: "nowrap" }}>
                {r.email}
                {r.owner && <span className="sub"> · you</span>}
                {r.muted && <span className="sub"
                  title="Opted out of the scheduled email."> · not receiving
                  </span>}
              </td>
              {EMAIL_KINDS.map((k) => {
                // A kind the household does not send reads as OFF for
                // everyone — a ticked box under it would claim a report
                // that never goes out. Each person's choice is kept and
                // shows again the moment the report is turned on.
                const off = kindOffNote(k, sending);
                return (
                  <td key={k} style={cell} title={off ?? undefined}>
                    <input type="checkbox" disabled={!!r.muted || !!off}
                      checked={!r.muted && !off && prefOn(r.prefs, k)}
                      aria-label={`${r.email} receives ${
                        EMAIL_KIND_LABEL[k].toLowerCase()} email`}
                      onChange={(e) => set.mutate({ email: r.email, kind: k,
                                                    on: e.target.checked })} />
                  </td>);
              })}
              <td style={cell}>
                <input type="checkbox" disabled={!!r.muted}
                  checked={plainOn(r.prefs)}
                  aria-label={`${r.email} gets plain-text email`}
                  onChange={(e) => set.mutate({ email: r.email,
                    kind: PLAIN_KIND, on: e.target.checked })} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// The one-word answer to "is this person actually getting it". Ordered by
// what matters most: a bouncing address beats a pending invitation, because
// it is a fact rather than a step somebody has yet to take.
// "member" rows appear only when NO list is configured: the worker then
// mails every verified user, so listing the owner alone would have a
// three-person household read "you" while all three get the balances.
function RecipientBadge({ status, owner }: {
  status?: NonNullable<SettingsData["email_recipient_status"]>[number];
  owner: boolean;
}) {
  const pill = (text: string, color: string, title?: string) => (
    <span title={title} style={{ fontSize: 12, whiteSpace: "nowrap",
            padding: ".05rem .45rem", borderRadius: "999px",
            border: `1px solid ${color}`, color }}>{text}</span>);
  if (!status)
    // typed into the box but never saved — the server has no opinion yet
    return pill("not saved yet", "var(--mut)");
  if (status.delivery)
    return pill(status.delivery === "complained"
      ? "marked as spam" : "not arriving", "var(--red)",
      status.delivery_reason ?? undefined);
  if (owner) return pill("you", "var(--mut)");
  if (status.via === "member")
    return pill("receiving — household member", "var(--mut)",
                "No recipient list is configured, so everyone with a "
                + "verified account here receives the daily email. Add an "
                + "address above to make the list explicit.");
  // for everyone else the invitation IS the status, because it is the
  // thing that decides whether mail flows. Deliberately the only pill: one
  // describing the person's own ACCOUNT answers a different question from
  // "did they agree to receive this household's money", and showing both
  // is two pills answering neither.
  if (status.invite === "accepted")
    return pill("invite accepted", "var(--green)",
                "They confirmed — this address receives the email.");
  if (status.invite === "invited")
    return pill("invite sent", "var(--amber, #e6c874)",
                "Waiting for them to confirm. Nothing else is sent to this "
                + "address until they do.");
  if (status.invite === "expired")
    return pill("invite expired", "var(--amber, #e6c874)",
                "The link timed out after 14 days — Resend to send a fresh "
                + "one.");
  if (status.invite === "declined")
    return pill("declined", "var(--mut)",
                "They said no. Re-adding them will not ask again.");
  // saved, but never invited — a restored backup (invitations don't travel
  // in an export) or an invite that couldn't be minted. Actionable, so it
  // says so rather than showing a neutral pill.
  return pill("not invited", "var(--amber, #e6c874)",
              "This address hasn't been asked yet, so it isn't receiving "
              + "the email.");
}

// this instance's mail is not reaching this address, and here is the provider's
// own reason. Shown in Settings → Notifications, which is where both the banner and
// the worker's log line point, so the three agree on one destination.
//
// The tone is deliberate: this is not the user's fault to be scolded for,
// it is a fact they are the only person who can fix, so the card leads with
// what is happening, quotes the provider verbatim, and ends with the one
// control that resolves it.
function DeliveryProblemCard({ state, email }: {
  state: NonNullable<Me["email_delivery"]>; email?: string;
}) {
  const complained = state.state === "complained";
  return (
    <div className="card" style={{ borderColor: "rgba(224,105,93,.4)" }}>
      <h2>Your email isn't arriving</h2>
      <p className="mut">
        {complained
          ? <>Mail to <b>{email}</b> was reported as spam, so the
              scheduled emails are paused.</>
          : <>We couldn't deliver to <b>{email}</b>, so the scheduled emails
              are paused.</>}
      </p>
      {state.reason && (
        <p className="sub" style={{ fontFamily: "monospace" }}>
          {state.bounce_type ? state.bounce_type + ": " : ""}{state.reason}
        </p>)}
      {state.did_you_mean && (
        <p><b>Did you mean {state.did_you_mean}?</b> The domain you have looks
          like a near-miss of a common one.</p>)}
      <p className="sub">
        {complained
          ? "Mark a message as \"not spam\" in your mail client, then change "
            + "and re-confirm the address below to start delivery again."
          : "Fix the address and confirm the link we send to it — that's what "
            + "restarts delivery. Everything you missed stays in the app."}
      </p>
      <Link className="btn" to="/settings/security">Change your email address</Link>
    </div>
  );
}

// Change the login email/username. Re-auth like PasswordCard — the
// /api/email/change door does password + TOTP. On hosted the address
// moves only when the new mailbox presses the button in its confirm mail;
// until then it is shown as pending here, with a way to withdraw it.
function EmailCard({ current, pending, pendingUntil, onChanged }: {
  current?: string; pending: string | null; pendingUntil: string | null;
  onChanged: () => void;
}) {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [email, setEmail] = useState("");
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  // the change voided the recovery sheet; the new one is shown once
  const [recovery, setRecovery] = useState<string[] | null>(null);
  const change = useMutation({
    // the rotation drops every browser's web push but this one's — name it
    mutationFn: async () => {
      const keep = await ownPushEndpoint();
      return api.emailChange(email.trim(), keep);
    },
    onSuccess: (r) => {
      // the change is already saved — the hint is a nudge, never a
      // refusal (some real domains genuinely look like typos of big ones).
      // It rides on the success message so it is impossible to miss and
      // impossible to be blocked by.
      const hint = r.hint ? ` Did you mean ${r.hint}?` : "";
      const cost = r.passkeys_removed
        ? ` ${r.passkeys_removed} passkey(s) were removed — re-add them.`
        : "";
      // the key that proved this change survives when it is the account's
      // last second factor — the same rule the password card reports
      const kept = r.passkeys_kept
        ? ` ${r.passkeys_kept} passkey(s) kept — your only second factor.`
        : "";
      setMsg({ text: (r.pending_email
        ? `Confirmation sent to ${r.pending_email} — your sign-in email `
          + "changes when you press the button in that mail."
        : "Email changed.") + cost + kept + hint + smsPauseNote(qc, r)
        + membersRemovedNote(qc, r)
        // the household's mail list named the old address, and it went
        // with it
        + (r.mail_list_entry_dropped
            ? " Your old address was removed from the household's email "
              + "list — ask the owner to add the new one."
            : ""),
        bad: false });
      setEmail("");
      // The rotation voided the old recovery sheet (the account has a
      // second factor) and this is the one that stands. Its code count
      // rides the same patch.
      const fresh = r.recovery_codes?.length ? r.recovery_codes : null;
      setRecovery(fresh);
      // the heading reads the address off ["me"]. A pending change moved
      // nothing — the sign-in address and its verified state stand — so
      // only the pending line is patched; a completed one moves the address
      patchQuery<Me>(qc, ["me"], {
        ...(r.pending_email
          ? { pending_email: r.pending_email } : { email: r.email }),
        ...(fresh ? { recovery_codes_left: fresh.length } : {}) });
      // the patch covers the address; the pending expiry, the old inbox's
      // bounce state and the verify banner are the server's to recompute
      qc.invalidateQueries({ queryKey: ["me"] });
      onChanged();
    },
    onError: (e) => {
      const m = String(e instanceof Error ? e.message : e);
      if (answerLost(e) && holdsSheet(me.data)) {
        // an account with a second factor has its sheet replaced too
        setRecovery(null);
        lostSheetRefetch(qc);
        setMsg({ text: SHEET_ANSWER_LOST, bad: true });
        return;
      }
      setMsg({ text:
        m.includes("already in use") ? "That email is already in use."
        : m.includes("look like an email") ? "That doesn't look like an email."
        : m.includes("too many requests") ? "Too many attempts - try later."
        : errText(e), bad: true });
    },
  });
  // only takes something away, so no step-up
  const withdraw = useMutation({
    mutationFn: () => api.emailChangeCancel(),
    onSuccess: () => {
      setMsg({ text: `The change to ${pending} was withdrawn.`, bad: false });
      patchQuery<Me>(qc, ["me"], { pending_email: null,
                                   pending_email_expires_at: null });
      qc.invalidateQueries({ queryKey: ["me"] });
    },
    onError: (e) => setMsg({ text: errText(e), bad: true }),
  });
  return (
    <div className="card">
      <h2>Email address</h2>
      <p className="mut">You sign in as <b>{current}</b>. Changing it
        signs you out everywhere else.{" "}
        <Link to="/help?topic=security">How this works</Link></p>
      {pending && (
        <p>Waiting for confirmation: <b>{pending}</b>
          {pendingUntil && <span className="mut"> (the link works until{" "}
            {mmdd(localDayOf(pendingUntil))})</span>}{" "}
          <button disabled={withdraw.isPending}
                  onClick={() => withdraw.mutate()}>
            {withdraw.isPending ? "withdrawing…" : "Withdraw"}</button>
        </p>)}
      {msg && <Note tone={msg.bad ? "bad" : "good"}
                   onDismiss={() => setMsg(null)}>{msg.text}</Note>}
      {recovery && (
        <div className="note good" style={{ display: "block" }}>
          <b>Recovery codes</b> — save these somewhere safe. Each works once
          to sign in if you lose your passkey or authenticator; they won't be
          shown again. The codes you had before no longer work.
          <div style={{ fontFamily: "monospace", fontSize: 14,
               lineHeight: 1.9, userSelect: "all", marginTop: ".4rem" }}>
            {recovery.map((c) => <div key={c}>{c}</div>)}
          </div>
          <RecoverySheetButtons codes={recovery}
            onErr={(text) => setMsg({ text, bad: true })}
            onDone={() => setRecovery(null)} />
        </div>
      )}
      <div className="field-grid" style={{ maxWidth: "26rem" }}>
        <label>New email
          <input type="email" value={email} autoComplete="email"
                 onChange={(e) => setEmail(e.target.value)} /></label>
      </div>
      <button className="pri" style={{ marginTop: ".8rem" }}
              disabled={change.isPending || !email.trim()}
              onClick={() => confirmThen("changeEmail",
                { role: me.data?.role, hosted: me.data?.hosted,
                  name: email.trim() }, () => change.mutate())}>
        {change.isPending ? "saving…" : "Change email"}
      </button>
    </div>
  );
}

function PasswordCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [totp, setTotp] = useState("");
  const [needTotp, setNeedTotp] = useState(false);
  // `on` names the field an error is about: that field is marked invalid
  // and reads the banner as its description
  type On = "current" | "next" | "confirm" | "totp";
  const [msg, setMsg] = useState<{ text: string; bad: boolean; on?: On } | null>(null);
  const errId = useId();
  const errOn = (f: On) => !!msg?.bad && msg.on === f;
  // the change voided the recovery sheet; the new one is shown once
  const [recovery, setRecovery] = useState<string[] | null>(null);

  const change = useMutation({
    // the rotation drops every browser's web push but this one's — name it
    mutationFn: async () => {
      const keep = await ownPushEndpoint();
      return api.passwordChange(current, next, needTotp ? totp : undefined,
                                keep);
    },
    onSuccess: (r) => {
      // the server reports what the rotation actually cost, so a passkey
      // or phone that stops working right after is explained, not a mystery
      const c = r;
      const cost = [
        c.passkeys_removed ? `${c.passkeys_removed} passkey(s) removed` : "",
        // the key that proved this change survives when it is the account's
        // last second factor; unexplained, a passkey that still works after
        // "every passkey was removed" reads as a bug
        c.passkeys_kept
          ? `${c.passkeys_kept} passkey(s) kept — your only second factor`
          : "",
        c.devices_revoked ? `${c.devices_revoked} device(s) signed out` : "",
        c.tokens_revoked ? `${c.tokens_revoked} script token(s) revoked` : "",
      ].filter(Boolean).join(", ");
      setMsg({ text: "Password changed — every other session was signed out"
               + (cost ? `; ${cost}.` : ".") + smsPauseNote(qc, c)
               + membersRemovedNote(qc, r),
               bad: false });
      setCurrent(""); setNext(""); setConfirm(""); setTotp("");
      setNeedTotp(false);
      // The rotation voided the old recovery sheet (the account has a
      // second factor) and this is the one that stands.
      const fresh = r.recovery_codes?.length ? r.recovery_codes : null;
      setRecovery(fresh);
      if (fresh)
        patchQuery<Me>(qc, ["me"], { recovery_codes_left: fresh.length });
      // the rotation empties these lists, and they live on this same page
      qc.invalidateQueries({ queryKey: ["sessions"] });
      qc.invalidateQueries({ queryKey: ["passkeys"] });
      qc.invalidateQueries({ queryKey: ["devices"] });
      qc.invalidateQueries({ queryKey: ["tokens"] });
      invalidateAfterRotation(qc);
    },
    onError: (e) => {
      const m = String(e instanceof Error ? e.message : e);
      if (m.includes("totp_required")) {
        setNeedTotp(true);
        setMsg({ text: "Two-factor is on — enter your 6-digit code to confirm.",
                 bad: true, on: "totp" });
      } else if (m.includes("wrong password")) {
        setMsg({ text: "Current password is wrong.", bad: true, on: "current" });
      } else if (/code_used|already (been )?used/i.test(m)) {
        setTotp("");
        setMsg({ text: "That code was already used — enter the next one " +
                       "from your app.", bad: true, on: "totp" });
      } else if (m.includes("one-time code")) {
        setMsg({ text: "That code didn't match — check your app's clock.",
                 bad: true, on: "totp" });
      } else if (m.includes("at least 10")) {
        setMsg({ text: "New password must be at least 10 characters.",
                 bad: true, on: "next" });
      } else if (m.includes("too many requests")) {
        setMsg({ text: "Too many attempts — try again later.", bad: true });
      } else if (answerLost(e) && holdsSheet(me.data)) {
        // an account with a second factor has its sheet replaced too
        setRecovery(null);
        lostSheetRefetch(qc);
        setMsg({ text: SHEET_ANSWER_LOST, bad: true });
      } else {
        setMsg({ text: errText(e), bad: true });
      }
    },
  });

  const submit = () => {
    if (next !== confirm) {
      setMsg({ text: "New passwords don't match.", bad: true, on: "confirm" });
      return;
    }
    if (next.length < 10) {
      setMsg({ text: "New password must be at least 10 characters.",
               bad: true, on: "next" });
      return;
    }
    setMsg(null);
    confirmThen("changePassword",
      { role: me.data?.role, hosted: me.data?.hosted },
      () => change.mutate());
  };

  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Password</h2>
      <p className="mut">Changing it signs you out everywhere else.{" "}
        <Link to="/help?topic=security">How this works</Link></p>
      {msg && (
        <Note tone={msg.bad ? "bad" : "good"} id={errId}
             onDismiss={() => setMsg(null)}>{msg.text}</Note>
      )}
      {recovery && (
        <div className="note good" style={{ display: "block" }}>
          <b>Recovery codes</b> — save these somewhere safe. Each works once
          to sign in if you lose your passkey or authenticator; they won't be
          shown again. The codes you had before no longer work.
          <div style={{ fontFamily: "monospace", fontSize: 14,
               lineHeight: 1.9, userSelect: "all", marginTop: ".4rem" }}>
            {recovery.map((c) => <div key={c}>{c}</div>)}
          </div>
          <RecoverySheetButtons codes={recovery}
            onErr={(text) => setMsg({ text, bad: true })}
            onDone={() => setRecovery(null)} />
        </div>
      )}
      <div className="field-grid">
        <Field label="Current password" error={errOn("current")} errorId={errId}>
          <input type="password" autoComplete="current-password"
                 value={current}
                 onChange={(e) => setCurrent(e.target.value)} />
        </Field>
        <Field label={<>New password <span className="mut">(at least 10 characters)</span></>}
               error={errOn("next")} errorId={errId}>
          <input type="password" autoComplete="new-password" value={next}
                 onChange={(e) => setNext(e.target.value)} />
        </Field>
        <Field label="Confirm new password" error={errOn("confirm")} errorId={errId}>
          <input type="password" autoComplete="new-password" value={confirm}
                 onChange={(e) => setConfirm(e.target.value)} />
        </Field>
        {needTotp && (
          <Field label="6-digit code from your authenticator" error={errOn("totp")}
                 errorId={errId}>
            <input inputMode="numeric" autoFocus value={totp}
                   onChange={(e) => setTotp(e.target.value)} />
          </Field>
        )}
      </div>
      <button style={{ marginTop: ".5rem" }}
              disabled={change.isPending || !current || !next || !confirm
                        || (needTotp && !totp)}
              onClick={submit}>
        {change.isPending ? "changing…" : "Change password"}
      </button>
    </div>
  );
}

function TwoFactorCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [enroll, setEnroll] = useState<{ secret: string; qr: string } | null>(null);
  // whether that enrolment is for a first authenticator: once one is on,
  // the form is finished, even when the answer that said so was lost
  const [first, setFirst] = useState(false);
  const [code, setCode] = useState("");
  // every door here is elevation-gated (a stolen session must not be able
  // to bolt 2FA on and sign the real owner out, nor strip it) — the
  // request wrapper's sheet collects the proof; no password boxes here
  const [msg, setMsg] = useState<{ text: string; bad: boolean } | null>(null);
  // read before the mutations so confirm's success message can tell a
  // replacement from a first enrolment
  const enabled = !!me.data?.totp_enabled;

  const fail = (e: unknown) => {
    const m = String(e instanceof Error ? e.message : e);
    if (e instanceof NextCodeNeeded) {
      // the sheet may have spent the step the typed code belongs to
      setCode("");
      setMsg({ text: "Confirmed. Enter the next code from your app to " +
                     "turn 2FA off.", bad: false });
    } else if (/code_used|already (been )?used/i.test(m)) {
      setCode("");
      setMsg({ text: "That code was already used — enter the next one " +
                     "from your app.", bad: true });
    } else if (m.includes("last_factor"))
      setMsg({ text: "This is your only two-factor method — add a passkey " +
                     "before turning off your authenticator app.", bad: true });
    else if (m.includes("doesn't match") || m.includes("bad one-time code"))
      setMsg({ text: "That code didn't match — check your app's clock.",
               bad: true });
    else if (m.includes("current one-time code"))
      setMsg({ text: "Two-factor is already on — enter your current code first.",
               bad: true });
    else setMsg({ text: errText(e), bad: true });
  };
  // confirm, turn off and regenerate each replace the recovery codes
  const failSheet = (e: unknown) => {
    if (!answerLost(e)) { fail(e); return; }
    setCode("");
    setRecovery(null);
    lostSheetRefetch(qc);
    setMsg({ text: sheetAnswerLost(me.data), bad: true });
  };

  const start = useMutation({
    mutationFn: () => api.totpEnroll(),
    onSuccess: (r) => { setEnroll(r); setFirst(!enabled); setCode("");
                        setMsg(null); },
    onError: fail,
  });
  const confirm = useMutation({
    mutationFn: () => api.totpConfirm(enroll!.secret, code.trim()),
    onSuccess: (r) => {
      setEnroll(null); setCode("");
      // a first factor or a replaced authenticator returns recovery codes
      if (r.recovery_codes && r.recovery_codes.length)
        setRecovery(r.recovery_codes);
      setMsg({ text: (enabled ? "Your new authenticator is set up — the old "
                       + "one no longer works"
                     : "Two-factor is on") + " — every other session was signed out."
                     + smsPauseNote(qc, r) + membersRemovedNote(qc, r),
                bad: false });
      // the card's whole shape keys on ["me"].totp_enabled, and that key
      // has observers on every page — patch what the response proves
      // instead of refetching it
      patchQuery<Me>(qc, ["me"], { totp_enabled: true, needs_2fa: false,
        ...(r.recovery_codes?.length
          ? { recovery_codes_left: r.recovery_codes.length } : {}) });
      qc.invalidateQueries({ queryKey: ["sessions"] });
      invalidateAfterRotation(qc);
    },
    onError: failSheet,
  });
  // one-time recovery codes to display after enrol / regenerate
  const [recovery, setRecovery] = useState<string[] | null>(null);
  const regen = useMutation({
    // elevation-gated; the live code a TOTP account owes was collected at
    // elevate time, so nothing is typed here
    mutationFn: () => api.recoveryRegenerate(),
    onSuccess: (reply) => {
      const r = reply as typeof reply & SheetSweep;
      setRecovery(r.recovery_codes);
      // the unused-codes count is the batch just minted
      patchQuery<Me>(qc, ["me"],
        { recovery_codes_left: r.recovery_codes.length });
      // the old sheet's holders are signed out with it; tokens, webhooks,
      // invites and the text number are left alone, so only the session
      // and device lists moved
      setMsg(r.other_sessions_signed_out
        ? { text: "Your other browsers and devices were signed out.",
            bad: false } : null);
      for (const k of ["sessions", "devices"])
        qc.invalidateQueries({ queryKey: [k] });
    },
    onError: failSheet,
  });
  const cancelRecovery = useMutation({
    mutationFn: () => api.cancelPendingRecovery(),
    onSuccess: () => {
      setMsg({ text: "Recovery cancelled — your sign-in methods stay as "
                     + "they are.", bad: false });
      patchQuery<Me>(qc, ["me"], { factor_reset_pending: null });
    },
    onError: fail,
  });
  const disable = useMutation({
    // elevation-gated AND the route's own live code — a stolen signed-in
    // tab plus one glimpsed code must not strip the second factor
    mutationFn: () => api.totpDisable(code.trim()),
    onSuccess: (r) => {
      setCode("");
      // a passkey stays, so the old recovery sheet was voided and this is
      // the one that stands — shown like the replace flow's
      if (r.recovery_codes && r.recovery_codes.length)
        setRecovery(r.recovery_codes);
      // the server signs every other session and device out with it
      setMsg({ text: "Two-factor is off — every other session was signed "
                     + "out." + smsPauseNote(qc, r)
                     + membersRemovedNote(qc, r), bad: false });
      invalidateAfterSweep(qc);
      // flip the flag the card keys on now; whether a hosted account is
      // back to owing a second factor depends on its passkeys, which only
      // the server knows — hence the refetch too
      patchQuery<Me>(qc, ["me"], { totp_enabled: false,
        ...(r.recovery_codes?.length
          ? { recovery_codes_left: r.recovery_codes.length } : {}) });
      qc.invalidateQueries({ queryKey: ["me"] });
    },
    onError: failSheet,
  });

  if (me.isPending || me.isLoadingError) return null;
  const busy = start.isPending || confirm.isPending || disable.isPending;

  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Two-step sign-in</h2>
      {msg && (
        <Note tone={msg.bad ? "bad" : "good"}
             onDismiss={() => setMsg(null)}>{msg.text}</Note>
      )}
      {/* one-time recovery codes shown once after enrol/regenerate */}
      {recovery && (
        <div className="note good" style={{ display: "block" }}>
          <b>Recovery codes</b> — save these somewhere safe. Each works once
          to sign in if you lose your authenticator or passkey; they won't be
          shown again.
          <div style={{ fontFamily: "monospace", fontSize: 14,
               lineHeight: 1.9, userSelect: "all", marginTop: ".4rem" }}>
            {recovery.map((c) => <div key={c}>{c}</div>)}
          </div>
          <RecoverySheetButtons codes={recovery}
            onErr={(text) => setMsg({ text, bad: true })}
            onDone={() => setRecovery(null)} />
        </div>
      )}
      {/* The recovery notice sends people here, and someone already
          signed in makes no new sign-in to cancel it — so the cancel lives
          on the card itself. */}
      {me.data.factor_reset_pending && (
        <p className="sub" style={{ color: "var(--amber)" }}>
          Someone asked for a recovery that removes this account's
          two-factor methods. It lands {mmdd(localDayOf(me.data.factor_reset_pending))}.
          {" "}Not you?{" "}
          <button disabled={cancelRecovery.isPending}
            onClick={() => cancelRecovery.mutate()}>
            {cancelRecovery.isPending ? "cancelling…" : "Cancel it"}</button>
        </p>
      )}
      {/* This panel must stay OUTSIDE the `enabled` branch: a passkey-only
          account also has recovery codes (they are the escape hatch when
          the key is lost), and inside the branch it would have no way to
          see how many were left or mint new ones — leaving the person who
          most needs the escape hatch as the one who cannot reach it.
          Either shape confirms through the elevation sheet. */}
      {me.data.recovery_codes_left !== undefined && (
        <p className="sub">
          Recovery codes: <b>{me.data.recovery_codes_left}</b> unused
          {me.data.recovery_codes_left <= 2 &&
            <span style={{ color: "var(--amber)" }}> — running low</span>}
          {" · "}
          <button disabled={busy || regen.isPending}
            style={{ background: "none", border: "none", padding: 0,
              color: "var(--blue)", cursor: "pointer", font: "inherit",
              textDecoration: "underline" }}
            onClick={() => regen.mutate()}>
            {regen.isPending ? "generating…" : "regenerate"}</button>
        </p>
      )}
      {enroll && !(first && enabled) ? (
        <>
          <p className="mut">Scan this QR with your authenticator app (or type
            the secret in manually), then enter the 6-digit code it shows to
            confirm.</p>
          {enroll.qr && (
            <img src={enroll.qr} alt="Authenticator setup QR code"
                 width={180} height={180}
                 style={{ display: "block", background: "#fff", padding: 8,
                          borderRadius: 8, margin: ".2rem 0 .6rem" }} />
          )}
          <p>Secret (base32):{" "}
            <code style={{ userSelect: "all" }}>{enroll.secret}</code></p>
          <div className="field-grid">
            <label>6-digit code from your authenticator
              <input inputMode="numeric" autoComplete="one-time-code" autoFocus
                     value={code} onChange={(e) => setCode(e.target.value)} />
            </label>
          </div>
          <div style={{ marginTop: ".5rem", display: "flex", gap: ".5rem" }}>
            <button className="pri" disabled={busy || !code.trim()}
                    onClick={() => confirm.mutate()}>
              {confirm.isPending ? "confirming…"
                : enabled ? "Confirm and replace" : "Confirm and enable"}
            </button>
            <button disabled={busy}
                    onClick={() => { setEnroll(null); setCode(""); setMsg(null); }}>
              cancel
            </button>
          </div>
        </>
      ) : enabled ? (
        <>
          <p><span className="pill g">enabled</span>{" "}
            <span className="mut">Signing in requires your password and a
            6-digit code.</span></p>
          <div className="field-grid">
            <label>Current 6-digit code <span className="mut">(to turn 2FA off)</span>
              <input inputMode="numeric" autoComplete="one-time-code"
                     value={code} onChange={(e) => setCode(e.target.value)} />
            </label>
          </div>
          <button style={{ marginTop: ".5rem" }}
                  disabled={busy || !code.trim()}
                  onClick={() => disable.mutate()}>
            {disable.isPending ? "turning off…" : "Turn off 2FA"}
          </button>
          {/* Turning off needs a code from the authenticator, so someone
              who LOST it has no way out from here. Replacing goes through
              the confirm-it's-you sheet instead, where "Lost your
              authenticator?" takes the password and a recovery code. */}
          <p className="mut" style={{ fontSize: 13, marginTop: ".6rem" }}>
            New phone or lost your authenticator?{" "}
            <button disabled={busy}
              style={{ background: "none", border: "none", padding: 0,
                color: "var(--blue)", cursor: "pointer", font: "inherit",
                textDecoration: "underline" }}
              onClick={() => { setCode(""); start.mutate(); }}>
              {start.isPending ? "starting…" : "Replace authenticator"}</button>
          </p>
        </>
      ) : (
        <>
          <p className="mut">Add a second factor: after your password, sign-in
            asks for a 6-digit code from an authenticator app. Confirming
            enrollment signs out every other session.{" "}
            <Link to="/help?topic=security">How this works</Link></p>
          <p className="mut" style={{ fontSize: 13 }}>
            You'll confirm it's you first, so someone who steals a
            signed-in tab can't turn on 2FA and lock you out of your own
            account.</p>
          <button disabled={busy} onClick={() => start.mutate()}>
            {start.isPending ? "starting…" : "Enable 2FA"}
          </button>
        </>
      )}
    </div>
  );
}

/** A household member's own daily-email switch. The household schedule
 *  (hour, verdict-only vs full) is the owner's; this only says whether the
 *  mail reaches THIS inbox — POST /api/me/email toggles my address in
 *  the household's mute list; without it a viewer hits a 403 trying to
 *  reach any email setting at all. */
function MyEmailCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  // who the worker actually mails: the saved list and each address's
  // invitation, and whether this server can send invitations at all
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const notify = useQuery({ queryKey: ["notify"], queryFn: api.notifyStatus });
  const d = me.data?.daily_email;
  const [err, setErr] = useState<string | null>(null);
  const set = useMutation({
    mutationFn: (muted: boolean) => api.meEmail(muted),
    // the label reads ["me"].daily_email.muted and the response says what
    // it now is — patch it; that key has observers on every page
    // (the mute door answers `muted`, the kind door `prefs`; one reply
    // shape covers both, so each reads its own key)
    onSuccess: (r, muted) => { setErr(null);
      qc.setQueryData<Me>(["me"], (old) => old && old.daily_email && {
        ...old, daily_email: { ...old.daily_email,
                               muted: r.muted ?? muted } }); },
    onError: (e) => setErr(errText(e)),
  });
  // one kind on or off for my own inbox; the box moves on the tap and the
  // reply (my whole row) settles it
  const pref = useMutation({
    mutationFn: (v: { kind: EmailKind | typeof PLAIN_KIND; on: boolean }) =>
      api.meEmailPref(v.kind, v.on),
    onMutate: (v) => qc.setQueryData<Me>(["me"], (old) =>
      old && old.daily_email && { ...old, daily_email: { ...old.daily_email,
        prefs: { ...old.daily_email.prefs, [v.kind]: v.on } } }),
    onSuccess: (r) => { setErr(null);
      qc.setQueryData<Me>(["me"], (old) => old && old.daily_email && {
        ...old, daily_email: { ...old.daily_email,
                               prefs: r.prefs ?? old.daily_email.prefs } }); },
    onError: (e) => { setErr(errText(e));
      qc.invalidateQueries({ queryKey: ["me"] }); },
  });
  if (!d) return null;
  const owner = me.data?.role === "owner";
  const line = myDailyFrom(me.data, settings.data,
                           notify.data?.invites_need_base_url)!;
  return (
    <div className="card">
      <h2>My email and push</h2>
      <p className="mut">
        The household's daily email goes out at <b>{hourLabel(d.hour)}</b>
        {" "}as {d.summary ? "the short email" : "the full email"} —
        whether household email reaches <b>your</b> inbox is yours:
      </p>
      {!d.on && <p className="mut">{owner
        ? "The daily email is turned off for the household right now — "
          + "Household schedule turns it on."
        : "The owner has the daily email turned off for the household "
          + "right now."}</p>}
      <p>
        <b>{line.text}</b>{" "}
        {/* a mute stops every kind of household mail, not just the daily
            one, so lifting it must stay reachable while the daily is off */}
        {(d.on || d.muted) && (
          <button className={d.muted ? "pri" : ""} disabled={set.isPending}
                  onClick={() => set.mutate(!d.muted)}>
            {d.muted ? "Unmute me" : "Turn off for me"}
          </button>
        )}
      </p>
      {d.muted && <p className="mut">Unmute to choose which emails you get.</p>}
      <div style={{ display: "flex", gap: ".9rem", flexWrap: "wrap",
                    opacity: d.muted ? 0.6 : 1 }}>
        {EMAIL_KINDS.map((k) => {
          const off = kindOffNote(k, d.cadences);
          return (
            <label key={k} className="check" title={off ?? undefined}>
              <input type="checkbox" disabled={d.muted || pref.isPending || !!off}
                     checked={!d.muted && !off && prefOn(d.prefs, k)}
                     onChange={(e) => pref.mutate({ kind: k,
                                                    on: e.target.checked })} />
              {EMAIL_KIND_LABEL[k]}
              {off && <span className="mut">
                {" "}({k === "daily" ? "email off" : "report off"})</span>}
            </label>);
        })}
        <label className="check" title="send my email as plain text, with no formatting or images">
          <input type="checkbox" disabled={d.muted || pref.isPending}
                 checked={plainOn(d.prefs)}
                 onChange={(e) => pref.mutate({ kind: PLAIN_KIND,
                                                on: e.target.checked })} />
          {PLAIN_LABEL}
        </label>
      </div>
      {err && <p className="mut">{err}</p>}
    </div>
  );
}

/** A household member's own push switch — the web twin of the mail mute:
 *  the household's push notices (the daily verdict, alerts, reports) stop
 *  reaching THIS person's browsers and phones; the devices stay registered
 *  and notices about their own account still arrive. POST /api/me/push,
 *  a door every role holds. The browser's own subscription is offered
 *  here too, since a non-owner has no other way to turn it on. */
function MyPushCard() {
  const qc = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  const notify = useQuery({ queryKey: ["notify"], queryFn: api.notifyStatus });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = useMutation({
    mutationFn: (muted: boolean) => api.mePush(muted),
    onSuccess: (r) => { setErr(null);
      qc.setQueryData<Me>(["me"], (old) => old && { ...old, push_muted: r.muted });
      // the owner's roster reads the same switch
      qc.invalidateQueries({ queryKey: ["members"] }); },
    onError: (e) => setErr(errText(e)),
  });
  // older servers carry no switch; the card then says nothing about it
  if (!me.data || me.data.push_muted === undefined) return null;
  const muted = !!me.data.push_muted;
  const status = notify.data;
  const grantLock = sharedLock(me.data, "grant");
  const blocked = browserPushBlocked();
  const enable = async () => {
    if (!status?.vapid_public_key || grantLock) return;
    setBusy(true); setErr(null);
    try {
      const r = await enableBrowserPush(status.vapid_public_key);
      if (!r.ok) { setErr(r.reason); return; }
      qc.setQueryData<NotifyStatus>(["notify"],
        (old) => old && { ...old, push_subscribed: true });
    } catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };
  const disable = async () => {
    setBusy(true);
    try {
      await disableBrowserPush();
      qc.setQueryData<NotifyStatus>(["notify"],
        (old) => old && { ...old, push_subscribed: false });
    } catch (e) { setErr(errText(e)); }
    finally { setBusy(false); }
  };
  return (
    <div className="card">
      <p>
        <b>Household push to my phones and browsers:{" "}
          {muted ? "off." : "on."}</b>{" "}
        <button className={muted ? "pri" : ""} disabled={set.isPending}
                onClick={() => set.mutate(!muted)}>
          {muted ? "Turn push back on" : "Turn off for me"}
        </button>
      </p>
      <p className="mut">
        The daily email's push, alerts and reports. Notices about your own
        sign-in, household security warnings and your own test push always
        arrive.{" "}
        <Link to="/help?topic=security">How this works</Link>
      </p>
      {status?.push_available && (
        <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap",
                      alignItems: "center" }}>
          <span className="mut">This browser:</span>
          <button disabled={busy || blocked || !!grantLock}
                  title={grantLock ?? (blocked
                    ? "Browsers only allow notifications on https:// or localhost"
                    : "")}
                  onClick={enable}>
            {status.push_subscribed ? "re-enable" : "enable"}</button>
          {status.push_subscribed && (
            <button disabled={busy} onClick={disable}>disable</button>)}
          {!grantLock && blocked && (
            <span className="mut" style={{ fontSize: 12 }}>
              needs <b>https</b> — this page is on http, so the browser will
              not allow it</span>)}
          {grantLock && (
            <span style={{ fontSize: 12, color: "var(--amber)" }}>{grantLock}</span>)}
        </div>
      )}
      {err && <p className="mut">{err}</p>}
    </div>
  );
}

// Consented support access — the tenant grants a bounded, revocable
// window during which an operator's data-touching actions are permitted
// and audited. Default (no grant) = the operator sees no data.
function SupportAccessCard({ owner }: { owner: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["support-access"], queryFn: api.supportAccess });
  const [hours, setHours] = useState(24);
  const [reason, setReason] = useState("");
  const [err, setErr] = useState<string | null>(null);
  // The card is one of two faces keyed on the cached `granted`, so each
  // write patches that before anything else. The grant's expiry is the
  // server's clock plus the hours — close enough to show, so the refetch
  // that follows is for the exact timestamp, not the flip.
  const inval = () => qc.invalidateQueries({ queryKey: ["support-access"] });
  type Grant = { granted: boolean; expires_at: string | null;
                 reason: string | null };
  const grant = useMutation({
    // a stolen session alone must not open a support window — the route
    // is elevation-gated and the sheet collects the proof
    mutationFn: () => api.supportAccessGrant(hours, reason.trim()),
    onSuccess: () => {
      patchQuery<Grant>(qc, ["support-access"], {
        granted: true, reason: reason.trim() || null,
        expires_at: new Date(Date.now() + hours * 3600_000).toISOString() });
      setReason(""); setErr(null); inval();
    },
    onError: (e) => setErr(errText(e)),
  });
  const revoke = useMutation({
    mutationFn: () => api.supportAccessRevoke(),
    // nothing left to learn from the server after a revoke — the patch is
    // the whole truth
    onSuccess: () => patchQuery<Grant>(qc, ["support-access"],
      { granted: false, expires_at: null, reason: null }),
  });
  if (q.isPending || q.isLoadingError) return null;
  const g = q.data;
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Support access</h2>
      <p className="mut">Whoever runs this instance can never see your data
        unless you grant it. A grant is time-boxed, revocable, and every access it
        allows is logged.{" "}
        <Link to="/help?topic=security">How this works</Link></p>
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
      {g.granted ? (
        <Note tone="good" style={{ display: "block" }}>
          Support access is <b>on</b>{g.expires_at &&
            <> until {new Date(g.expires_at).toLocaleString()}</>}.
          {g.reason && <div className="sub">Reason: {g.reason}</div>}
          {owner && <button style={{ marginTop: ".5rem" }}
            disabled={revoke.isPending}
            onClick={() => revoke.mutate()}>revoke now</button>}
        </Note>
      ) : owner ? (
        <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap",
                      alignItems: "center" }}>
          <label className="mut" style={{ fontSize: 13 }}>for{" "}
            <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              <option value={1}>1 hour</option>
              <option value={24}>24 hours</option>
              <option value={72}>3 days</option>
              <option value={168}>7 days</option>
            </select></label>
          <input aria-label="Reason (optional)" value={reason} placeholder="reason (optional)"
                 style={{ minWidth: "14rem" }}
                 onChange={(e) => setReason(e.target.value)} />
          <button className="pri" disabled={grant.isPending}
                  onClick={() => grant.mutate()}>grant support access</button>
        </div>
      ) : (
        <p className="mut">Only the account owner can grant support access.</p>
      )}
    </div>
  );
}

function SessionsCard() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["sessions"], queryFn: api.sessions });
  const devQ = useQuery({ queryKey: ["devices"], queryFn: api.devices });
  const [allErr, setAllErr] = useState<string | null>(null);
  // signing any other session or device out is elevation-gated on the
  // server; the request wrapper's sheet collects the proof
  const stepErr = (e: unknown) => setAllErr(errText(e));
  const devRevoke = useMutation({
    mutationFn: (body: { id: string }) => api.deviceRevoke(body),
    // the device leaves the list on the response; the refetch confirms
    onSuccess: (_r, v) => { setAllErr(null);
      removeFromList<{ devices: MobileDevice[] }, MobileDevice>(
        qc, ["devices"], "devices", (d) => d.id === v.id);
      qc.invalidateQueries({ queryKey: ["devices"] }); },
    onError: stepErr,
  });
  const revoke = useMutation({
    mutationFn: async (body: { all_others?: boolean; id?: string }) => {
      // kicking any other session drops the other browsers' push
      // subscriptions; name this browser's so it keeps its own
      const keep = await ownPushEndpoint();
      return api.sessionRevoke(keep ? { ...body, keep_push_endpoint: keep }
                                    : body);
    },
    // one row, or every row but this one, leaves on the response; the
    // refetch confirms. Signing out everywhere else also signs the phones
    // out, which is the only time the device list moves here.
    onSuccess: (_r, v) => { setAllErr(null);
      removeFromList<{ sessions: Session[] }, Session>(
        qc, ["sessions"], "sessions",
        (s) => v.all_others ? !s.current : s.id === v.id);
      qc.invalidateQueries({ queryKey: ["sessions"] });
      if (v.all_others) qc.invalidateQueries({ queryKey: ["devices"] }); },
    onError: stepErr,
  });
  if (q.isPending) return null;
  // a failed read keeps the card, saying so: gone, it read as signed in
  // nowhere else
  if (q.data === undefined)
    return (
      <div className="card" style={{ marginTop: "1rem" }}>
        <h2>Where you're signed in</h2>
        <FailedLine q={q} what="the browsers you are signed in on" />
      </div>);
  // a shared login's roster is other visitors' — the server withholds it,
  // and an empty "where you're signed in" card would be untrue
  if (q.data.hidden) return null;
  const rows = q.data.sessions;
  const devs = devQ.data?.devices ?? [];
  // One list: a browser and a phone are both "somewhere I am signed in".
  // Each row has a plain name, when it was last used, and its own sign-out,
  // which asks first.
  type Row = { key: string; name: string; current: boolean; facts: string[];
               busy: boolean; out: () => void };
  const list: Row[] = [
    ...rows.map((x) => ({
      key: `s${x.id}`, name: browserLabel(x.user_agent), current: !!x.current,
      // when it was last used, where it connects from and when it expires
      // (settingsIndex browserFacts): the address is what tells two
      // sign-ins from the same kind of browser apart. Timestamps are each
      // the day it was in this device's zone, not the UTC date
      facts: browserFacts(x, (iso) => mmdd(localDayOf(iso))),
      busy: revoke.isPending && (revoke.variables?.id === x.id
                                 || !!revoke.variables?.all_others),
      out: () => revoke.mutate({ id: x.id }) })),
    ...devs.map((d) => ({
      key: `d${d.id}`, current: false,
      name: d.device_name || (d.platform === "ios" ? "iPhone"
        : d.platform === "android" ? "Android phone" : "Phone"),
      facts: [d.last_seen ? `last used ${mmdd(d.last_seen)}`
                          : `added ${mmdd(d.created_at)}`,
              ...(d.push === "dead" ? ["push broken (open the app)"] : [])],
      busy: devRevoke.isPending && devRevoke.variables?.id === d.id,
      out: () => devRevoke.mutate({ id: d.id }) })),
  ].sort((a, b) => Number(b.current) - Number(a.current));
  return (
    <div className="card" style={{ marginTop: "1rem" }}>
      <h2>Where you're signed in</h2>
      <p className="mut">Every browser and phone signed in as you. Sign out
        one you don't recognise or no longer have.{" "}
        <Link to="/help?topic=security">How this works</Link></p>
      <StaleLine query={q} />
      {/* the phones are their own read: a failed one is not "no phones" */}
      {devQ.data === undefined && devQ.isError && (
        <FailedLine q={devQ} what="the phones you are signed in on" />)}
      <table>
        <tbody>
          {list.map((r) => (
            <tr key={r.key}>
              <td>{r.name}
                {r.current && <span className="pill g" style={{ marginLeft: 6 }}>this browser</span>}
              </td>
              {/* each fact whole, spaced rather than dotted: in a narrow
                  cell a separator would end one line or start the next */}
              <td className="mut">
                {r.facts.map((t) => (
                  <span key={t} style={{ display: "inline-block",
                                         whiteSpace: "nowrap",
                                         marginRight: ".7rem" }}>{t}</span>))}
              </td>
              <td style={{ textAlign: "right" }}>
                {!r.current && (
                  <button disabled={r.busy}
                          title={`Sign ${r.name} out`}
                          style={{ whiteSpace: "nowrap" }}
                          onClick={() => confirmThen("signOutOne",
                            { name: r.name }, r.out)}>
                    {r.busy ? "signing out…" : "Sign out"}
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {list.some((r) => !r.current) && (
        <>
          {allErr && <Note tone="bad"
            onDismiss={() => setAllErr(null)}>{allErr}</Note>}
          <div style={{ display: "flex", gap: ".5rem", marginTop: ".5rem",
                        flexWrap: "wrap", alignItems: "center" }}>
            <button disabled={revoke.isPending}
                    onClick={() => confirmThen("signOutOthers", {},
                      () => revoke.mutate({ all_others: true }))}>
              Sign out everywhere else
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function browserLabel(ua: string) {
  if (!ua) return "Unknown device";
  if (/python|httpx|curl/i.test(ua)) return "API client";
  const browser = /firefox/i.test(ua) ? "Firefox"
    : /edg/i.test(ua) ? "Edge"
    : /chrome|chromium/i.test(ua) ? "Chrome"
    : /safari/i.test(ua) ? "Safari" : null;
  const os = /iphone|ipad/i.test(ua) ? "iOS"
    : /android/i.test(ua) ? "Android"
    : /windows/i.test(ua) ? "Windows"
    : /mac os/i.test(ua) ? "macOS"
    : /linux/i.test(ua) ? "Linux" : null;
  if (browser && os) return `${browser} on ${os}`;
  if (browser) return browser;
  if (/mobile/i.test(ua)) return "Mobile browser";
  return ua.slice(0, 40);
}


// ---- default home page, per client ----
// Household-level like `theme` (the settings document has no per-user
// half): where the web app opens, and which tab the mobile app opens on.
// Both halves are editable from both clients so the phone can set the
// laptop's landing page and vice versa.
function HomePageCard() {
  const qc = useQueryClient();
  // two picks a moment apart commit in the order they were made; the
  // sequencing below keeps a failed older pick from undoing a newer one
  const saveQueued = useQueuedSettingsSave(qc);
  const q = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const meQ = useQuery({ queryKey: ["me"], queryFn: api.me });
  const [err, setErr] = useState<string | null>(null);
  // Per-KEY request sequencing (the two selects are independent saves):
  // a slower request for the same key must neither roll back nor
  // overwrite a later one that already landed — and saveSettings writes
  // the whole document back, so even a slow SUCCESS would revert a newer
  // choice unless the newest value is re-applied on top of it.
  const seq = useRef<Record<string, number>>({});
  const latest = useRef<Record<string, string>>({});
  // a viewer cannot write settings; the card is editing chrome
  if (!canEdit(meQ) || !q.data) return null;
  const set = (key: "home_web" | "home_mobile", value: string) => {
    const prev = q.data?.[key];
    const mine = (seq.current[key] = (seq.current[key] ?? 0) + 1);
    latest.current[key] = value;
    patchQuery<SettingsData>(qc, ["settings"], { [key]: value });
    saveQueued({ [key]: value })
      .then(() => {
        if (mine !== seq.current[key])       // a newer choice landed after
          patchQuery<SettingsData>(qc, ["settings"],
                                   { [key]: latest.current[key] });
      })
      .catch((e) => { if (mine !== seq.current[key]) return;
                      setErr(errText(e));
                      patchQuery<SettingsData>(qc, ["settings"],
                                               { [key]: prev }); });
  };
  // a page the household cannot reach is not a home: no entity, no
  // Business
  const webHomes = WEB_HOMES.filter(([r]) =>
    r !== "/business" || meQ.data?.has_business);
  return (
    <div className="card">
      <h2>Opens on</h2>
      <p className="mut">Where each app opens. Applied once per launch —
        the logo still goes to Today.</p>
      {err && <Note tone="bad" onDismiss={() => setErr(null)}>{err}</Note>}
      <div className="field-grid">
        <label>Web app opens on
          <select value={webHomes.some(([r]) => r === q.data?.home_web)
                           ? q.data.home_web! : "/"}
                  onChange={(e) => set("home_web", e.target.value)}>
            {webHomes.map(([r, l]) => <option key={r} value={r}>{l}</option>)}
          </select></label>
        <label>Mobile app opens on
          <select value={q.data.home_mobile || "index"}
                  onChange={(e) => set("home_mobile", e.target.value)}>
            {MOBILE_HOMES.map(([r, l]) =>
              <option key={r} value={r}>{l}</option>)}
          </select></label>
      </div>
    </div>
  );
}
