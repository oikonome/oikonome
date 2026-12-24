import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RESTART_EXPECTED_S, RESTART_TEASER, RESTART_WARN_S, backInLabel, mePollMs, restartFailing, restartPhase, splitBroadcast,
         warnPopupText, warnProgress } from "./restartPage";
import type { RestartFact } from "./restartFacts";
import { reloadHeld } from "./reloadHold";
import { useReloadHeld } from "./useReloadHold";
import { helpHref } from "./helptopic";
import { lazy, memo, Suspense, useCallback, useEffect, useMemo, useRef,
  useState, type ReactElement } from "react";
import { Link, Navigate, NavLink, Route, Routes, useLocation,
  useNavigate, useNavigationType } from "react-router";
import { askerOf, forgetAsks, keepAsksOf } from "./assistantask";
import { WEB_HOMES, abortRequestEpoch, api, assistant as assistantApi, AuthError, errText, mmdd, type Me } from "./api/client";
import { useQueuedSettingsSave } from "./api/cache";
import { rebindBrowserPush, signOut } from "./push";
import { HOME_KEY, forgetLaunchHome } from "./launchhome";
import { forgetThemeChoice, THEME_APPLIED, THEME_EVENT, THEME_FOLLOW,
         THEME_OWN_KEY, type Theme }
  from "./components/themeChoice";
import { themeRule } from "./settingsIndex";

// "auto" follows the OS (no data-theme attribute); light/dark pin
function applyTheme(t: Theme) {
  if (t === "light" || t === "dark")
    document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
  writeStore("local", "oiko-theme", t);
  // a page showing the choice (Settings → App & display) follows the nav's
  window.dispatchEvent(new CustomEvent<Theme>(THEME_APPLIED, { detail: t }));
  // browser chrome color follows the effective theme
  const light = t === "light" || (t === "auto" &&
    matchMedia("(prefers-color-scheme: light)").matches);
  document.querySelector('meta[name="theme-color"]')
    ?.setAttribute("content", light ? "#f2f5f7" : "#0f141a");
}
import { SupportAccessExit } from "./components/AccountExits";
import ErrorBoundary from "./components/ErrorBoundary";
import { useDialog } from "./components/useDialog";
import TwoFactorGate from "./components/TwoFactorGate";
import { verifyNagDue } from "./components/VerifyEmailCard";
import { LogosProvider } from "./components/MerchantAvatar";
import { ext } from "./ext";
import Home from "./pages/Home";
import InviteClaim from "./pages/InviteClaim";
import { readStore, writeStore } from "./safestorage";
import { deviceZone } from "./devicezone";
import { adoptsDeviceZone } from "./moneymath";
import { hasLeftWizard } from "./wizardexit";
import { checklistOpen } from "./checklist";
import { isOwner, isViewer } from "./role";
import { PAGE, warmEveryRoute } from "./pageChunks";

// Logged-out users are redirected to the server-rendered /login; there is
// no second in-SPA login screen.

// Every page except Home is a chunk of its own — the map and the warmers
// live in pageChunks.ts so main.tsx can reach them before this module.
const Welcome = lazy(PAGE["/welcome"]);
const PlaidDone = lazy(() => import("./pages/PlaidDone"));
const BusinessSetup = lazy(PAGE["/business/setup"]);
const RetirementSetup = lazy(PAGE["/retirement/setup"]);
const Transactions = lazy(PAGE["/transactions"]);
const Items = lazy(PAGE["/items"]);
const Budget = lazy(PAGE["/budget"]);
const Rules = lazy(PAGE["/rules"]);
const Merchants = lazy(PAGE["/merchants"]);
const Assistant = lazy(PAGE["/assistant"]);
const CashFlow = lazy(PAGE["/cashflow"]);
const Retirement = lazy(PAGE["/retirement"]);
const NetWorth = lazy(PAGE["/networth"]);
const Alerts = lazy(PAGE["/alerts"]);
const NeedsYou = lazy(PAGE["/needs-you"]);
const GoalsProgress = lazy(PAGE["/goals-progress"]);
const MonthBudget = lazy(PAGE["/month-budget"]);
const CashTimeline = lazy(PAGE["/cash-timeline"]);
const Debt = lazy(PAGE["/debt"]);
const Bills = lazy(PAGE["/bills"]);
const BillsHistory = lazy(PAGE["/bills/history"]);
const Accounts = lazy(PAGE["/accounts"]);
const Reimburse = lazy(PAGE["/reimburse"]);
const Business = lazy(PAGE["/business"]);
const Import = lazy(PAGE["/import"]);
const Settings = lazy(PAGE["/settings"]);
const Doctor = lazy(PAGE["/doctor"]);
const Help = lazy(PAGE["/help"]);
const Feedback = lazy(PAGE["/feedback"]);

// The chunk for the page a cold load is opening starts downloading at
// module evaluation, alongside /api/me, instead of after the auth gate has
// resolved — otherwise its round-trip is simply added to the API's. Longest
// prefix wins, so /bills/history warms the history page and /settings/email
// warms Settings. A miss (Home, an unknown path) warms nothing.
const LOADING = (
  <div className="centered"><span className="mut">loading…</span></div>);
// One Suspense per route element: a chunk still arriving shows the same
// "loading…" the auth gate shows, inside the shell, with the nav usable.
const lazyRoute = (el: ReactElement) =>
  <Suspense fallback={LOADING}>{el}</Suspense>;

const tab = ({ isActive }: { isActive: boolean }) => (isActive ? "on" : "");

// Every route names its tab, so a
// bookmark says which page it is. "/" (Home) titles itself by lens/date
// and Login owns the signed-out title; every other route resolves here.
// A demo instance says so in the brand — its bookmarks shouldn't
// masquerade as someone's real books.
const PAGE_TITLES: Record<string, string> = {
  "/welcome": "Welcome", "/transactions": "Transactions",
  "/items": "Receipts", "/budget": "Budget",
  "/rules": "Rules", "/merchants": "Merchants", "/assistant": "Assistant", "/cashflow": "Cash Flow",
  "/retirement": "Retirement", "/networth": "Net Worth", "/debt": "Debt",
  "/alerts": "Alerts", "/bills": "Bills & Income",
  // the pages Today opens, named as the phone's screens are
  "/needs-you": "What needs you", "/goals-progress": "Savings goals",
  "/month-budget": "Monthly budget", "/cash-timeline": "Cash timeline",
  "/bills/history": "Bill history", "/accounts": "Accounts",
  "/reimburse": "Reimbursements", "/business": "Business",
  "/import": "Import", "/settings": "Settings",
  "/doctor": "System health",
  "/help": "Help", "/testing": "Feedback & bug reports",
  "/feedback": "Feedback & bug reports",
  // The two /setup routes carry titles of their own: a half-finished wizard
  // is the kind of page most likely to be left open in a tab, and the bare
  // wordmark would leave its bookmark saying nothing.
  "/business/setup": "Set up a business",
  "/retirement/setup": "Set up retirement",
};

// A route change in an SPA is not a document load, so nothing resets the
// scroll — the new page simply inherits wherever the last one was left.
// Scroll a long Transactions list down, click the logo, and Today opens
// hundreds of pixels in with its verdict off-screen.
// The document is what scrolls here: main is not a scroll container
// (overflow:visible, scrollHeight == clientHeight), so window is the
// element to reset, not any wrapper.
//
// PUSH and REPLACE only. Back and forward arrive as POP, and the browser's
// own scroll restoration is most of what makes them feel like going BACK
// rather than re-opening a page from scratch — forcing those to the top
// would be the same bug wearing the opposite mask. A hash is left alone for
// the same reason: it is an explicit request for a position on the page.
function ScrollToTop() {
  const { pathname, hash } = useLocation();
  const navType = useNavigationType();
  // Only a change of PATH is a new page. A search-param change (the
  // Bills page opens a row's editor as ?edit=payee, replacing the URL) is
  // movement within one, and must not scroll the whole page to the top the
  // moment the ✎ is clicked — which re-running on a navigation-type flip
  // from POP to REPLACE would do. Remember the last path and act only when
  // it actually differs.
  const lastPath = useRef(pathname);
  useEffect(() => {
    const changed = lastPath.current !== pathname;
    lastPath.current = pathname;
    if (navType === "POP" || hash) return;
    if (!changed) return;
    // instant, never smooth: this is a new page arriving, not movement
    // within one. Animating it drags the OLD page's content up the screen
    // on every single click, which reads as the app lurching.
    window.scrollTo({ top: 0, left: 0, behavior: "instant" });
  }, [pathname, hash, navType]);
  return null;
}

function RouteTitle({ demo }: { demo: boolean }) {
  const { pathname } = useLocation();
  useEffect(() => {
    const brand = demo ? "Oikonome Demo" : "Oikonome";
    // /settings/<section> is still the Settings page — without this
    // every section route fell through to the bare brand, so a bookmarked
    // section said nothing about what it was
    const t = PAGE_TITLES[pathname]
      ?? (pathname.startsWith("/settings/") ? "Settings" : undefined);
    if (t) document.title = `${brand} — ${t}`;
    else if (pathname !== "/") document.title = brand;
  }, [pathname, demo]);
  return null;
}

// a minimal global toast. Listens for the "oiko-toast" event
// (fired by the QueryClient's 402/403 handlers in main.tsx) and shows a
// dismissable banner — so viewers get a reason when a write is blocked.
// The detail is a plain string, or { text, to } when the banner should
// also be a door: an add-on's read-only (402) toast points at its own
// Settings section, and clicking it goes there instead of merely dismissing.
type ToastMsg = { text: string; to?: string };
function Toaster() {
  const [msg, setMsg] = useState<ToastMsg | null>(null);
  const nav = useNavigate();
  useEffect(() => {
    const on = (e: Event) => {
      const d = (e as CustomEvent<string | ToastMsg>).detail;
      setMsg(typeof d === "string" ? { text: d } : d);
      window.clearTimeout((on as unknown as { t?: number }).t);
      // a long message (a scan summary, a partial-failure list) needs
      // longer than a four-word confirmation — roughly reading speed,
      // never under six seconds
      const text = typeof d === "string" ? d : d.text;
      (on as unknown as { t?: number }).t = window.setTimeout(
        () => setMsg(null), Math.max(6000, text.length * 50));
    };
    window.addEventListener("oiko-toast", on);
    return () => window.removeEventListener("oiko-toast", on);
  }, []);
  if (!msg) return null;
  return (
    <div role="status"
      onClick={() => { if (msg.to) nav(msg.to); setMsg(null); }}
      style={{ position: "fixed", top: 12, left: "50%",
               transform: "translateX(-50%)", zIndex: 1000,
               background: "var(--card)", color: "var(--ink)",
               border: "1px solid var(--line)", borderRadius: "var(--rs)",
               padding: ".6rem 1rem", boxShadow: "0 4px 16px rgba(0,0,0,.3)",
               cursor: "pointer", maxWidth: "90vw" }}>
      {msg.text}
      {/* the keyboard's way to the click above: out of sight until focused */}
      <button type="button" className="note-x"
              aria-label={msg.to ? "Open" : "Dismiss"}
              onClick={(e) => { e.stopPropagation();
                                if (msg.to) nav(msg.to); setMsg(null); }}>
        {msg.to ? "›" : "✕"}</button>
    </div>
  );
}

