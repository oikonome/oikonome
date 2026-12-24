// Today — what is left to spend today, first; one sentence on how the
// month is going; the one next thing to do; the rest a tap away
// (specs/today-layout.md). Read-only mirror of the web Today page; every
// number and sentence is server-composed.
import AsyncStorage from "@react-native-async-storage/async-storage";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter, useScrollToTop } from "expo-router";
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { Alert as RNAlert, Pressable, ScrollView, StyleSheet, Text,
         View } from "react-native";
import PullRefresh from "../../components/pull-refresh";

import { ledgerRoute } from "../../components/money-map";
import { FailedLine, StaleLine } from "../../components/loaded";
import { cashAskOf, cashCardShown,
         sevColor } from "../../components/today-cards";
import { HelpLink, Meter } from "../../components/ui";
import { checklistLeft, checklistOpen } from "../../components/wizard-logic";
import { consumeLaunch, launchSettled } from "../../lib/launch";
import { errText, type TodayFull } from "../../lib/api";
import { patchQueries, patchQuery, useQueuedSettingsSave } from "../../lib/cache";
import { shiftYmd, ymd } from "../../lib/dates";
import { noCheckingLinked, pendingRecoveryLine, resolveFace,
         LEFT_TODAY_COVERS, noPlanYet, PLAN_NOT_SET_UP, PLANNER_SCREEN,
         SET_BUDGET_LINE, STARTING_BUDGET_ACCEPT, STARTING_BUDGET_REVIEW,
         startingBudgetLine,
         nextThingMore, todayBlocks, todayDetailRows, todayNextThing,
         tightMonthLine, todayScreenHref, type TodayBlock, verdictShown }
  from "../../lib/pure";
import { useRefetchWhenShown } from "../../lib/focus";

const TODAY_KEY = ["today"];
import { useSession } from "../../lib/session";
import { hasLeftWizard } from "../../lib/storage";
import { heroLabel } from "../../lib/verdict";
import { useDemo, useOwner, useViewer } from "../../lib/viewer";
import { C, mmddyy, money } from "../../lib/theme";

// where a demo instance keeps the hero face, since it cannot keep it on
// the account (mirrors the web's oiko-today-face)
const FACE_KEY = "oikonome.todayFace";
// the sentence wears the verdict's colour (todayview.headline's tone)
const TONE = { over: C.bad, under: C.good, on: C.good } as const;