// ---- rail icons -------------------------------------------------
// Inline SVG on currentColor, never an icon font or CDN: the CSP blocks
// external origins outright, and currentColor is what lets one glyph serve idle, hover and active
// states without a second asset. 24px viewBox, 1.75 stroke, round caps —
// matched to the header bell so the two never read as different families.
const I = (d: React.ReactNode) => (
  <svg viewBox="0 0 24 24" width="20" height="20" fill="none"
       stroke="currentColor" strokeWidth="1.75" strokeLinecap="round"
       strokeLinejoin="round" aria-hidden="true" focusable="false">{d}</svg>
);

const ICON: Record<string, React.ReactNode> = {
  // a price tag: the merchants you pay, as things with names and logos
  "/merchants": I(<><path d="M20.6 13.4L11 3.8H4v7l9.6 9.6a1.5 1.5 0 0 0 2.1 0l4.9-4.9a1.5 1.5 0 0 0 0-2.1z" />
                    <circle cx="7.5" cy="7.5" r="1.3" /></>),
  // a receipt, not a generic list: this is the money ledger
  "/transactions": I(<><path d="M6 3h12v18l-3-2-3 2-3-2-3 2V3z" />
                      <path d="M9 8h6M9 12h6" /></>),
  // calendar with a due mark — bills are dated obligations
  "/bills": I(<><rect x="3" y="5" width="18" height="16" rx="2" />
                <path d="M3 10h18M8 3v4M16 3v4" /><circle cx="12" cy="15" r="1.6" /></>),
  // a filling gauge: a budget is a bounded amount you are spending into
  "/budget": I(<><path d="M4 17a8 8 0 0 1 16 0" />
                 <path d="M12 17l4.5-4.5" /><circle cx="12" cy="17" r="1.4" /></>),
  // spark: the assistant is generative, not a chat log
  "/assistant": I(<><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z" />
                    <path d="M18.5 16.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z" /></>),
  // a line that goes up AND down — forecast, not growth marketing
  "/cashflow": I(<><path d="M3 17l4.5-5 3.5 3.2L15 9l6-4.5" />
                   <path d="M21 9V4.5h-4.5" /></>),
  // briefcase: the business lane is separate money
  "/business": I(<><rect x="2.5" y="7" width="19" height="13" rx="2" />
                   <path d="M9 7V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2M2.5 12h19" /></>),
  // hourglass: retirement is the time axis, not a piggy bank
  "/retirement": I(<><path d="M7 3h10M7 21h10" />
                     <path d="M8 3v3.5c0 2 4 3.8 4 5.5s-4 3.5-4 5.5V21" />
                     <path d="M16 3v3.5c0 2-4 3.8-4 5.5s4 3.5 4 5.5V21" /></>),
  // a stair descending to the baseline: balances stepping down to zero
  "/debt": I(<><path d="M3 5h5v5h5v5h5v4H3z" />
               <path d="M3 19h18" /></>),
  // stacked bars climbing: net worth over time
  "/networth": I(<><path d="M4 20V13M10 20V8M16 20v-9M22 20V4" />
                   <path d="M2 20h20" /></>),
  // institution columns — connected banks, not "my account"
  "/accounts": I(<><path d="M3 9.5L12 4l9 5.5" /><path d="M5 10v8M9.5 10v8M14.5 10v8M19 10v8" />
                   <path d="M3 21h18" /></>),
};

export default function App() {
  const qc = useQueryClient();
  // two theme picks a moment apart commit in the order they were made
  const saveQueued = useQueuedSettingsSave(qc);
  const loc = useLocation();
  const nav = useNavigate();
  // asked on a timer while the tab is visible (mePollMs): a restart notice
  // is set 30 seconds before the server goes down, and a tab left open
  // would otherwise see it only on its next navigation or focus; while
  // one stands, often, to see the server return. Not while a second factor
  // is being enrolled: the answer changes the moment the factor is saved,
  // and the gate still has recovery codes to show then
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, retry: false,
                        refetchInterval: (q) => q.state.data?.needs_2fa ? false
                          : mePollMs(q.state.data?.broadcast?.deadline) });
  // the enrolment gate holds itself open over anything shown only once
  const [gateHeld, setGateHeld] = useState(false);
  // The restart is over when /me answers again after failing past the
  // deadline, or answers without the notice while the page was up: reload
  // into the restarted server (a new release brings a new bundle). Which
  // restart this tab is back from outlives the reload, because the notice
  // can stand for minutes after the server's return. A reader the page no
  // longer covers is never reloaded under their typing.
  const [backFrom] = useState(() => readStore("session", "oiko-restart-back"));
  const [outage, setOutage] = useState<string | null>(null);
  const covered = useRef(false);
  const bcDeadline = me.data?.broadcast?.deadline ?? null;
  const restartSeen = !bcDeadline ? null : outage === bcDeadline ? "out"
    : backFrom === bcDeadline ? "back" : null;
  // failed asks in a row: the errors counted since /me last answered
  const [errsAtAnswer, setErrsAtAnswer] = useState(0);
  useEffect(() => { setErrsAtAnswer(me.errorUpdateCount); },
            // eslint-disable-next-line react-hooks/exhaustive-deps
            [me.dataUpdatedAt]);
  const meFailing = restartFailing(
    Math.max(me.failureCount, me.isError ? 1 : 0,
             me.isError ? me.errorUpdateCount - errsAtAnswer : 0), restartSeen);
  // a secret shown only once is on screen somewhere (recovery codes, a new
  // token); the effect asks reloadHeld itself, and this runs it again when
  // the panel is gone
  const secretShown = useReloadHeld();
  useEffect(() => {
    if (bcDeadline) {
      const page = restartPhase(bcDeadline, Date.now(), meFailing, restartSeen) === "page";
      if (page && meFailing) setOutage(bcDeadline);
      covered.current = page;
      if (meFailing || restartSeen !== "out") return;
    } else if (!(covered.current || outage) || meFailing) return;
    // a reload would take the recovery codes with it: it waits for them
    if (gateHeld || reloadHeld()) return;
    if (bcDeadline) writeStore("session", "oiko-restart-back", bcDeadline);
    setOutage(null); covered.current = false;
    window.location.reload();
  }, [gateHeld, secretShown, bcDeadline, restartSeen, outage, meFailing, me.dataUpdatedAt, me.errorUpdatedAt]);
  // A household with no zone of its own keeps its hours on the instance's
  // clock — fine for a self-hosted box, 2am mail for a hosted household
  // west of the operator. So the first time a hosted OWNER's browser loads
  // with the household still on the instance default and the browser
  // somewhere else, that zone is adopted, once; Settings → Household
  // names it and can change it. adoptsDeviceZone holds the rest of the
  // rule (self-hosted instances keep following their configured zone),
  // including waiting out the second-factor enrolment: a brand-new hosted
  // owner lands here before enrolling, when every settings write is
  // refused, and the enrolment gate refreshes /api/me without reloading.
  // The flag guards only the request in flight — a failed save leaves the
  // next /api/me answer free to try again, a few times per page load.
  const zoneOffered = useRef(false);
  const zoneTries = useRef(0);
  useEffect(() => {
    const m = me.data;
    if (zoneOffered.current || zoneTries.current >= 3) return;
    const device = deviceZone();
    if (!adoptsDeviceZone(m, device)) return;
    zoneOffered.current = true;
    zoneTries.current += 1;
    api.settingsSave({ timezone: device, timezone_adopted: true })
      .then(() => { qc.invalidateQueries({ queryKey: ["me"] });
                    qc.invalidateQueries({ queryKey: ["settings"] }); })
      .catch(() => { zoneOffered.current = false; });
  }, [me.data, qc]);
  // A browser's push subscription ends with the session that registered
  // it, so once signed in the browser's own subscription is re-sent to ride
  // this session. Quiet when it works; when the old one has already lapsed
  // the user is told once, with a way to turn it back on.
  // Not while a second factor is still to be enrolled: the server refuses
  // the rebind then, and the gate clears without a reload, so waiting for
  // the /api/me that follows enrolment is what makes the rebind happen.
  const pushRebound = useRef(false);
  useEffect(() => {
    if (!me.data || me.data.demo || me.data.needs_2fa
        || pushRebound.current) return;
    pushRebound.current = true;
    rebindBrowserPush().then((r) => {
      if (r === "ok") qc.invalidateQueries({ queryKey: ["notify"] });
      if (r !== "lapsed" || readStore("session", "oiko-push-lapsed") === "1")
        return;
      writeStore("session", "oiko-push-lapsed", "1");
      window.dispatchEvent(new CustomEvent("oiko-toast", { detail: {
        text: "Push to this browser has stopped. Tap to turn it back on.",
        to: "/settings/email" } }));
    }).catch(() => {});
  }, [me.data, qc]);
  // the rail is icon-only until you hover it; PINNED keeps it open
  // and lets it take layout width instead of overlaying. Persisted because
  // it is a workspace preference, not a per-visit one — someone still
  // learning nine glyphs should not have to re-pin every session.
  const [railPinned, setRailPinned] = useState(
    // open (labels showing) unless this browser closed it: an icon-only
    // rail asks a newcomer to guess what each mark means
    () => readStore("local", "oiko-rail") !== "closed");
  useEffect(() => {
    writeStore("local", "oiko-rail", railPinned ? "open" : "closed");
  }, [railPinned]);
  // On a phone, hover is the rail's entire reveal mechanism and a touch
  // screen has no hover, so below the breakpoint the SAME <nav> becomes a
  // drawer that slides in from the left behind a ☰ — the rail's open state,
  // permanently expanded, since there is nothing left to gain from hiding
  // labels once the panel is on screen. Same DOM either way, so a
  // destination still cannot exist in one shape and not the other.
  //
  // This one IS React state, unlike the rail's collapse: it renders a scrim
  // and swaps the button's glyph, it fires on a deliberate tap rather than
  // on every navigation, and there is no width transition racing the
  // route's render for the main thread.
  const [drawerOpen, setDrawerOpen] = useState(false);
  const burgerRef = useRef<HTMLButtonElement | null>(null);
  const closeRef = useRef<HTMLButtonElement | null>(null);
  // Navigating closes it. The nav's own click handler closes it too, because
  // choosing the route you are already on does not change loc.pathname and
  // would otherwise leave the drawer sitting open over the answer.
  useEffect(() => { setDrawerOpen(false); }, [loc.pathname]);
  // The drawer only exists at phone width. A window that grows past it
  // (a tablet turned to landscape) shows the ordinary rail, so an open
  // drawer would leave the page inert and scroll-locked behind nothing
  // anyone can see to close: closing it when the width passes is the fix.
  useEffect(() => {
    if (!drawerOpen || typeof window.matchMedia !== "function") return;
    const phone = window.matchMedia("(max-width:760px)");
    if (!phone.matches) { setDrawerOpen(false); return; }
    const onChange = (e: MediaQueryListEvent) => {
      if (!e.matches) setDrawerOpen(false);
    };
    phone.addEventListener("change", onChange);
    return () => phone.removeEventListener("change", onChange);
  }, [drawerOpen]);
  // Open, the drawer is a modal dialog: focus moves to its close control,
  // Tab stays inside, the page behind is inert, Escape closes it, and
  // focus goes back to the ☰.
  const navRef = useRef<HTMLElement | null>(null);
  useDialog(navRef, { open: drawerOpen, modal: true, initialFocus: closeRef,
                      returnFocus: burgerRef,
                      onClose: () => setDrawerOpen(false) });
  useEffect(() => {
    if (!drawerOpen) return;
    // Without the lock the page behind scrolls under the finger, and on iOS
    // that also drags the drawer itself: position:fixed is relative to the
    // visual viewport, which moves during an overscroll bounce.
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = prev; };
  }, [drawerOpen]);
  // Clicking a destination should hand the rail back to the page, but the
  // pointer is still sitting on the link that was just clicked, so :hover
  // holds the panel open over the content the click asked for. CSS cannot
  // undo its own :hover, so the suppression is a class.
  //
  // It is applied by touching the DOM directly, NOT through React state.
  // State here re-renders the whole app — the route's own tree included —
  // and this fires on every navigation, when that tree is already the most
  // expensive thing on the frame. Re-rendering it stalls the main thread on
  // every click, during which the width transition freezes half-collapsed
  // and the rail reads as broken. The rail's open
  // state is not React's business; nothing renders from it.
  const headerRef = useRef<HTMLElement | null>(null);
  const railHold = useRef<{ open: number; move: ((e: MouseEvent) => void) | null }>(
    { open: 0, move: null });
  const releaseRail = useCallback(() => {
    const st = railHold.current;
    if (st.move) {
      document.removeEventListener("mousemove", st.move);
      st.move = null;
    }
    headerRef.current?.classList.remove("rail-hold");
  }, []);
  // Release by POINTER POSITION, not by the header's mouseleave: the collapse
  // pulls the panel out from under the pointer and so fires that very
  // mouseleave, which would reopen the rail; and once collapsed the pointer is
  // already outside the header, so no later mouseleave ever arrives either.
  // Hold across the whole footprint the open panel occupied — going left of
  // the icons is NOT fresh intent, it is where the pointer already sits after
  // clicking an icon rather than a label, which is most clicks.
  const holdRail = useCallback(() => {
    const el = headerRef.current;
    const shell = el?.closest(".shell");
    if (!el || !shell || shell.classList.contains("rail-pinned")) return;
    // read the width ONCE per hold; reading it inside the move handler forces
    // a style recalculation on every pointer event for the whole document
    const open = parseFloat(
      getComputedStyle(shell).getPropertyValue("--rail-open"));
    if (!open) return;                    // phone layout — there is no rail
    releaseRail();
    const move = (e: MouseEvent) => {
      if (e.clientX > railHold.current.open) releaseRail();
    };
    railHold.current = { open, move };
    el.classList.add("rail-hold");
    document.addEventListener("mousemove", move, { passive: true });
  }, [releaseRail]);
  useEffect(() => releaseRail, [releaseRail]);
  // The open rail is as wide as its longest label, not a guessed constant —
  // a guessed fixed width leaves ~85px dead to the right of every item.
  // Measure each item's natural width — set width:max-content,
  // read, restore — and hand the result to the CSS var everything else
  // (main's margin, the clip-path) already derives from.
  // Re-runs when the pin label swaps (Keep open ↔ Unpin) and when `me`
  // resolves, which is when conditional items like Finish setup appear.
  const meData = me.data;
  useEffect(() => {
    const el = headerRef.current;
    const shell = el?.closest<HTMLElement>(".shell");
    if (!el || !shell) return;
    let need = 0;
    el.querySelectorAll<HTMLElement>("nav a, .rail-pin").forEach((a) => {
      const prev = a.style.width;
      a.style.width = "max-content";
      need = Math.max(need, a.offsetWidth);
      a.style.width = prev;
    });
    if (!need) return;
    // + the .bar's horizontal padding and the rail's right border
    const bar = el.querySelector(".bar");
    const pad = bar ? parseFloat(getComputedStyle(bar).paddingLeft) * 2 : 20;
    shell.style.setProperty("--rail-open", `${Math.ceil(need + pad + 1)}px`);
  }, [railPinned, meData]);
  // when any action hits a 401 (session expired/absent), reset `me` so the
  // app drops to the Login screen instead of leaving stale data on screen
  // while every request silently fails (main.tsx fires this).
  useEffect(() => {
    // clear EVERYTHING, not just `me`: the session is gone, and cached
    // financial data must not sit in memory behind the login screen
    // (nor replay if a different account signs in without a full reload)
    // the launch home goes too: it is this household's setting, and the
    // next person to sign in on this browser must not open on it. So does
    // a theme picked for this browser: it was that person's, and whoever
    // signs in next follows their household until they pick (the phone
    // drops both the same way when its sign-in is lost)
    const onLost = () => { abortRequestEpoch(); qc.clear(); forgetLaunchHome();
                           forgetThemeChoice(); forgetAsks(); };
    window.addEventListener("oiko-auth-lost", onLost);
    return () => window.removeEventListener("oiko-auth-lost", onLost);
  }, [qc]);
  // someone else of this household signs in from a second tab: the
  // questions the last person left out go (the Assistant shows each only to who asked it)
  const who = askerOf(me.data);
  useEffect(() => { keepAsksOf(who); }, [who]);
  // A sign-in as another household in a second tab never reaches this tab
  // as a 401: the cookie is valid, just someone else's. So pin the
  // household this tab's cache was filled for, and when /api/me answers
  // for a different one — on a refetch here, or the moment another tab
  // records its own — drop everything and reload, so one household's
  // cached rows are never shown as, or saved into, another's.
  const tenantNow = me.data?.tenant_id;
  const pinnedTenant = useRef<string | null>(null);
  useEffect(() => {
    const reset = () => {
      abortRequestEpoch(); qc.clear(); forgetLaunchHome();
      forgetThemeChoice();
      window.location.replace("/app/");
    };
    if (tenantNow) {
      if (pinnedTenant.current === null) pinnedTenant.current = tenantNow;
      else if (pinnedTenant.current !== tenantNow) { reset(); return; }
      writeStore("local", IDENTITY_KEY, tenantNow);
    }
    const onStorage = (e: StorageEvent) => {
      if (e.key === IDENTITY_KEY && e.newValue && pinnedTenant.current
          && e.newValue !== pinnedTenant.current) reset();
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [qc, tenantNow]);
  // Keep the active destination visible when the drawer opens: ten items
  // plus the separators overflow a short phone in landscape, and opening a
  // nav scrolled to the top hides exactly the item that tells you where you
  // are. block:"nearest" so the page behind never jumps.
  //
  // It runs when the drawer opens, not on navigation: the drawer does not
  // scroll sideways and is closed on every navigation, so running it there
  // would only scroll an off-screen panel.
  useEffect(() => {
    if (!drawerOpen) return;
    document.querySelector(".navscroll a.on")
      ?.scrollIntoView({ block: "nearest" });
  }, [drawerOpen]);
  // theme: localStorage wins instantly (index.html pre-paint script);
  // the server-stored preference reconciles across devices once loaded.
  // The household's theme is the OWNER's to set (settingsIndex themeRule):
  // their pick is stored, and every device and the emails follow it. A
  // member or a view-only person picks for this browser only — nothing is
  // written, and from then on this browser keeps its own choice instead of
  // following the household's. The demonstration login writes nothing and
  // follows nothing: its settings writes are refused wholesale, so a stored
  // pick would be swallowed and then quietly undone by the reconcile below.
  const ownChoice = () => readStore("local", THEME_OWN_KEY) === "1";
  // default AUTO — a household that never chose follows the OS; only an
  // explicit light/dark pins
  const [theme, setTheme] = useState<Theme>(
    (readStore("local", "oiko-theme") as Theme) || "auto");
  const settingsQ = useQuery({ queryKey: ["settings"], queryFn: api.settings,
                               retry: false, staleTime: 300_000,
                               // header chrome: it waits for /api/me
                               // rather than competing with it
                               enabled: !!me.data });
  // the household's chosen home, remembered per browser so the next
  // launch can warm that page's chunk and skip the Today payload it
  // would not show (main.tsx reads it before anything renders)
  // The copy tracks the server exactly: Today is stored server-side as
  // an absent key (null here), so null must CLEAR it, or a browser keeps
  // opening a page the household has since moved off. Only a successful
  // read counts — a failed one says nothing about where home is.
  useEffect(() => {
    if (!settingsQ.isSuccess) return;
    const home = settingsQ.data?.home_web;
    if (typeof home === "string" && home && home !== "/") {
      writeStore("local", HOME_KEY, home);
    } else {
      forgetLaunchHome();
    }
  }, [settingsQ.isSuccess, settingsQ.data?.home_web]);
  useEffect(() => (me.data ? warmEveryRoute() : undefined), [me.data]);
  // The pre-paint script pins dark when this browser has stored no
  // choice, so "nothing stored" has to be applied here even when the value
  // matches state — otherwise an auto household stays dark on a new device
  // until someone touches the toggle.
  useEffect(() => {
    if (!me.data) return;
    const stored = readStore("local", "oiko-theme");
    if (!themeRule(me.data, ownChoice()).followsHousehold) {
      if (stored === null) applyTheme(theme);  // this browser's choice stands
      return;
    }
    // no server-pinned theme → follow the OS
    const server: Theme = settingsQ.data?.theme ?? "auto";
    if (settingsQ.data && (server !== theme || stored !== server)) {
      setTheme(server); applyTheme(server);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsQ.data?.theme, me.data]);
  const pickTheme = (next: Theme) => {
    setTheme(next);
    applyTheme(next);
    if (!themeRule(me.data, true).writesHousehold) {
      // this browser's own choice: localStorage is the persistence
      if (me.data && !me.data.demo) writeStore("local", THEME_OWN_KEY, "1");
      return;
    }
    // the save returns the full settings view — seed it, instead of
    // refetching to learn the value just written
    saveQueued({ theme: next }).catch(() => {});
  };
  const cycleTheme = () => pickTheme(theme === "auto" ? "light"
    : theme === "light" ? "dark" : "auto");
  // a page's own theme picker (the setup wizard) goes through the same
  // door, so the per-device rule and the nav control stay in one place
  useEffect(() => {
    const on = (e: Event) => {
      const t = (e as CustomEvent<Theme>).detail;
      if (t === "auto" || t === "light" || t === "dark") pickTheme(t);
    };
    // "Follow the household": this browser's own choice is dropped and
    // the household's theme applied, now and on every later visit
    const follow = () => {
      forgetThemeChoice();
      const server: Theme = settingsQ.data?.theme ?? "auto";
      setTheme(server); applyTheme(server);
    };
    window.addEventListener(THEME_EVENT, on);
    window.addEventListener(THEME_FOLLOW, follow);
    return () => { window.removeEventListener(THEME_EVENT, on);
                   window.removeEventListener(THEME_FOLLOW, follow); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [me.data?.role, me.data?.demo, settingsQ.data?.theme]);

  if (me.isPending)
    return <div className="centered"><span className="mut">loading…</span></div>;
  if (me.isError) {
    if (me.error instanceof AuthError) {
      // family invite links land pre-auth
      if (location.pathname.endsWith("/invite"))
        // a claim starts a new session, so the whole cache is stale —
        // reset (not invalidate) so /me goes back to pending and the app
        // shows "loading…", instead of this page re-peeking the consumed
        // invite into "not valid" while /me is still in its error state.
        // Leave /invite first: signed in, that route is the "you're signed
        // in as someone else" page, which would greet the new member as
        // a stranger to their own account.
        return <InviteClaim onDone={() => {
          nav("/", { replace: true }); qc.resetQueries(); }} />;
      // post-erasure landing (the delete cleared the session, so this
      // renders pre-auth) — a clear confirmation, not a bare login form
      if (location.pathname.endsWith("/account-deleted"))
        return <AccountDeletedPage />;
      // single unified login: send logged-out users to the server /login
      // page (passkey + password + forgot all live there now) rather than a
      // second in-SPA login screen.
      window.location.replace("/login");
      return <div className="centered"><span className="mut">redirecting…</span></div>;
    }
    // operator suspension is TOTAL (every API call 403s) — say so
    // plainly instead of the generic can't-reach card
    if (String(me.error).includes("suspended"))
      return <SuspendedPage />;
    // an installed add-on's own frozen states (the server's lockout table
    // carries them too) — each brings the screen that is its way out
    for (const l of ext.lockouts)
      if (l.matches(String(me.error)))
        return <l.Page />;
    // A tenant inside its delete grace window is frozen the same way, and
    // the server says so plainly. Without this branch the one lockout state
    // that is RECOVERABLE would read as "can't reach the server", i.e. as an
    // app bug rather than a countdown the person can still stop.
    if (String(me.error).includes("scheduled for deletion"))
      return <PendingDeletePage />;
    // a signup nobody ever confirmed, frozen by the nightly sweep: the
    // way out is the emailed link, so this screen can ask for it again
    if (String(me.error).includes("never confirmed"))
      return <UnconfirmedPage />;
    // A TRANSIENT failure must not blank a working app. On mobile, leaving
    // the browser and coming back fires a focus-refetch while the radio is
    // still asleep; that one failed request must not replace the whole UI
    // with this card, which only a manual reload would bring back. Auth,
    // suspension and the add-on's lockouts are handled above and still hard-stop
    // regardless — those are real states, not connectivity. Here, if we
    // already have data, keep rendering it and let the query retry.
    if (!me.data)
      return (
        <div className="centered">
          <div className="card">Can't reach the server — is it running?</div>
        </div>
      );
  }

  // hosted accounts must enroll a second factor before the app is
  // usable — the gate renders instead of the routes until it's satisfied
  // (server also exposes the same needs_2fa; this is the client enforcement)
  if (me.data.needs_2fa || gateHeld)
    return <TwoFactorGate onHold={() => setGateHeld(true)}
                          onDone={() => { setGateHeld(false);
                                          qc.invalidateQueries({ queryKey: ["me"] }); }} />;

  const viewer = isViewer(me);
  // demo: feedback is off and cannot be switched on — the
  // server reports feedback_enabled false for demos regardless of stored
  // config and denies the submit door, so this is belt-and-braces.
  const feedbackOn = settingsQ.data?.feedback_enabled !== false
    && !me.data.demo;
  const owner = isOwner(me);

  return (
    <LogosProvider>
      <Toaster />
      {/* Above the shell, so it covers every route the authed layout can
          reach rather than any one page having to remember to do it. */}
      <ScrollToTop />
      <div className={"shell" + (railPinned ? " rail-pinned" : "")
                      + (drawerOpen ? " drawer-open" : "")}>
      {/* the first Tab stop: past the header and the nav to the page
          (moves focus without touching the URL, whose hash some pages read) */}
      <a href="#main" className="skip-link"
         onClick={(e) => { e.preventDefault();
                           document.getElementById("main")?.focus(); }}>
        Skip to content</a>
      <header className="top" ref={headerRef}><div className="bar"
        onClick={(e) => {
          // On the BAR, not on <nav>. The brand is the Home link and it sits
          // in .topline, OUTSIDE nav, so a handler down there never sees it
          // and clicking the logo would leave the panel stuck open. Anything that navigates from the rail belongs here.
          //
          // A destination, then. Not the pin (a button), not the dead space
          // nav fills to the bottom of the rail, and not the top bar, whose
          // links are painted outside the rail and must not suppress a later
          // hover over the rail itself.
          const link = (e.target as HTMLElement).closest("a[href]");
          if (e.detail > 0 && link && !link.closest(".rt")) {
            // Drop focus, or the rail opens itself later. A click leaves
            // focus on the link it activated, :focus-within stays true
            // indefinitely, and .rail-hold only masks it while the pointer
            // is still over the rail — so the panel sprang open the moment
            // the hold released, with the mouse already on its way somewhere
            // else. Mouse only: a keyboard activation (detail 0) must keep
            // its focus, both to reveal the labels and because moving focus
            // out from under a keyboard user loses their place entirely.
            (link as HTMLElement).blur();
            holdRail();
          }
          // …and on a phone the drawer closes on the same condition,
          // including for a link to the route already showing, which never
          // reaches the pathname effect
          if ((e.target as HTMLElement).closest("a[href]"))
            setDrawerOpen(false);
          // Same blind spot, same fix: choosing the page you are ALREADY on
          // does not change pathname, so ScrollToTop never fires — and the
          // logo while already on Today is exactly the click someone makes
          // to get back to the top. Cheap to do unconditionally; when the
          // route does change the effect just repeats a scroll to 0.
          if (link && !link.closest(".rt"))
            window.scrollTo({ top: 0, left: 0, behavior: "instant" });
        }}>
        <div className="topline">
          {/* Phone only (display:none above the breakpoint, where the rail
              opens on hover and needs no button). It sits BEFORE the brand
              because that is where a drawer's handle is expected, and the
              drawer opens from that edge. */}
          <button type="button" className="navtoggle" ref={burgerRef}
                  aria-expanded={drawerOpen} aria-controls="mainnav"
                  aria-label="Open navigation" title="Menu"
                  onClick={() => setDrawerOpen((v) => !v)}>
            <svg viewBox="0 0 24 24" width="22" height="22" fill="none"
                 stroke="currentColor" strokeWidth="1.9" strokeLinecap="round"
                 strokeLinejoin="round" aria-hidden="true" focusable="false">
              <path d="M4 7h16M4 12h16M4 17h16" />
            </svg>
          </button>
          {/* the logo IS the home button: home carries the
              Today|Week|Month|Year lens picker; no Today tab */}
          <NavLink to="/" className="brand" title="Home">
            <img src="/app/icon.svg" alt="" width={20} height={20} />
            <span className="hide-m">Oikonome</span>
          </NavLink>
          <span className="rt">
            {/* no "view-only" pill: the role shows in what a viewer can
                and cannot do, not as a badge */}
            {/* STATUS, not a control. A sync button here would be almost
                always a no-op on a webhook-fed instance: transactions
                arrive within seconds of the
                bank feeding Plaid, and everything else is on the
                scheduled sweep — so the click usually did nothing visible, which
                is how a person learns a control is broken. The manual
                door that survives is the per-connection ↻ on Accounts,
                where the result can be explained against that bank's own
                clock. Nothing here can make a bank send data; only
                Plaid's /transactions/refresh could, and the app does not
                call it. */}
            <SyncChip viewer={viewer} />
            {/* Feedback is icon-only, left of Help — keeps the top bar
                quiet while still one click away. */}
            {feedbackOn && (
              <NavLink to="/feedback" className="hdr-ic hdr-round hdr-fold"
                title="Feedback & bug reports"
                aria-label="Feedback & bug reports"
                style={{ fontSize: 14 }}>
                {/* Inline SVG, not the 💬 emoji: the emoji renders as a
                    filled colour glyph no CSS can restyle, so it sat white
                    and solid in a bar of currentColor outlines. Same lesson
                    as the bell below. */}
                <svg aria-hidden="true" width="14" height="14"
                     viewBox="0 0 24 24" fill="none" stroke="currentColor"
                     strokeWidth="2" strokeLinecap="round"
                     strokeLinejoin="round" style={{ display: "block" }}>
                  <path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 8.5-8.5h.5a8.5 8.5 0 0 1 8 8v.5z" />
                </svg>
              </NavLink>
            )}
            {/* help lives behind a ? by the user menu, not a
                nav text item. the ? deep-links the guide for the
                page you're ON (?topic=…); unknown routes land on the
                catalog as before. */}
            {/* Alerts as a bell instead of a nav item.
                A text tab cannot carry a COUNT; this can, and the count
                is the whole reason to look. Severity drives the dot colour
                from the same g/a/r vocabulary the Alerts rows use, so an
                amber "heads up" never looks like a red "something broke".
                Matches the ? circle's geometry deliberately — two icons of
                different sizes in one cluster read as an accident. */}
            <AlertsBell />
            <NavLink to={helpHref(loc.pathname, loc.search)} className="hdr-ic hdr-round hdr-fold"
              title="Help — guides, search, FAQ"
              aria-label="Help — guides, search, FAQ"
              // the glyph sat a pixel low in the old 28px line box; the
              // padding keeps it where it was
              style={{ fontSize: 13, paddingTop: 2 }}>?</NavLink>
            <details className="usermenu">
              {/* long addresses truncated unreadably — show the
                  local part in the chrome; the full address lives on
                  hover and as the menu's first line */}
              <summary className="hdr-ic" title={me.data.email}>
                {me.data.email.split("@")[0].slice(0, 1)}
                <span className="um-rest">
                  {me.data.email.split("@")[0].slice(1)}</span></summary>
              <div className="usermenu-panel">
                <span className="usermenu-email">{me.data.email}</span>
                {/* at phone width the header's Feedback and Help icons
                    fold in here, so the bar fits 320 px without scrolling
                    sideways (index.css .hdr-fold / .um-fold) */}
                {feedbackOn && (
                  <NavLink to="/feedback" className="um-fold"
                    onClick={(e) => (e.target as HTMLElement).closest("details")
                      ?.removeAttribute("open")}>Feedback &amp; bug reports</NavLink>)}
                <NavLink to={helpHref(loc.pathname, loc.search)} className="um-fold"
                  onClick={(e) => (e.target as HTMLElement).closest("details")
                    ?.removeAttribute("open")}>Help</NavLink>
                <NavLink to="/settings"
                  onClick={(e) => (e.target as HTMLElement).closest("details")
                    ?.removeAttribute("open")}>Settings</NavLink>
                <button onClick={cycleTheme}>
                  Theme: {theme}
                  {theme === "auto" ? " (follows device)" : ""}</button>
                <button onClick={() =>
                  // hard redirect, not invalidateQueries() — the latter
                  // refetched every query, each now 401, cascading through
                  // the auth-redirect (the visible sign-out lag). Land on
                  // the SPA login (/app/) so the demo returns to its
                  // unified login: land on /login (the single login page —
                  // passkey + password + forgot + demo-prefill all live there).
                  signOutHere().finally(() => { window.location.href = "/login"; })}>
                  Sign out</button>
              </div>
            </details>
          </span>
        </div>
        {/* one <nav> serves both shapes — a left icon rail on
            desktop, a slide-in drawer on a phone. Same DOM, different
            CSS, so a destination can never exist in one and not the
            other. Groups run in order: manage / reports / wealth /
            system. */}
        <nav id="mainnav" ref={navRef}>
          {/* Drawer-only head. The open panel covers the top bar, so the
              brand and the ☰ that opened it are both behind the scrim and
              unreachable — the close control and the Home link have to be
              inside the panel or they do not exist while it is open. */}
          <div className="drawer-head">
            <NavLink to="/" className="drawer-brand" title="Home">
              <img src="/app/icon.svg" alt="" width={22} height={22} />
              <span>Oikonome</span>
            </NavLink>
            <button type="button" className="drawer-close" ref={closeRef}
                    aria-label="Close navigation" title="Close"
                    onClick={() => { setDrawerOpen(false);
                                     burgerRef.current?.focus(); }}>
              <svg viewBox="0 0 24 24" width="20" height="20" fill="none"
                   stroke="currentColor" strokeWidth="1.9"
                   strokeLinecap="round" strokeLinejoin="round"
                   aria-hidden="true" focusable="false">
                <path d="M6 6l12 12M18 6L6 18" />
              </svg>
            </button>
          </div>
          <div className="navscroll">
          <NavLink to="/transactions" className={tab}><span className="nav-i">{ICON["/transactions"]}</span><span className="nav-t">Transactions</span></NavLink>
          <NavLink to="/bills" end className={tab}><span className="nav-i">{ICON["/bills"]}</span><span className="nav-t">Bills &amp; Income</span></NavLink>
          <NavLink to="/budget" end className={tab}><span className="nav-i">{ICON["/budget"]}</span><span className="nav-t">Budget</span></NavLink>
          <span className="navsep" />
          <AssistantTab />
          <NavLink to="/cashflow" className={tab}><span className="nav-i">{ICON["/cashflow"]}</span><span className="nav-t">Cash Flow</span></NavLink>
          <NavLink to="/debt" className={tab}><span className="nav-i">{ICON["/debt"]}</span><span className="nav-t">Debt</span></NavLink>
          {/* Merchants is deliberately NOT in the main nav: it is a
              correction tool you visit occasionally, not a daily surface,
              and is reached from Settings → App & display (its
              own page at /merchants, same as Rules). */}
          <span className="navsep" />
          <NavLink to="/retirement" className={tab}><span className="nav-i">{ICON["/retirement"]}</span><span className="nav-t">Retire</span></NavLink>
          <NavLink to="/networth" className={tab}><span className="nav-i">{ICON["/networth"]}</span><span className="nav-t">Net Worth</span></NavLink>
          <span className="navsep" />
          {/* Alerts moved to the header bell (it needed a count) and
              Settings has always been in the user menu as "Settings &
              sessions" — a second entry point earned nothing. Accounts
              stays: it is the only route to fixing a broken bank
              connection, and "Accounts" inside a menu opened from your own
              email address reads as user accounts, not bank accounts. */}
          {/* the Business tab appears only once a business EXISTS.
              Most households never run one, and a
              permanently empty top-level tab makes the app look like it is
              built for someone else. Set one up in Settings → App & display →
              Business wizard and the tab appears. The /business route stays
              reachable either way, so a bookmark or a stale link still lands
              on the page (which has its own empty state pointing at the
              wizard) instead of a blank screen. */}
          {me.data.has_business &&
            <NavLink to="/business" className={tab}><span className="nav-i">{ICON["/business"]}</span><span className="nav-t">Business</span></NavLink>}
          <NavLink to="/accounts" className={tab}><span className="nav-i">{ICON["/accounts"]}</span><span className="nav-t">Accounts</span></NavLink>
          <SetupTab owner={owner} />
          {/* pin lives at the END of the rail, after the destinations: it
              is chrome for the nav, not a destination itself. Hidden on the
              phone bar, where there is nothing to pin. */}
          <button type="button" className="rail-pin"
                  aria-pressed={railPinned}
                  title={railPinned ? "Unpin the sidebar" : "Keep the sidebar open"}
                  aria-label={railPinned ? "Unpin the sidebar" : "Keep the sidebar open"}
                  onClick={(e) => {
                    setRailPinned((v) => !v);
                    // Drop focus on mouse activation, exactly as the nav
                    // links do: unpinning leaves focus on this button, and
                    // :focus-within would hold the rail open long after
                    // the pointer had gone. Keyboard clicks
                    // (detail 0) keep focus and the labels stay revealed.
                    if (e.detail > 0) e.currentTarget.blur();
                  }}>
            <span className="nav-i" aria-hidden="true">
              <svg viewBox="0 0 24 24" width="20" height="20" fill="none"
                   stroke="currentColor" strokeWidth="1.75"
                   strokeLinecap="round" strokeLinejoin="round">
                {railPinned ? <path d="M15 6l-6 6 6 6" />
                            : <path d="M9 6l6 6-6 6" />}
              </svg>
            </span>
            <span className="nav-t">{railPinned ? "Unpin" : "Keep open"}</span>
          </button>
        </div></nav>
      {/* The scrim is a SIBLING OF <nav>, inside the header, and that
          placement is the whole fix for a drawer that came up dimmed.
          header.top is position:sticky with z-index:5, which makes it a
          stacking context, so nav's z-index:40 never escapes it — it is
          only ever "40 within the header's 5". Rendered outside the header
          the scrim's 39 beat that 5 outright and painted over the panel,
          menu and all, which read as the nav dimming itself. Exactly the
          trap .rt hits one element over, in the other direction: a z-index
          cannot lift a descendant out of its ancestor's layer. Inside, the
          two compare in one context and 40 > 39 means what it says.

          Rendered only while open, so it costs nothing the rest of the time
          and can never swallow a tap because a transition left it around.
          aria-hidden: the drawer already carries the close control, and a
          screen reader announcing an unlabelled div is noise. */}
      {drawerOpen && (
        <div className="navscrim" aria-hidden="true" data-dialog-keep=""
             onClick={() => { setDrawerOpen(false);
                              burgerRef.current?.focus(); }} />
      )}
      </div></header>
      {/* demo instances wipe + regenerate on the hour (worker
          cron minute=0) — a visible countdown so visitors know the sandbox
          resets itself */}
      {me.data?.demo && <DemoResetCountdown />}
      {/* operator broadcast. A deadline makes it a REBOOT
          countdown — not dismissible; ticks down, then overlays and
          reconnects. Plain broadcasts stay session-dismissible. */}
      {me.data?.broadcast && (me.data.broadcast.deadline
        ? <RebootCountdown deadline={me.data.broadcast.deadline} failing={meFailing}
                           seen={restartSeen}
                           message={me.data.broadcast.message} />
        : readStore("session", "bc-" + me.data.broadcast.message) === null && (
        <div className={`note topnote ${me.data.broadcast.severity === "warn" ? "bad" : "info"}`}>
          <span style={{ flex: 1 }}>
            {me.data.broadcast.severity === "warn" ? "⚠" : "•"}{" "}
            {me.data.broadcast.message}</span>
          <button className="dismiss" title="dismiss" aria-label="Dismiss"
                  onClick={(e) => {
                    writeStore("session", "bc-" + me.data!.broadcast!.message, "1");
                    (e.currentTarget.parentElement as HTMLElement).style.display = "none";
                  }}>✕</button>
        </div>
      ))}
      {/* the mail provider has told us this address is
          undeliverable. That is a FACT about the address, not a guess about
          a young account, so it skips the grace window and it shows
          on self-host too — a refused relay is exactly the thing a
          self-hoster needs told. Red, not yellow: the daily verdict is the
          product, and right now it is not arriving. The provider's own
          words are quoted rather than paraphrased, because "unknown user"
          is what makes a typo obvious to the person who typed it. */}
      {me.data?.email_delivery && (
        <div className="note bad topnote">
          <span style={{ flex: 1 }}>
            <b>Your email isn't arriving.</b>{" "}
            {me.data.email_delivery.state === "complained"
              ? <>Mail to <b>{me.data.email}</b> was marked as spam, so we've
                  stopped sending it.</>
              : <>We couldn't deliver to <b>{me.data.email}</b>
                  {me.data.email_delivery.bounce_type === "HardBounce"
                    ? " — the mail server says the address doesn't exist"
                    : ""}.</>}
            {me.data.email_delivery.did_you_mean && (
              <> Did you mean <b>{me.data.email_delivery.did_you_mean}</b>?</>)}
            {" "}Scheduled emails are paused until it's fixed.{" "}
            <Link to="/settings/email">Fix your address</Link>.
          </span>
        </div>
      )}
      {/* hosted accounts verify their email — the daily verdict
          email is the product, so an unverified address gets one calm,
          persistent nudge (server 403s nothing; this is only a nag).
          HELD until the account is ≥3 days old — a fresh signup
          isn't nagged on day one; the banner appears only if still
          unverified after the grace window.
          suppressed while the bounce banner is up — two banners
          about the same address, one calm and one urgent, would read as a
          contradiction. */}
      {me.data?.hosted && me.data.verified === false
        && !me.data.email_delivery
        && verifyNagDue(me.data.created_at, me.data.verify_deadline) && (
        <div className="note topnote">
          <span style={{ flex: 1 }}>
            Verify your email — we sent a link to <b>{me.data.email}</b>.
            No email? Check spam, or resend.
            {me.data.verify_deadline && <>
              {" "}Unconfirmed accounts are frozen on{" "}
              {mmdd(me.data.verify_deadline)} and deleted a week later.</>}
          </span>
          <button style={{ whiteSpace: "nowrap" }}
            onClick={() => api.verifyResend()
              .then((r) => window.dispatchEvent(new CustomEvent("oiko-toast",
                { detail: r.verified ? "Already verified — reload."
                                     : "Verification email sent." })))
              .catch((e) => window.dispatchEvent(new CustomEvent("oiko-toast",
                { detail: `Resend failed: ${errText(e)}` })))}>
            Resend</button>
        </div>
      )}
      <RouteTitle demo={!!me.data.demo} />
      <main id="main" tabIndex={-1}>
        <ErrorBoundary resetKey={loc.pathname}>
          <AppRoutes me={me.data} homeWeb={settingsQ.data?.home_web}
                     homeKnown={settingsQ.isSuccess || settingsQ.isError}
                     homeOk={settingsQ.isSuccess} />
        </ErrorBoundary>
        <footer className="mut" style={{ textAlign: "center", fontSize: 12,
                 padding: "1.2rem 0 .8rem" }}>
          {/* the version opens the release notes on GitHub — the releases
              index, which always exists, not a tag page */}
          <a href={RELEASES} target="_blank"
             rel="noopener noreferrer" style={{ color: "inherit" }}>
            Oikonome {me.data.version}</a>
          {/* free software: the source of what is running is one link away */}
          {" · "}
          <a href={SOURCE} target="_blank" rel="noopener noreferrer"
             style={{ color: "inherit" }}>source</a>
          {ext.legal.privacy && (<>
            {" · "}
            <a href={ext.legal.privacy} target="_blank"
               rel="noopener noreferrer" style={{ color: "inherit" }}>Privacy</a>
          </>)}
          {me.data.donate_url && (<>
            {" · "}
            <a href={me.data.donate_url} target="_blank"
               rel="noopener noreferrer" style={{ color: "inherit" }}>
              ♥ Support development</a>
          </>)}
        </footer>
      </main>
      </div>{/* .shell */}
    </LogosProvider>
  );
}

const RELEASES = "https://github.com/oikonome/oikonome/releases";
const SOURCE = "https://github.com/oikonome/oikonome";

// ---- header chrome as leaves --------------------------------------
// Each of these owns its own query, so a poll or resolve re-renders one
// chip, one bell, one tab — not App, whose re-render takes the nav, the
// theme, the drawer AND the current page with it. What each one fetches starts once /api/me has resolved, because
// none of them mounts before the auth gate passes.

function SyncChip({ viewer }: { viewer: boolean }) {
  const qc = useQueryClient();
  // header chip: relative age of the last successful pull (last_sync)
  // while a sync is in flight this is the progress feed, so it
  // polls at a pace you can watch. Idle it is 20s, not 60s, and that is
  // the whole difference between showing scheduled syncs
  // and only pretending to: a cron pull often finishes inside 40 seconds,
  // so a minute-long gap would step straight over most of them and the
  // feature would work solely for syncs the user started by hand. Three
  // requests a minute for a couple of indexed reads, and react-query stops
  // polling entirely once the tab is hidden.
  const conns = useQuery({ queryKey: ["connections"], queryFn: api.connections,
                           retry: false,
                           refetchInterval: (q) =>
                             q.state.data?.syncing ? 1_500 : 20_000 });
  const syncing = conns.data?.syncing ?? false;
  const syncProg = conns.data?.sync_progress ?? null;
  // When a sync FINISHES, every figure on screen is stale — balances, the
  // verdict, the month's totals. Refetch on the running→idle edge only: a
  // plain "invalidate whenever not syncing" would refetch the whole app on
  // every 60s poll forever.
  const wasSyncing = useRef(false);
  useEffect(() => {
    if (wasSyncing.current && !syncing) qc.invalidateQueries();
    wasSyncing.current = syncing;
  }, [syncing, qc]);
  // mounted for a viewer too (the refetch-on-finish above is for them as
  // well); only the chip itself is owner/member chrome
  if (viewer) return null;
  const rows = conns.data?.connections ?? [];
  // nothing to report until there is a connection to have read
  if (!syncing && rows.length === 0) return null;
  // The clock is the server's phrase ("synced 12m ago"); the chip owns
  // the verb, so only the age is kept.
  const age = (conns.data?.last_sync ?? "").replace(/^synced\s+/, "");
  // amber = a connection that needs the person's hand (re-auth, gone and
  // not linked again); a bank that is merely down or slow is green like
  // any other "not right now" — red/amber for that is what made them stop
  // meaning anything. The server decides which (needs_attention), and the
  // Settings row and the phone print the same count.
  const attention = (conns.data?.attention ?? 0) > 0;
  // Status, not a control: a small dot says "healthy" at a glance, the
  // words carry the clock; no
  // border, no background, no hover — nothing that reads as a button,
  // because on a webhook-fed instance there is nothing to press. While a
  // sync runs the dot turns blue and pulses and the fill behind the words
  // is the progress bar, so the one moment it carries information still
  // shows.
  return (
    <span className={"syncchip" + (syncing ? " syncing" : "")}
      aria-live="polite"
      aria-busy={syncing}
      title={syncing
        ? "checking your connections for anything new"
        : (attention
            ? "a connection needs your attention — see Accounts"
            : "when your connections were last read. Banks send data "
              + "to Plaid on their own schedule; each connection's own "
              + "clock is on the Accounts page.")}>
      {/* the fill IS the progress bar: the chip does not change
          shape, it just fills, so the header never reflows mid-sync.
          Determinate once the worker has reported how many
          connections there are; a slow indeterminate sweep until
          then, because a bar that sits at 0% reads as stuck. */}
      {syncing && (
        // done===0 is still indeterminate. Knowing the denominator
        // is not the same as having made progress, and a fill of
        // width 0 shows nothing moving at all: "syncing 0 of N" over
        // a 0px bar.
        <span className={"syncfill" + (syncProg && syncProg.done > 0
                                       ? "" : " indet")}
              style={syncProg && syncProg.done > 0
                ? { width: `${Math.round(100 * syncProg.done / syncProg.total)}%` }
                : undefined} />
      )}
      <span className="syncchip-t">
        <span className={"syncdot"
                         + (syncing ? " busy" : attention ? " warn" : "")}
              aria-hidden="true" />
        {syncing
          ? (!syncProg
              ? "checking banks…"
              // every bank has answered but the run is still going:
              // the post-pull passes. A real sync can sit on "N of N"
              // and keep spinning for a while,
              // which reads as stuck rather than nearly done — so the
              // tail NAMES its stage. "finishing up…" stays
              // as the fallback for a phase the server did not send.
              : syncProg.done >= syncProg.total
                ? (syncProg.phase === "products"
                    ? "balances & holdings…"
                    : syncProg.phase === "categorize"
                      ? "categorising…"
                      : "finishing up…")
                : `checking banks · ${syncProg.done} of ${syncProg.total}`)
          : (attention
              ? (age ? `needs attention · ${age}` : "needs attention")
              : (age ? `up to date · ${age}` : "not read yet"))}
      </span>
    </span>
  );
}

function AlertsBell() {
  // Alerts live in the header bell, so the count has to be here rather
  // than on the Alerts page. Cheap: the same /alerts/history the
  // page already uses, shared through the query cache, so opening Alerts is
  // still one request in total. Only ACTIVE and UNDISMISSED rows count — a
  // dismissed warning that is still technically active is one the user has
  // already answered, and re-badging it would train them to ignore the bell.
  const alertsQ = useQuery({ queryKey: ["alertsHistory"],
                             queryFn: api.alertsHistory, retry: false,
                             staleTime: 60_000 });
  const live = useMemo(
    () => (alertsQ.data?.alerts || []).filter(
      (a) => a.active && !a.dismissed),
    [alertsQ.data]);
  const alertN = live.length;
  // worst severity drives the dot colour, using the same vocabulary as the
  // rows on the page: bad → red, warn → amber, anything else → blue. An
  // amber "heads up" must not look like a red "something broke".
  const alertColor = live.some((a) => a.severity === "bad") ? "var(--red)"
    : live.some((a) => a.severity === "warn") ? "var(--amber)"
    : "var(--blue)";
  // "nothing needs attention" is a claim, made only from a read that
  // answered: unread (loading or failed), the bell is just "Alerts"
  const alertLabel = alertsQ.data === undefined ? "Alerts"
    : alertN === 0 ? "Alerts — nothing needs attention"
    : `Alerts — ${alertN} need${alertN === 1 ? "s" : ""} attention`;
  return (
    <NavLink to="/alerts" className="hdr-ic hdr-round"
      title={alertLabel} aria-label={alertLabel}
      style={{ fontSize: 14 }}>
      {/* Inline SVG, not the 🔔 emoji: the emoji renders gold on
          every platform and no CSS can recolour it, so it read as a
          warning badge sitting permanently next to a neutral ?.
          currentColor inherits var(--ink) exactly like the ? glyph,
          so the two icons are the same weight and colour until the
          badge says otherwise. */}
      <svg aria-hidden="true" width="14" height="14"
           viewBox="0 0 24 24" fill="none" stroke="currentColor"
           strokeWidth="2" strokeLinecap="round"
           strokeLinejoin="round" style={{ display: "block" }}>
        <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9" />
        <path d="M13.73 21a2 2 0 0 1-3.46 0" />
      </svg>
      {alertN > 0 && (
        <span aria-hidden="true" style={{
          position: "absolute", top: -4, right: -4, minWidth: 16,
          height: 16, padding: "0 3px", boxSizing: "border-box",
          // flex centres the digit both ways; a line height equal to the
          // box sat it low once the border took its pixel
          display: "flex", alignItems: "center", justifyContent: "center",
          lineHeight: 1, fontVariantNumeric: "tabular-nums",
          borderRadius: 999, fontSize: 10, fontWeight: 700,
          color: "#fff", background: alertColor,
          border: "1px solid var(--card)" }}>
          {alertN > 9 ? "9+" : alertN}</span>
      )}
    </NavLink>
  );
}

function AssistantTab() {
  const asstAvail = useQuery({ queryKey: ["assistant-status"],
                              queryFn: assistantApi.status, retry: false });
  // a failed status read is not "none configured": keep the tab
  if (!(asstAvail.isError || asstAvail.data?.available)) return null;
  return (
    <NavLink to="/assistant" className={tab}><span className="nav-i">{ICON["/assistant"]}</span><span className="nav-t">Assistant</span></NavLink>
  );
}

// Whether the guided setup still has steps to offer — the nav pill and
// the root-route redirect both ask. Same cached query either way.
function useSetupPending(owner: boolean): boolean {
  // offer the guided wizard until every step is done or dismissed
  const ob = useQuery({ queryKey: ["onboarding"], queryFn: api.onboarding,
                        retry: false, staleTime: 30_000 });
  // the pill leads into the guided setup, which connects banks and
  // configures the instance — the owner's walk, so a member is not
  // offered a shortcut into a page that tells them to ask someone else
  // "every step done" is the Today checklist's own predicate, not a copy
  // of it — a copy drifts the moment a step is added (mobile reads the
  // same rule)
  const setupPending = owner && !!ob.data && !ob.data.wizard_done &&
    checklistOpen(ob.data);

  return setupPending;
}

function SetupTab({ owner }: { owner: boolean }) {
  const setupPending = useSetupPending(owner);
  if (!setupPending) return null;
  return (
    /* Same anatomy as every sibling — .nav-i icon + .nav-t label —
       because the collapsed rail clips anything else — a bare text
       node would show as "Fini…". The green lives on the class. */
    <NavLink to="/welcome" title="Finish setup"
      className={(p) => tab(p) + " nav-finish"}>
      <span className="nav-i">{I(<>
        <path d="M4 21V4" />
        <path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V4s-1 1-4 1-5-2-8-2-4 1-4 1" />
      </>)}</span>
      <span className="nav-t">Finish setup</span>
    </NavLink>
  );
}

// The routes, memoised on the signed-in row alone: App re-renders for the
// drawer, the theme, the rail pin and every /api/me refetch, and none of
// those is a reason to re-render the page. Navigation still reaches
// <Routes> through the router context, not through props.
// The default home page applies to a LAUNCH, not to a navigation: decided
// once at module load from where the page actually opened. A deep link,
// a bookmark to another page, or a lens query on "/" is an intent of its
// own and is left alone; a later click on the logo really means Today.
// (Decided here rather than in render so React's double-invoked renders
// under StrictMode cannot consume the redirect before it happens.)
let launchHome = (() => {
  const p = window.location.pathname.replace(/\/+$/, "");
  return (p === "/app" || p === "") && !window.location.search;
})();

// the household the most recently loaded tab is signed in to; other tabs
// watch it to notice a sign-in as someone else
const IDENTITY_KEY = "oiko-identity";

// signOut() itself drops the remembered launch home, so every sign-out
// door (this shell's and the two-factor gate's) forgets it the same way.
function signOutHere(): Promise<void> {
  return signOut();
}

// Where a launch should land for this household: its chosen page when
// that is one the web can open (Business only with a business), else Today.
function launchTarget(homeWeb: string | null | undefined,
                      hasBusiness: boolean): string {
  const known = WEB_HOMES.some(([r]) => r === homeWeb);
  return known && homeWeb && (homeWeb !== "/business" || hasBusiness)
    ? homeWeb : "/";
}

// main.tsx may already have moved the launch to the home this browser
// remembered, before anything knew who is signed in or what the server
// says now. It records the guess here so the routes can check it.
let preRouted: string | null = null;
export function notePreRoute(home: string) { preRouted = home; }

function HomeGate({ homeWeb, homeKnown, hasBusiness }: {
  homeWeb: string | null | undefined; homeKnown: boolean;
  hasBusiness: boolean;
}) {
  const pending = launchHome;
  useEffect(() => { if (homeKnown) launchHome = false; }, [homeKnown]);
  if (pending) {
    if (!homeKnown) return null;
    const target = launchTarget(homeWeb, hasBusiness);
    if (target !== "/") return <Navigate to={target} replace />;
  }
  return <Home />;
}

const AppRoutes = memo(function AppRoutes({ me, homeWeb, homeKnown, homeOk }: {
  me: Me; homeWeb: string | null | undefined; homeKnown: boolean;
  homeOk: boolean;
}) {
  // Settle a launch main.tsx pre-routed from the remembered home. The
  // launch is spent either way — HomeGate never mounted, so without this
  // the first click on the logo would be taken for the launch and sent
  // back to the home page instead of Today. And when the server's answer
  // differs (home moved back to Today, or a different household on this
  // browser), a launch still sitting on the guess is moved to the right
  // page. A failed settings read keeps the guess: it is not an answer.
  // The address is read from window, not useLocation, so this memoised
  // tree does not re-render on every navigation.
  const nav = useNavigate();
  useEffect(() => {
    if (!homeKnown || preRouted === null) return;
    const guess = preRouted;
    preRouted = null;
    launchHome = false;
    if (!homeOk) return;
    const here = window.location.pathname.replace(/\/+$/, "");
    const target = launchTarget(homeWeb, !!me.has_business);
    if (here === "/app" + guess && target !== guess)
      nav(target, { replace: true });
  }, [homeKnown, homeOk, homeWeb, me.has_business, nav]);
  // A new account lands in the guided setup, not on an empty dashboard.
  //
  // Signup redirects to /app/welcome, but a LOGIN always lands on /app/ —
  // and on hosted the first thing after signup is email verification and
  // the 2FA gate, so the very next thing anyone does is log in. The wizard
  // would otherwise be reachable only through the green "Finish setup"
  // pill in the nav: easy to miss, and on a phone it sits behind the menu.
  // First login should walk you through the welcome wizard.
  //
  // ONLY from the root, and only until they leave on purpose — the wizard's
  // own exits navigate here, so without `hasLeftWizard()` this would bounce
  // them back in with no way out. `ob.data` gates it, so nothing redirects
  // before onboarding state has loaded (no flash, no wrong guess).
  const wantsWizard = useSetupPending(isOwner({ data: me }))
    && !hasLeftWizard(me.tenant_id);
  return (
    <Routes>
      {/* inside a boundary like every other route: a boundary that is
          already mounted keeps its content up through a transition to a
          page whose chunk is still arriving, where a boundary mounted by
          that navigation commits its fallback and React then holds the
          resolved page for its fallback throttle — 300 ms on every
          first click out of Today */}
      <Route path="/" element={lazyRoute(
        wantsWizard ? <Navigate to="/welcome" replace />
        : <HomeGate homeWeb={homeWeb} homeKnown={homeKnown}
                    hasBusiness={!!me.has_business} />)} />
      {/* signed-in users hitting an invite link just go home */}
      {/* an invite link opened while SOMEONE ELSE is signed in on
          this browser (the owner, typically) must not be swallowed
          into their session — the invitee gets a fresh login */}
      <Route path="/invite" element={<InviteWhileSignedIn email={me.email} />} />
      <Route path="/welcome" element={lazyRoute(<Welcome />)} />
      {/* where the bank tab lands after Plaid's Hosted Link, when the
          instance asks for it: it wakes the tab that started the link */}
      <Route path="/plaid/done" element={lazyRoute(<PlaidDone />)} />
      <Route path="/business/setup" element={lazyRoute(<BusinessSetup />)} />
      <Route path="/retirement/setup" element={lazyRoute(<RetirementSetup />)} />
      <Route path="/transactions" element={lazyRoute(<Transactions />)} />
      <Route path="/items" element={lazyRoute(<Items />)} />
      <Route path="/budget" element={lazyRoute(<Budget />)} />
      {/* the planner lives on /budget */}
      <Route path="/balance"
             element={<Navigate to="/budget" replace />} />
      {/* Spending is the Cash Flow "spending" tab, not a page of its
          own — old bookmarks and emailed links still land on the report */}
      <Route path="/spending"
             element={<Navigate to="/cashflow?tab=spending" replace />} />
      <Route path="/rules" element={lazyRoute(<Rules />)} />
      <Route path="/merchants" element={lazyRoute(<Merchants />)} />
      <Route path="/assistant" element={lazyRoute(<Assistant />)} />
      <Route path="/cashflow" element={lazyRoute(<CashFlow />)} />
      {/* Fees is a section of Net Worth, not a tab —
          old bookmarks and emailed links still land somewhere real */}
      <Route path="/fees" element={<Navigate to="/networth" replace />} />
      <Route path="/retirement" element={lazyRoute(<Retirement />)} />
      <Route path="/networth" element={lazyRoute(<NetWorth />)} />
      <Route path="/debt" element={lazyRoute(<Debt />)} />
      <Route path="/alerts" element={lazyRoute(<Alerts />)} />
      {/* the pages Today opens (specs/today-layout.md); ?date= is the
          day on view */}
      <Route path="/needs-you" element={lazyRoute(<NeedsYou />)} />
      <Route path="/goals-progress" element={lazyRoute(<GoalsProgress />)} />
      <Route path="/month-budget" element={lazyRoute(<MonthBudget />)} />
      <Route path="/cash-timeline" element={lazyRoute(<CashTimeline />)} />
      <Route path="/bills" element={lazyRoute(<Bills />)} />
      <Route path="/bills/history" element={lazyRoute(<BillsHistory />)} />
      <Route path="/accounts" element={lazyRoute(<Accounts />)} />
      <Route path="/reimburse" element={lazyRoute(<Reimburse />)} />
      <Route path="/business" element={lazyRoute(<Business />)} />
      <Route path="/import" element={lazyRoute(<Import />)} />
      <Route path="/settings" element={lazyRoute(<Settings />)} />
      {/* a section is a route, so it deep-links and Back works */}
      <Route path="/settings/:sec" element={lazyRoute(<Settings />)} />
      <Route path="/doctor" element={lazyRoute(<Doctor />)} />
      <Route path="/help" element={lazyRoute(<Help />)} />
      <Route path="/testing" element={lazyRoute(<Feedback />)} />
      <Route path="/feedback" element={lazyRoute(<Feedback />)} />
      {/* unknown client routes get a branded not-found view
          instead of a blank main area (the server serves index.html
          for every /app path, so this is the only 404 a user sees
          under /app) */}
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
});

// The demo's hourly-reset countdown. The reset cron fires at
// minute 0 UTC, i.e. on the epoch hour boundary — so the remaining time
// is purely client-clock math, no server round-trip.
// branded not-found for unknown client routes — renders inside
// the app chrome (nav stays usable), styled like the suspended/deleted
// cards, linking back to Today. The classical garnish mirrors the
// server-side error pages: real quotes, Greek first, translation beneath
// (οἰκονόμος is a Greek word — the house style gets to wink in Greek).
const NOT_FOUND_QUOTES: [string, string, string][] = [
  ["πάντα χωρεῖ καὶ οὐδὲν μένει",
   "Everything flows and nothing stays.",
   "Heraclitus (Plato, Cratylus 402a)"],
  ["φύσις κρύπτεσθαι φιλεῖ",
   "Nature loves to hide.",
   "Heraclitus, DK B123"],
  ["ἐὰν μὴ ἔλπηται ἀνέλπιστον, οὐκ ἐξευρήσει",
   "If you do not expect the unexpected, you will not find it.",
   "Heraclitus, DK B18"],
  ["ψυχῆς πείρατα ἰὼν οὐκ ἂν ἐξεύροιο, πᾶσαν ἐπιπορευόμενος ὁδόν",
   "You could travel every road and never find the limits of the soul.",
   "Heraclitus, DK B45"],
  ["ἄνδρα μοι ἔννεπε, Μοῦσα, πολύτροπον, ὃς μάλα πολλὰ πλάγχθη",
   "Sing to me, Muse, of the man of many turns, who wandered far and wide.",
   "Homer, Odyssey 1.1"],
  ["Οὖτις ἐμοί γ᾽ ὄνομα",
   "Nobody — that is my name.",
   "Odysseus to the Cyclops — Homer, Odyssey 9.366"],
  ["οὐ μὰν ἐκλελάθοντ᾽, ἀλλ᾽ οὐκ ἐδύναντ᾽ ἐπίκεσθαι",
   "Like the sweet apple high on the topmost bough: not forgotten — the "
   + "pickers could not reach it.",
   "Sappho, fr. 105a"],
  ["ἄνθρωπον ζητῶ",
   "I am looking for a human being.",
   "Diogenes, lantern in hand (Diogenes Laertius 6.41)"],
];

function NotFoundPage() {
  const [el, en, src] = useMemo(
    () => NOT_FOUND_QUOTES[Math.floor(Math.random() * NOT_FOUND_QUOTES.length)],
    []);
  return (
    <div className="centered">
      <div className="card" style={{ maxWidth: "28rem" }}>
        <h2 style={{ marginTop: 0, fontSize: "2rem" }}>404</h2>
        <p className="mut">
          There's nothing at this address — the link may be stale or
          mistyped.
        </p>
        <blockquote className="mut"
          style={{ margin: "1rem 0 .8rem", fontStyle: "italic" }}>
          <span lang="grc">{el}</span><br />
          <span className="sub">{en}<br />— {src}</span>
        </blockquote>
        <NavLink to="/">Back to Today</NavLink>
      </div>
    </div>
  );
}

// One lockout shell for every frozen-account state: title, paragraphs,
// the sign-out that stays open server-side on purpose, and the support
// access the household granted, which is still running. Every other API call
// 403s in these states, so the app can't render anything else.
function LockoutPage({ title, paras, action }: {
  title: string; paras: string[];
  // the one way out that isn't signing out — a lockout the person can
  // escape from inside offers it here, beside Sign out
  action?: { label: string; onClick: () => void };
}) {
  return (
    <div className="centered">
      <div className="card" style={{ maxWidth: "28rem" }}>
        <h2 style={{ marginTop: 0 }}>{title}</h2>
        {paras.map((p, i) => <p key={i} className="mut">{p}</p>)}
        <div style={{ display: "flex", gap: ".5rem", flexWrap: "wrap" }}>
          {action && <button onClick={action.onClick}>{action.label}</button>}
          <button onClick={() =>
            signOutHere().finally(() => { window.location.href = "/login"; })}>
            Sign out
          </button>
        </div>
        <SupportAccessExit />
      </div>
    </div>
  );
}

function UnconfirmedPage() {
  const toast = (detail: string) =>
    window.dispatchEvent(new CustomEvent("oiko-toast", { detail }));
  return (
    <LockoutPage title="Confirm your email to keep this account"
      paras={[
        "The email address on this account was never confirmed, so the "
        + "account is frozen and will be deleted when the grace period "
        + "ends — with everything in it.",
        "We emailed a fresh confirmation link to the address you sign in "
        + "with. Open it and press “Reopen this account” on the page it "
        + "takes you to — confirming the address alone does not bring the "
        + "account back. No email? Check spam, or resend it.",
      ]}
      action={{ label: "Resend link", onClick: () => api.verifyResend()
        .then((r) => toast(r.verified
          ? "This account is already reopened — reload."
          : "Confirmation email sent."))
        .catch((e) => toast(`Resend failed: ${errText(e)}`)) }} />
  );
}

function PendingDeletePage() {
  return (
    <LockoutPage title="This account is scheduled for deletion"
      paras={[
        "The grace window is still open, so nothing has been erased yet "
        + "and everything is recoverable — but the account is frozen "
        + "until someone cancels the deletion.",
        "Contact support to cancel it, and mention the email address you "
        + "sign in with. When the window lapses the data is purged for "
        + "good.",
      ]} />
  );
}

function SuspendedPage() {
  return (
    <LockoutPage title="Your account has been suspended"
      paras={[
        "Sign-in works but the account is on hold, usually while "
        + "something is sorted out with the operator. Your data is "
        + "intact — nothing has been deleted.",
        "If you think this is a mistake, contact support and mention "
        + "the email address you sign in with.",
      ]} />
  );
}

// A landing page after a successful account deletion follows below (the
// server wiped the tenant and cleared the session cookie before the SPA
// navigates there).
/** /app/invite reached with a live session: the link is for someone
 *  else — offer to sign out and take it fresh. Without a token it is just
 *  a stray URL → home. */
function InviteWhileSignedIn({ email }: { email: string }) {
  const token = new URLSearchParams(window.location.search).get("token");
  if (!token) return <Navigate to="/" replace />;
  return (
    <div className="centered"><div className="card"
         style={{ maxWidth: "26rem" }}>
      <h1 style={{ marginTop: 0 }}>Household invite</h1>
      <p className="mut">This browser is signed in as <b>{email}</b>. The
        invite is for a new member, so accepting it starts a fresh sign-in
        — you'll be signed out here first.</p>
      <button className="pri" onClick={async () => {
        try { await signOutHere(); } catch { /* cookie may already be gone */ }
        window.location.href = `/app/invite?token=${encodeURIComponent(token)}`;
      }}>Sign out and accept the invite</button>
      <p className="mut" style={{ marginTop: ".8rem" }}>
        <Link to="/">Not now — back to the app</Link></p>
    </div></div>
  );
}

function AccountDeletedPage() {
  // recorded, not carried out yet: saying "deleted" would be untrue
  const pending = new URLSearchParams(location.search).has("pending");
  if (pending) return (
    <div className="centered">
      <div className="card" style={{ maxWidth: "28rem" }}>
        <h2 style={{ margin: 0 }}>Your account will be deleted</h2>
        <p className="mut">Your request is recorded and the account is
          locked. The deletion finishes by itself, usually within a day;
          you don't need to do anything. We'll email you when it's done.</p>
      </div>
    </div>
  );
  return (
    <div className="centered">
      <div className="card" style={{ maxWidth: "28rem" }}>
        {/* the one line, nothing else: no paragraphs, no
            "back to sign-in" — there is no account to sign in to */}
        <h2 style={{ margin: 0 }}>Your account has been deleted</h2>
      </div>
    </div>
  );
}

function DemoResetCountdown() {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const left = Math.floor((3_600_000 - (now % 3_600_000)) / 1000);
  const mm = Math.floor(left / 60), ss = left % 60;
  return (
    <div className="note topnote" style={{ color: "var(--amber, #e6b159)" }}>
      <span style={{ flex: 1 }}>
        Demo instance — synthetic data. Everything resets on the hour.</span>
      <b style={{ whiteSpace: "nowrap", fontVariantNumeric: "tabular-nums" }}>
        resets in {mm}:{String(ss).padStart(2, "0")}</b>
    </div>
  );
}

// reboot choreography for a signed-in tab: the pop-up while the
// countdown runs, then a full-screen "restarting" page while the server is
// away (restartPhase; the App reloads when it answers) — the reader always
// sees SOMETHING, and gets back in without lifting a finger.
function RebootCountdown({ deadline, message, failing, seen }: {
  deadline: string; message: string; failing: boolean; seen: "out" | "back" | null;
}) {
  const [now, setNow] = useState(Date.now());
  const left = Math.max(0, Math.round((new Date(deadline).getTime() - now) / 1000));
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  // the read for the wait, fetched while the server still answers; without
  // it (the notice was first seen too late) the page goes up without one
  const [fact, setFact] = useState<RestartFact | null>(null);
  useEffect(() => {
    let on = true;
    import("./restartFacts").then((m) => { if (on) setFact(m.pickRestartFact()); }, () => {});
    return () => { on = false; };
  }, []);
  const { head, body } = splitBroadcast(message);
  const phase = restartPhase(deadline, now, failing, seen);
  if (phase === "none") return null;
  if (phase === "warn") return <RestartWarning left={left} head={head} body={body} />;
  return <RestartPage deadline={deadline} head={head} body={body} now={now} fact={fact} />;
}

// The minute before a restart: a pop-up in the middle of the page (the
// phone shows the same), because a thin bar at the top went unnoticed.
// "OK" or Escape folds it into a red pill that keeps counting. It arrives
// on a timer, so it leaves the focus alone in a field being typed in, and
// gives it back when it took it.
function RestartWarning({ left, head, body }: {
  left: number; head: string; body: string[];
}) {
  const [folded, setFolded] = useState(false);
  const [total] = useState(() => Math.max(RESTART_WARN_S, left));
  const ok = useRef<HTMLButtonElement>(null);
  const { title, message } = warnPopupText(head, body);
  useEffect(() => {
    if (folded) return;
    const had = document.activeElement as HTMLElement | null;
    const typing = !!had?.matches?.("input, textarea, select, [contenteditable]");
    if (!typing) ok.current?.focus();
    // first on the window, and alone: a dialog open underneath must not
    // close on the Escape that folds this
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault(); e.stopImmediatePropagation(); setFolded(true);
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      if (!typing && had?.isConnected) had.focus();
    };
  }, [folded]);
  if (folded)
    return (
      <div className="restart-pillbar" role="status" aria-live="polite">
        <span>⚠ {title} · {left}s</span></div>
    );
  return (
    <div className="restart-warn" role="alertdialog" aria-modal="true"
         aria-labelledby="restart-warn-title" aria-describedby="restart-warn-msg">
      <div className="restart-warn-card">
        <div className="restart-brand">
          <svg width="24" height="24" viewBox="0 0 100 100" aria-hidden="true">
            <path d="M39.7 78.2 A30 30 0 1 1 60.3 78.2" fill="none"
                  stroke="var(--blue)" strokeWidth="11" strokeLinecap="round" />
          </svg>Oikonome</div>
        <div className="restart-warn-n">{left}</div>
        <div className="restart-warn-unit">seconds</div>
        <div className="restart-prog restart-warn-prog" aria-hidden="true">
          <i style={{ width: `${warnProgress(left, total)}%` }} /></div>
        <h2 id="restart-warn-title">{title}</h2>
        <p id="restart-warn-msg" className="restart-msg">{message}</p>
        <p>The app pauses for about a minute and comes back by itself. You'll stay signed in.
          Save anything you're typing now: this page reloads when the app is back.</p>
        <p className="restart-warn-teaser">✨ {RESTART_TEASER}</p>
        <button ref={ok} className="restart-warn-ok" onClick={() => setFolded(true)}>OK</button>
      </div>
    </div>
  );
}

// The full-screen page while the server is away: the time it should be
// back, the operator's words, and a short read for the minute it takes.
function RestartPage({ deadline, head, body, now, fact }: {
  deadline: string; head: string; body: string[]; now: number; fact: RestartFact | null;
}) {
  const gone = (now - new Date(deadline).getTime()) / 1000;
  const left = RESTART_EXPECTED_S - gone;
  const waiting = left <= 0;
  const paras = body.length ? body : ["Routine maintenance. It should take about a minute."];
  return (
    <div className="restart" role="status" aria-live="polite">
      <div className="restart-top">
        <div className="restart-brand">
          <svg width="26" height="26" viewBox="0 0 100 100" aria-hidden="true">
            <path d="M39.7 78.2 A30 30 0 1 1 60.3 78.2" fill="none"
                  stroke="var(--blue)" strokeWidth="11" strokeLinecap="round" />
          </svg>Oikonome</div>
        <div className="restart-pill">
          <span className="restart-dot" />
          <span>{backInLabel(left)}</span></div>
      </div>
      <div className={"restart-prog" + (waiting ? " wait" : "")}>
        <i style={waiting ? undefined
                  : { width: `${Math.min(100, Math.max(0, 100 * gone / RESTART_EXPECTED_S))}%` }} /></div>
      <p className="restart-note">This page refreshes by itself. No need to reload.</p>
      <div className="restart-main">
        {head && <div className="restart-eyebrow">{head}</div>}
        <h1>We'll be right back.</h1>
        {paras.map((t, i) => <p key={i} className="restart-msg">{t}</p>)}
        {fact && <><hr />
        <div className="restart-fact">
          <div className="restart-tag">While you wait · {fact.tag}</div>
          <h2>{fact.title}</h2>
          <p>{fact.body}</p>
        </div></>}
      </div>
    </div>
  );
}