export default function Today() {
  const { client } = useSession();
  // the household's default tab, applied ONCE per app launch: Today is
  // the navigator's home, so the first mount of this screen is the moment
  // the app "opens" — a later tap on the Today tab really means Today
  const router0 = useRouter();
  // subscribed to the one field it reads: a settings refetch elsewhere
  // must not repaint the whole Today screen
  const homeQ = useQuery({ queryKey: ["settings"],
    queryFn: () => client!.settingsFull(), enabled: !!client,
    select: (v) => ({ home_mobile: v.home_mobile as string | undefined }) });
  useEffect(() => {
    if (!homeQ.isSuccess) return;
    // wait for the root layout to look for a launching notification
    // tap — the tap owns the launch, and it is only known after the
    // first render
    let live = true;
    launchSettled().then(() => {
      if (!live || !consumeLaunch()) return;
      const h = homeQ.data?.home_mobile;
      if (h && ["transactions", "bills", "accounts", "more"].includes(h))
        router0.replace(`/${h}` as never);
    });
    return () => { live = false; };
  }, [homeQ.isSuccess, homeQ.data?.home_mobile, router0]);
  const router = useRouter();
  const viewer = useViewer();
  const owner = useOwner();
  const demo = useDemo();
  const qc = useQueryClient();
  // two face taps a moment apart commit in the order they were made
  const saveQueued = useQueuedSettingsSave(qc, client);
  // back-nav: null = live today; a date = the report card for that day
  const [viewDate, setViewDate] = useState<string | null>(null);
  const q = useQuery({
    queryKey: viewDate ? ["today", viewDate] : ["today"],
    queryFn: () => client!.todayFull(viewDate ?? undefined),
    enabled: !!client,
    placeholderData: (prev) => prev,
  });
  useRefetchWhenShown(q, TODAY_KEY);
  // the home-screen widget shows this hero's simple face; when the live
  // Today payload settles and a widget is placed, refresh it so opening
  // the app never leaves the launcher showing an older verdict. The
  // refresh costs the server a second Today computation, so it is skipped
  // when no widget is placed and spaced out when that cannot be known.
  useEffect(() => {
    if (!client || viewDate || !q.data || q.isFetching) return;
    const stamp = JSON.stringify(q.data);
    import("../../lib/glance").then(({ refreshWidgetIfPlaced }) =>
      refreshWidgetIfPlaced(client, stamp)).catch(() => {});
  }, [client, viewDate, q.data, q.isFetching]);
  const ob = useQuery({
    queryKey: ["onboarding"],
    queryFn: () => client!.onboarding(),
    enabled: !!client,
    staleTime: 5 * 60_000,
  });

  const d = q.data;
  // the month on view, for the ledger a label opens (web: Today.tsx tileTo)
  // asOf: the day on view — a past day's tiles are that day's figures, so
  // the rows a label opens stop on that day too
  const period = d ? { y: Number(String(d.date).slice(0, 4)), m: Number(String(d.date).slice(5, 7)),
                       asOf: String(d.date).slice(0, 10) }
                   : { y: new Date().getFullYear(), m: new Date().getMonth() + 1 };
  // The tiles are plan buckets, so the link names the bucket, not a
  // category: the Food allowance also counts store rows overridden to
  // food, a carve-out is a plan label no transaction carries, and
  // "Everything else" is the leftover. The server answers a bucket with
  // exactly the rows its number counted.
  // the one-number month (budget.one_number_month): the hero prints the
  // server's two sentences and no category tile; null by category and
  // from an older server (web: Today.tsx `one`)
  const one = d?.one_number ?? null;
  const tileTo = (label: string) =>
    `bucket=${encodeURIComponent(
       label === "Food" ? "food"
       // in a one-number month "Everything else" is the whole pool
       : label === "Everything else" ? (one ? "variable" : "other")
       : label)
     }&y=${period.y}&m=${period.m}${
       "asOf" in period ? `&as_of=${period.asOf}` : ""}`;
  // re-tapping the active tab scrolls back to the top
  const topRef = useRef<ScrollView>(null);
  useScrollToTop(topRef);
  // hero face override while the settings write lands — the server's
  // today_view is the durable value the web follows too; the daily
  // email's face is its own setting (email_schedule.daily.summary)
  const [faceOverride, setFaceOverride] =
    useState<"summary" | "detail" | null>(null);
  // A demo refuses every settings write (shared printed login), so the
  // face is kept per-device there instead of snapping back on a 403 —
  // and it PERSISTS, the way the web's localStorage copy does: the choice
  // surviving on one client and evaporating on the other is exactly the
  // kind of drift the web/mobile parity rule exists to stop.
  const [perDevice, setPerDevice] =
    useState<"summary" | "detail" | null>(null);
  useEffect(() => {
    if (!demo) return;
    AsyncStorage.getItem(FACE_KEY)
      .then((v) => setPerDevice(v === "detail" || v === "summary" ? v : null))
      .catch(() => { /* no storage — the choice lasts the session */ });
  }, [demo]);
  // a cached payload from an older server/app has no `simple` — render
  // the detail rows it does carry rather than read into undefined.
  // The stored face is the owner's own per-device choice, so a viewer
  // still sees the household's saved one (the web reads it back the same
  // way, and hides the toggle from viewers on both clients).
  const adv = resolveFace({ override: faceOverride, perDevice,
                            saved: d?.today_view, demo, viewer }) === "detail"
    || (!!d && !d.simple);
  // the hero's month figure (web: Today.tsx heroBudget/remaining)
  const heroBudget = d ? d.variable_budget_paced ?? d.variable_budget : 0;
  // what is left of it is the server's alone (month_remaining_paced); an
  // older server sends none and the line is left out
  const heroRemaining = d?.month_remaining_paced;
  const setFace = (f: "summary" | "detail") => {
    setFaceOverride(f);                       // instant; the write follows
    if (demo) {
      setPerDevice(f);
      AsyncStorage.setItem(FACE_KEY, f).catch(() => { /* best effort */ });
      return;
    }
    if (!client) return;
    // the reply seeds ["settings"]; the cached Today learns the face it
    // just wrote instead of refetching the heaviest payload to hear it
    saveQueued({ today_view: f })
      .then(() => patchQuery<TodayFull>(qc, ["today"], { today_view: f }))
      .catch((e) => {
        // failed write ≠ new truth — and a silent snap-back reads as a
        // dead tap, so say what happened (the web toasts it)
        setFaceOverride(null);
        RNAlert.alert("Couldn't save the view", errText(e));
      });
  };
  const [whyOpen, setWhyOpen] = useState(false);
  // top-pane meters are DAY-scoped, the same rule as the web: today's
  // spend against today's allowance — the month gauges live in the
  // Monthly budget card. Totalled across buckets for the simple face.
  // the day bar is the server's (todayview.simple_day_meter), the same
  // bar the web and the email draw
  const daySpent = d?.day_meter?.spent ?? 0;
  const dayAllow = d?.day_meter?.allow ?? 0;
  const dayFrac = (spent: number, allow: number) =>
    allow > 0 ? Math.min(1, spent / allow) : spent > 0.005 ? 1 : 0;
  const shiftDay = (dir: -1 | 1) => {
    if (!d) return;
    // local-date math throughout — a UTC round trip here makes ‹ skip a
    // day east of Greenwich and › stick on the current view
    const next = shiftYmd(d.date, dir);
    const today = d.real_today ?? ymd(new Date());
    if (next >= today) setViewDate(null);
    else if (!d.min_date || next >= d.min_date) setViewDate(next);
  };
  // setup incomplete → the setup row. OWNER only — the wizard
  // connects banks and configures the household, so a member's button
  // would lead to a page that turns them away (web: useSetupPending)
  const setupOpen = owner && ob.data && checklistOpen(ob.data);
  // no budget saved yet (and the setup state has answered so): the hero
  // and the Monthly budget bars have no plan to report on
  const noPlan = noPlanYet(ob.data, !!d?.one_number);

  // A new account lands IN the guided setup, not on an empty dashboard —
  // the web's rule (App.tsx: wantsWizard). Signup and login both end up
  // here, so without this the wizard is reachable only by hunting through
  // More. Gated on `ob.data` so nothing redirects before onboarding state
  // loads, and on the per-tenant "left on purpose" flag so the wizard's
  // own exits are not bounced straight back in.
  // The flag is keyed by TENANT, as the web keys it — keyed by server
  // URL it would outlive the account: a household that left the wizard,
  // erased itself and signed up again on the same phone would land on
  // Home with no Setup, while a fresh install and the web offer it.
  // Nothing is read until the tenant id is known.
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
                        enabled: !!client, staleTime: 5 * 60_000,
                        select: (m) => m.tenant_id });
  const tenantId = me.data;
  // a two-factor recovery pending on this account: the push that announced
  // it carries no text, so Home says it too and links to the cancel card
  const recoveryQ = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
                               enabled: !!client, staleTime: 5 * 60_000,
                               select: (m) => m.factor_reset_pending });
  const recovery = pendingRecoveryLine(recoveryQ.data, mmddyy);
  const [leftWiz, setLeftWiz] = useState<boolean | null>(null);
  useEffect(() => {
    if (!tenantId) return;
    let live = true;
    hasLeftWizard(tenantId).then((v) => { if (live) setLeftWiz(v); });
    return () => { live = false; };
  }, [tenantId]);
  // The redirect is the OWNER's alone, as on the web: the wizard connects
  // banks and configures the instance, so a member sent there would land
  // on a page that only tells them to ask someone else.
  const wantsWizard = owner && !!setupOpen && !ob.data?.wizard_done
    && leftWiz === false;
  // once per mount: every onboarding refetch that flips this false→true
  // (a step marked done invalidates it) would otherwise REPLACE the
  // wizard route again, remounting the wizard mid-run and dropping it
  // back to step 1
  const sentToWizard = useRef(false);
  useEffect(() => {
    if (wantsWizard && !sentToWizard.current) {
      sentToWizard.current = true;
      router.replace("/welcome" as never);
    }
  }, [wantsWizard, router]);

  // ---- cash: quiet until it matters — the web hero's three states,
  // same math (autopay-statement is the realistic trajectory) ----
  // no checking account: cash ahead is unknown, not $0 — the forecast's
  // walk starts from nothing, so it is not shown and no alarm is drawn
  // from it (the web's rule, and the email's)
  const noChecking = !!d && noCheckingLinked(d.runway);
  const fc = noChecking ? null : d?.forecast ?? null;
  const p0 = fc?.pace_stmt ?? null;
  // the notice the server decided (todayview: state, the dollar it
  // quotes, the date it runs to) — the web's and the email's
  const note = noChecking ? null : (d?.cash_notice ?? null);

  // ---- the one next thing (pure.todayNextThing): any alert, then the
  // cash ask, then setup — one row under the number, never a card over it
  const cashAsk = d ? cashAskOf(d) : null;
  const next = d ? todayNextThing({
    isToday: d.is_today, alerts: d.alerts ?? [], cashAsk,
    setup: setupOpen ? { wizardDone: !!ob.data!.wizard_done,
                         left: checklistLeft(ob.data) ?? 0 } : null,
  }) : null;
  // a budget the app guessed says so under the sentence (the server's
  // budget_origin and words); "Looks right" keeps it as the household's
  const starting = startingBudgetLine(d, { viewer, demo });
  const acceptStarting = () => {
    if (!client) return;
    client.budgetStartingAccept()
      // the line with the two links goes at once; the words the server
      // derives from the budget's origin (the sentence and its colour,
      // the Month lens, the Budget screen) are fetched again — the
      // widget follows the refetched day (refreshWidgetIfPlaced) — or
      // they keep saying "Starting budget" until the next refetch
      .then((r) => {
        patchQueries<TodayFull>(qc, ["today"], (old) => ({
          ...old, budget_origin: r.budget_origin, starting_budget: null }));
        qc.invalidateQueries({ queryKey: ["today"] });
        qc.invalidateQueries({ queryKey: ["lens"] });
        qc.invalidateQueries({ queryKey: ["onboarding"] });
      })
      .catch((e) => RNAlert.alert("Couldn't save that", errText(e)));
  };
  // the past day on view rides along to the screens Detail opens
  const dayOnView = d && !d.is_today ? String(d.date).slice(0, 10) : null;
  // the usual card payments' low point, the figure the Cash timeline
  // card shows first (older-server path: stands in for `scenarios`)
  const scens = fc && fc.scenarios !== undefined ? (fc.scenarios ?? []) : null;
  const low = scens
    ? scens.find((x) => x.key === "usual") ?? scens[0] ?? null : p0;
  const detailRows = d ? todayDetailRows({
    isToday: d.is_today, noPlan, date: dayOnView,
    // a viewer cannot add a goal, so is not invited to
    mayEdit: !viewer,
    goals: d.savings_goals ?? [],
    budget: { remaining: heroRemaining,
              // a one-number month is told in its own sentence
              // (older-server path: stands in for `month_words`)
              monthWords: one ? null
                : d.month_words ?? (heroRemaining == null ? null
                : (heroRemaining < 0
                    ? `over the ${money(heroBudget, false)}`
                    : `of ${money(heroBudget, false)} left`)
                  + ` · ${d.days_left} day${d.days_left === 1 ? "" : "s"}`),
              // with no income its "sentence" is an ask, not a figure
              oneHeadline: one && one.state !== "no_income"
                ? one.headline || null : null },
    cash: { shown: cashCardShown(d),
            balanceUnreliable: !!d.runway?.balance_unreliable, noChecking,
            low: low ? { min: low.min, min_date: low.min_date } : null,
            // the card's own recent window (today-cards.CashCard)
            recentFrom: d.yesterday ?? shiftYmd(String(d.date).slice(0, 10), -1) },
  }, (n) => money(n, false), mmddyy) : [];
  const mmdd = mmddyy;
  const blocks = d ? todayBlocks({
    isToday: d.is_today, recovery: !!recovery,
    face: adv ? "detail" : "summary", oneNumber: !!one, noPlan,
    headline: !!d.headline, nextThing: !!next,
    goalsRow: detailRows.some((r) => r.key === "goals"),
    cashRow: detailRows.some((r) => r.key === "cash"),
  }, { owner, viewer }) : [];
  // the cash sentence when it is a statement; an ask is the next-thing row
  const cashLine = !d || cashAsk ? null
    : note?.state && note.text
      ? { text: note.text, color: note.state === "critical" ? C.bad : C.warn }
    : d.cash_band ? { text: d.cash_band.text, color: C.mut } : null;
  const hasSupporting = !!d && ((!one && d.is_today)
    || (d.bill_cards ?? []).length > 0 || !!d.variable_scale || !!cashLine
    || (d.why_chips ?? []).length > 0);

  const detailRow = (key: "goals" | "budget" | "cash") => {
    const r = detailRows.find((x) => x.key === key);
    if (!r) return null;
    return (
      <Pressable accessibilityRole="link" style={s.linkRow}
                 onPress={() => router.push(r.to as never)}>
        <Text style={{ color: C.text, fontSize: 14, fontWeight: "600" }}>
          {r.title}</Text>
        <Text numberOfLines={2}
              style={{ color: C.mut, fontSize: 13, flex: 1 }}>
          {r.detail ? `— ${r.detail}` : ""}</Text>
        <Text style={{ color: C.accent, fontSize: 16 }}>›</Text>
      </Pressable>
    );
  };

  // the hero's own lines, drawn inside its card in the order
  // todayBlocks gives them
  const heroPart: Partial<Record<TodayBlock, () => ReactNode>> = d ? {
    label: () => (
      <View style={{ flexDirection: "row", alignItems: "center" }}>
        {/* the server's label verbatim; a one-number month's figure says
            what it is, so its label is empty and the row carries only
            the day arrows (older-server path: stands in for `left_label`) */}
        <Text style={[s.starLbl, { flex: 1, marginTop: 0 }]}>
          {one ? "" : d.left_label ?? "Left to spend today"}</Text>
        {/* day back-nav — any past day is a final report card;
            dimmed at the ledger floor like the web's disabled ‹ */}
        {(() => {
          const atFloor = !!d.min_date && d.date <= d.min_date;
          return (
            <Text style={{ color: C.mut, fontSize: 20,
                           paddingHorizontal: 8,
                           opacity: atFloor ? 0.3 : 1 }}
                  accessibilityRole="button" accessibilityLabel="Previous day"
                  onPress={atFloor ? undefined : () => shiftDay(-1)}>
              ‹
            </Text>
          );
        })()}
        {!d.is_today && (
          <Text style={{ color: C.accent, fontSize: 20,
                         paddingHorizontal: 8 }}
                accessibilityRole="button" accessibilityLabel="Next day"
                onPress={() => shiftDay(1)}>
            ›
          </Text>
        )}
      </View>
    ),
    number: () => one ? (
      // ONE NUMBER: what a day may spend for the days left, in the
      // server's words — the web's figure, the email's line
      one.day_line ? (
        <Text style={[s.tileBig, { fontSize: 22 }]}>{one.day_line}</Text>
      ) : null
    ) : d.simple ? (
      // the one total, on both faces: what is still spendable today
      // across every budget (d.simple, the web's and the email's)
      <Text style={[s.tileBig, { fontSize: 40 }]}>
        {money(d.simple.left_today, false)}
      </Text>
    ) : null,
    sentence: () => (<>
      {/* how the month is going, the server's one sentence
          (todayview.headline): its colour is the verdict's, and it opens
          Monthly budget for the day on view, where that month's plan and
          money map are */}
      <Text style={{ color: d.verdict_tone === "neutral" ? C.text
                       : TONE[d.headline!.tone] ?? C.text, fontSize: 15,
                     fontWeight: "600", lineHeight: 21 }}
            accessibilityRole="link"
            accessibilityLabel={one
              ? `${d.verdict_label ?? heroLabel(d.verdict)}. ${d.headline!.text}`
              : d.headline!.text}
            onPress={() => router.push(
              todayScreenHref("budget", dayOnView) as never)}>
        {d.headline!.text}
      </Text>
      {/* directly under it: a budget nobody chose is called a guess,
          with the two things to do about it (the web's line) */}
      {starting && (
        <View style={{ marginTop: 4 }}>
          <Text style={s.mut}>{starting.text}</Text>
          {starting.links && (
            <View style={{ flexDirection: "row", alignItems: "center",
                           gap: 14, marginTop: 2 }}>
              <Text accessibilityRole="link"
                    style={{ color: C.accent, fontSize: 14,
                             fontWeight: "600", paddingVertical: 8 }}
                    onPress={() => router.push(PLANNER_SCREEN as never)}>
                {STARTING_BUDGET_REVIEW} ›</Text>
              <Text accessibilityRole="button"
                    style={{ color: C.accent, fontSize: 14,
                             fontWeight: "600", paddingVertical: 8 }}
                    onPress={acceptStarting}>
                {STARTING_BUDGET_ACCEPT}</Text>
            </View>
          )}
        </View>
      )}
    </>),
    // older-server path: stands in for `headline` — the verdict word, the
    // pace line and the month line, as they read before the sentence
    "old-lines": () => {
      // the words and their colour from one source (pure.verdictShown),
      // as the web's old lines draw them
      const shown = verdictShown(d, heroLabel(d.verdict));
      const oldLines = {
        label: shown.label,
        color: shown.tone === "over" ? C.bad
          : shown.tone === "neutral" ? C.mut : C.good,
      };
      return (
      <>
        {/* no income to start from: no verdict to give */}
        {one?.state === "no_income" ? null : (
          <Text style={[s.verdict, { color: oldLines.color }]}>
            {oldLines.label}
          </Text>)}
        {d.pace_line ? (
          <Text style={{ color: oldLines.color,
                         fontSize: 14, fontWeight: "600" }}>
            {d.pace_line}
          </Text>
        ) : null}
        {heroRemaining != null && !one && (
        <Text style={s.mut} accessibilityRole="link"
              onPress={() => router.push("/budget" as never)}>
          <Text style={heroRemaining < 0
                         ? { color: C.bad } : undefined}>
            {money(Math.abs(heroRemaining), false)}
          </Text>
          {d.month_words != null
            ? ` ${d.month_words}`
            // older-server path: stands in for `month_words`
            : (heroRemaining < 0
                ? ` over the ${money(heroBudget, false)}`
                : ` of ${money(heroBudget, false)} left`)
              + ` · ${d.days_left} day${d.days_left === 1 ? "" : "s"}`}
          {" ›"}
        </Text>)}
      </>
      );
    },
  } : {};
  const HERO_PARTS: TodayBlock[] = ["label", "number", "sentence", "old-lines"];

  // every block of the page; todayBlocks decides which are drawn and in
  // what order
  const draw: Partial<Record<TodayBlock, () => ReactNode>> = d ? {
    recovery: () => (
      <Pressable style={s.card} accessibilityRole="link"
                 onPress={() => router.push("/security" as never)}>
        <Text style={{ color: C.warn, fontSize: 13 }}>{recovery} ›</Text>
      </Pressable>
    ),
    // past-day banner — cash forecast and alerts describe NOW, so the
    // server omits them for a past date
    "past-day": () => (
      <View style={[s.alert, { borderColor: C.accent }]}>
        <Text style={{ color: C.mut, fontSize: 13, flex: 1 }}>
          Viewing a past day — {mmdd(d.date)}. Cash forecast and
          alerts are hidden (they describe now, not this day).
        </Text>
        <Text style={{ color: C.accent, fontSize: 13,
                       fontWeight: "700" }}
              onPress={() => setViewDate(null)}>
          ‹ today
        </Text>
      </View>
    ),
    // no budget saved: with no plan the engine still produces a
    // consistent "$0 of $0 left · $0 to spend today", which is
    // arithmetic, not news. Whoever runs setup gets one line straight
    // to the planner, where a budget is set …
    "set-budget": () => (
      <Pressable accessibilityRole="link" style={s.linkRow}
                 onPress={() => router.push(PLANNER_SCREEN as never)}>
        <Text style={{ color: C.text, fontSize: 14, fontWeight: "600",
                       flex: 1 }}>
          {SET_BUDGET_LINE}</Text>
        <Text style={{ color: C.accent, fontSize: 16 }}>›</Text>
      </Pressable>
    ),
    // … and someone who cannot is told why the page has no numbers,
    // instead of being left with a blank one
    "no-plan": () => tenantId ? (
      <View style={s.card}>
        <Text style={s.mut}>{PLAN_NOT_SET_UP}</Text>
      </View>
    ) : null,
    // THE hero: the label, the number, the one sentence — nothing else
    // shares the first screen with them
    label: () => (
      <View style={s.card}>
        {blocks.filter((b) => HERO_PARTS.includes(b)).map((b) => (
          <Fragment key={b}>{heroPart[b]?.()}</Fragment>))}
        {one && (
          // a one-number month's own second line, and the doors behind
          // its total
          <View>
            {one.note ? (
              <Text style={[s.mut, { marginTop: 4 }]}>
                {one.note}
                {one.state === "no_income" ? (
                  <Text style={{ color: C.accent }}
                        onPress={() => router.push("/bills" as never)}>
                    {"  Bills & Income ›"}</Text>) : null}
              </Text>) : null}
            <Text style={[s.mut, { fontSize: 12, marginTop: 6 }]}>
              <Text style={{ color: C.accent }} accessibilityRole="link"
                    onPress={() => router.push(
                      ledgerRoute(tileTo("Everything else")) as never)}>
                what it was spent on ›</Text>
              {"  ·  "}
              <Text style={{ color: C.accent }} accessibilityRole="link"
                    onPress={() => router.push("/budget" as never)}>
                budget ›</Text>
            </Text>
          </View>
        )}
      </View>
    ),
    // the one next thing, as ONE row: what it is and, when more wait,
    // a single count of the rest — opening where it is dealt with
    "next-thing": () => next ? (
      <Pressable accessibilityRole="link"
                 onPress={() => router.push(next.to as never)}
                 style={[s.needsRow,
                         { borderLeftColor: sevColor(next.severity) }]}>
        {next.lead ? (
          <Text style={{ color: C.text, fontSize: 13, fontWeight: "700",
                         flexShrink: 1 }}>
            {next.lead}
          </Text>) : null}
        {/* two lines: one cut the amount and the ask off the end */}
        <Text numberOfLines={2}
              style={{ color: C.mut, fontSize: 13, flex: 1 }}>
          {next.text}
        </Text>
        {next.more > 0 ? (
          <Text style={{ color: C.mut, fontSize: 13 }}>
            {nextThingMore(next.more)}</Text>) : null}
        <Text style={{ color: C.accent, fontSize: 16 }}>›</Text>
      </Pressable>
    ) : null,
    // SUMMARY: a DAY meter (no pace tick — the day is the unit) and a
    // chip per budget — strings composed by the server (d.simple),
    // identical on web + email
    meter: () => (
      <View style={s.card}>
        <Meter big frac={dayFrac(daySpent, dayAllow)}
               tone={daySpent > dayAllow + 0.5 ? "bad" : undefined} />
        <View style={{ flexDirection: "row", flexWrap: "wrap",
                       gap: 6, marginTop: 8 }}>
          {d.simple.chips.map((c) => (
            <Text key={c.text}
                  style={{ color: c.tone === "neg" ? C.bad : C.text,
                           backgroundColor: C.hover,
                           borderColor: C.border, borderWidth: 1,
                           borderRadius: 999, overflow: "hidden",
                           paddingHorizontal: 10,
                           paddingVertical: 2, fontSize: 12 }}>
              {c.text}
            </Text>
          ))}
        </View>
        {d.sweep_line ? (
          <Text style={[s.mut, { fontSize: 12, marginTop: 6 }]}>
            {d.sweep_line}
          </Text>
        ) : null}
      </View>
    ),
    // DETAIL: under the total, a row a budget
    "bucket-rows": () => (
      <View style={s.card}>
        {/* the web's fixed pair, in its order — never key iteration,
            which follows payload key order and can leak engine keys.
            Map-style ROWS, not tiles — full-width bars, one idiom
            with the money map card */}
        {[
          ["Food", d.allow.food] as const,
          ["Everything else", d.allow.other] as const,
          ...(d.allow_kids ?? []).map((k) => [k.name, k] as const),
        ].filter(([, a]) => a && !(a as { empty?: boolean }).empty)
         .map(([name, a]) => {
          const overT = a.left_today < -0.5;
          // nothing to hand out and nothing spent (server-decided):
          // ONE line, as on the web and in the email
          if (a.zero_day && !overT) return (
            <Text key={name} style={{ marginTop: 10, color: C.mut,
                                      fontSize: 12, lineHeight: 18 }}>
              <Text style={{ color: C.text, fontWeight: "700",
                             fontSize: 13 }}
                    onPress={() => router.push(ledgerRoute(tileTo(name)) as never)}>
                {a.title ?? name}</Text>
              {" $0 today"}
              {a.daily_note ? (<>
                {" · "}
                <Text style={{ color: a.rate < a.plan ? C.bad : C.good }}>
                  {a.daily_note}</Text>
              </>) : null}
              {a.recover_note ? ` · ${a.recover_note}` : ""}
            </Text>
          );
          return (
            <View key={name} style={{ marginTop: 10 }}>
              {/* one line a budget — its name, what is left today —
                  and its bar under it, so every budget fits one
                  screen. The label opens the rows behind the number:
                  the category's ledger for the month on view */}
              <View style={{ flexDirection: "row", alignItems: "center",
                             justifyContent: "space-between", gap: 8 }}>
                <Pressable accessibilityRole="button"
                           onPress={() => router.push(ledgerRoute(tileTo(name)) as never)}
                           style={[s.lblPress, { flexShrink: 1 }]}>
                  {({ pressed }) => (
                    <Text style={[s.h2, pressed && { color: C.accent }]}>{a.title ?? name}</Text>)}
                </Pressable>
                <Text style={{ color: overT ? C.bad : C.text,
                               fontSize: 17, fontWeight: "800",
                               fontVariant: ["tabular-nums"] }}
                      accessibilityLabel={overT
                        ? `over today by ${money(-a.left_today, false)}`
                        : `${money(a.left_dollars
                            ?? Math.max(0, a.left_today), false)} left of ${
                            money(a.today_allowance_dollars
                              ?? a.today_allowance, false)} today`}>
                  {/* the server's whole dollars (floored once, the
                      figure the recovery sentence and the SMS say);
                      an older server sends only the cents */}
                  {overT ? `over by ${money(-a.left_today, false)}`
                    : money(a.left_dollars
                        ?? Math.max(0, a.left_today), false)}
                </Text>
              </View>
              {/* the line under the figure — the server's words, as
                  on the web at every width and in the email */}
              {a.day_line ? (
                <Text style={{ color: overT ? C.bad : C.mut,
                               fontSize: 11 }}>
                  {a.day_line}
                </Text>
              ) : null}
              <Meter frac={dayFrac(a.spent_today, a.today_allowance)}
                     tone={overT ? "bad" : undefined} />
              {a.daily_note ? (
                <Text style={{ color: a.rate < a.plan ? C.bad : C.good,
                               fontSize: 11 }}>
                  {a.daily_note}
                </Text>
              ) : null}
              {/* how many no-spend days bring the reduced daily
                  back — the web's line under the note */}
              {a.recover_note ? (
                <Text style={{ color: C.mut, fontSize: 11 }}>
                  {a.recover_note}
                </Text>
              ) : null}
            </View>
          );
        })}
      </View>
    ),
    // the face toggle scopes the WHOLE page, the same rule as the web:
    // summary = the number, its sentence and the day's meter; detail
    // adds the per-budget rows and the doors to goals, the month's
    // budget and the cash timeline. A preference, not information, so
    // it sits below the first screenful. Remembered server-side — web
    // follows the same choice — except on a demo, which refuses
    // settings writes, where it is remembered per device; the daily
    // email's face is set separately in notification settings. Hidden
    // from a viewer, like the web: the save goes through
    // /api/settings, which 403s them.
    "view-toggle": () => (
      <View style={{ flexDirection: "row", justifyContent: "flex-end",
                     alignItems: "center", gap: 8,
                     marginHorizontal: 12, marginTop: 10 }}>
        <Text style={{ color: C.mut, fontSize: 12.5 }}>View</Text>
        <View style={{ flexDirection: "row", borderColor: C.border,
                       borderWidth: 1, borderRadius: 999,
                       overflow: "hidden" }}>
          {(["summary", "detail"] as const).map((f) => {
            const on = (adv ? "detail" : "summary") === f;
            return (
              <Text key={f}
                    onPress={() => setFace(f)}
                    style={{ paddingHorizontal: 14, paddingVertical: 5,
                             fontSize: 12.5,
                             backgroundColor: on ? C.hover : undefined,
                             color: on ? C.text : C.mut,
                             fontWeight: on ? "600" : "400" }}>
                {f === "summary" ? "Summary" : "Detail"}
              </Text>
            );
          })}
        </View>
      </View>
    ),
    // what stands behind the number: what it covers, pinned bills, the
    // auto-scale note, the cash sentence, what is driving an overrun
    supporting: () => hasSupporting ? (
      <View style={s.card}>
        {/* what the number covers, once, in plain words — the guide
            behind the "?" at the foot of the page has the rest */}
        {!one && d.is_today && (
          <Text style={[s.mut, { fontSize: 12 }]}>
            {LEFT_TODAY_COVERS}
          </Text>
        )}
        {/* pinned bills sit with the lines behind the number — the
            web's anatomy: they answer the same "what's left" question */}
        {(d.bill_cards ?? []).length > 0 && (
          <>
            <Text style={s.starLbl}>Pinned bills</Text>
            {d.bill_cards.map((b) => (
              <View key={b.label} style={{ gap: 2, marginTop: 6 }}>
                {/* number under the label, left — the pane's one
                    anatomy */}
                {/* the label opens the bill's history */}
                <Pressable accessibilityRole="button"
                           onPress={() => router.push({ pathname: "/bill-history",
                                                        params: { payee: b.label } } as never)}
                           style={s.lblPress}>
                  {({ pressed }) => (
                    <Text style={[s.h2, pressed && { color: C.accent }]}>{b.label}</Text>)}
                </Pressable>
                <Text style={[s.tileBig,
                              { color: b.over ? C.bad : C.text }]}>
                  {money(b.left, false)}
                </Text>
                <Text style={s.mut}>
                  {b.kind === "envelope" ? "left · " : "to go · "}{b.sub}
                </Text>
                <Meter big frac={b.frac} pace={b.pace_frac}
                       tone={b.over ? "bad" : undefined} />
                {b.status ? (
                  <Text style={{ color: b.status_tone === "neg" ? C.bad
                                   : b.status_tone === "pos" ? C.good
                                   : b.status_tone === "warn" ? C.warn
                                   : C.mut, fontSize: 12 }}>
                    {b.status}
                  </Text>
                ) : null}
              </View>
            ))}
          </>
        )}

        {d.variable_scale && (
          <Text style={{ color: C.warn, fontSize: 12, marginTop: 6 }}>
            {tightMonthLine(d.variable_scale,
              `Variable budgets auto-scaled from ${money(d.variable_scale.static_total, false)} to fit this month's bills.`)}
          </Text>
        )}
        {cashLine ? (
          // the sentence is the server's (todayview.cash_sentence, or
          // the quiet heavier-month line), the web's and the email's
          <Text style={[s.watch, { color: cashLine.color }]}>
            {`● ${cashLine.text}`}
          </Text>
        ) : null}
        {(d.why_chips ?? []).length > 0 && (
          <View style={{ marginTop: 8, gap: 4 }}>
            <View style={{ flexDirection: "row", flexWrap: "wrap",
                           gap: 6, alignItems: "center" }}>
              <Text style={s.mut}>Biggest spends:</Text>
              {d.why_chips!.map((c) => (
                <View key={c.payee} style={s.chip}>
                  <Text style={{ color: C.text, fontSize: 12 }}
                        numberOfLines={1}>
                    {c.payee}{" "}
                    <Text style={{ color: C.bad, fontWeight: "700" }}>
                      {money(c.amount, false)}
                    </Text>
                    {c.count > 1 ? (
                      <Text style={{ color: C.mut }}> {c.count}×</Text>
                    ) : null}
                  </Text>
                </View>
              ))}
            </View>
            {d.why && d.why.entries.length > 0 && (
              <>
                <Text style={{ color: C.accent, fontSize: 12 }}
                      onPress={() => setWhyOpen((x) => !x)}>
                  by category {whyOpen ? "▾" : "▸"}
                </Text>
                {whyOpen && d.why.entries.map((e) => (
                  <Text key={e.name} style={{ fontSize: 13,
                                              lineHeight: 19 }}>
                    {/* the line's bucket is a tile's bucket: same door */}
                    <Text style={{ color: C.text, fontWeight: "700" }}
                          onPress={() => router.push(
                            ledgerRoute(tileTo(e.name)) as never)}>
                      {e.title ?? e.name}{" "}
                    </Text>
                    <Text style={{ color: e.tone === "over" ? C.bad
                                     : e.tone === "under" ? C.good
                                     : C.mut }}>
                      {e.text}
                    </Text>
                  </Text>
                ))}
                {whyOpen && d.why.recovery ? (
                  <Text style={{ color: C.warn, fontSize: 13,
                                 lineHeight: 19 }}>
                    {d.why.recovery}
                  </Text>
                ) : null}
              </>
            )}
          </View>
        )}
      </View>
    ) : null,
    "goals-row": () => detailRow("goals"),
    "budget-row": () => detailRow("budget"),
    "cash-row": () => detailRow("cash"),
    help: () => <HelpLink topic="today" />,
  } : {};

  return (
    <ScrollView
      ref={topRef}
      style={s.wrap}
      contentContainerStyle={s.content}
      refreshControl={<PullRefresh tintColor={C.accent} colors={[C.accent]}
                                      progressBackgroundColor={C.card}
                                      onRefresh={() => q.refetch()} />}>
      <StaleLine query={q} />
      {/* before the payload lands the recovery notice still shows: it is
          about the account, not the day */}
      {!d && recovery && (
        <Pressable style={s.card} accessibilityRole="link"
                   onPress={() => router.push("/security" as never)}>
          <Text style={{ color: C.warn, fontSize: 13 }}>{recovery} ›</Text>
        </Pressable>
      )}
      {!d && !q.isError && <Text style={s.mut}>Loading…</Text>}
      {q.isError && !d && (
        <FailedLine q={q} what="Today" />
      )}
      {d && blocks.filter((b) => b === "label" || !HERO_PARTS.includes(b))
        .map((b) => (
          <Fragment key={b}>
            {draw[b]?.()}
            {/* an unread setup state is not "setup finished": the failed
                line sits where the setup row would, under the hero */}
            {(b === "label" || b === "set-budget" || b === "no-plan")
              && d.is_today && owner && ob.data === undefined
              && ob.isError && (
              <FailedLine q={ob} what="the setup progress" />)}
          </Fragment>
        ))}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  content: { padding: 12, gap: 10 },
  card: { backgroundColor: C.card, borderColor: C.border, borderWidth: 1,
          borderRadius: 12, padding: 14, gap: 6 },
  row: { flexDirection: "row", justifyContent: "space-between",
         alignItems: "center" },
  verdict: { fontSize: 30, fontWeight: "800" },
  starLbl: { color: C.mut, fontSize: 12, textTransform: "uppercase",
             letterSpacing: 1, marginTop: 10 },
  tiles: { flexDirection: "row", flexWrap: "wrap", gap: 12, marginTop: 4 },
  lblPress: { alignSelf: "flex-start", marginLeft: -4, paddingHorizontal: 4, borderRadius: 6 },
  tile: { flexBasis: "45%", flexGrow: 1, gap: 2 },
  tileBig: { color: C.text, fontSize: 26, fontWeight: "800",
             fontVariant: ["tabular-nums"] },
  tileSub: { color: C.mut, fontSize: 11 },
  h2: { color: C.text, fontSize: 16, fontWeight: "600" },
  mut: { color: C.mut, fontSize: 13 },
  err: { color: C.bad, fontSize: 14 },
  watch: { fontSize: 13, lineHeight: 19, marginTop: 8 },
  chip: { backgroundColor: C.bg, borderColor: C.border, borderWidth: 1,
          borderRadius: 999, paddingHorizontal: 8, paddingVertical: 3,
          maxWidth: 220 },
  kpiLbl: { color: C.mut, fontSize: 11 },
  kpi: { color: C.text, fontSize: 17, fontWeight: "700",
         fontVariant: ["tabular-nums"] },
  tlRow: { flexDirection: "row", alignItems: "center", gap: 8,
           borderTopColor: C.border,
           borderTopWidth: StyleSheet.hairlineWidth,
           paddingVertical: 5 },
  // wide enough for a dated-with-year 09/08/26 on one line — the column
  // was sized for 09/08 and wrapped the year onto a second line
  tlDate: { color: C.mut, fontSize: 12, width: 64 },
  tlLabel: { color: C.text, fontSize: 13, flex: 1 },
  tlAmt: { color: C.text, fontSize: 13, fontVariant: ["tabular-nums"] },
  tlBal: { color: C.mut, fontSize: 13, fontVariant: ["tabular-nums"],
           width: 64, textAlign: "right" },
  todayRow: { borderBottomColor: C.accent, borderBottomWidth: 1,
              paddingVertical: 5, marginTop: 2 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 14, paddingVertical: 8, marginTop: 8,
         alignSelf: "flex-start" },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" as const },
  // message, action, dismiss; the left edge carries how serious it is
  // the web's .needsrow: one slim line, severity on the left edge
  needsRow: { flexDirection: "row", alignItems: "center", gap: 8,
              minHeight: 44,
              paddingHorizontal: 12, paddingVertical: 6,
              backgroundColor: C.card, borderColor: C.border, borderWidth: 1,
              borderLeftWidth: 4, borderRadius: 10 },
  // a row that opens a screen: its name, one figure, a chevron
  linkRow: { flexDirection: "row", alignItems: "center", gap: 8,
             minHeight: 44, paddingHorizontal: 14, paddingVertical: 8,
             backgroundColor: C.card, borderColor: C.border, borderWidth: 1,
             borderRadius: 12 },
  alert: { flexDirection: "row", alignItems: "center", gap: 8,
           backgroundColor: C.card, borderWidth: 1, borderColor: C.border,
           borderLeftWidth: 4, borderRadius: 10,
           paddingLeft: 12, paddingVertical: 6 },
});