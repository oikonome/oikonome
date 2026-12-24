import { focusManager, useIsFetching } from "@tanstack/react-query";
import { PersistQueryClientProvider } from "@tanstack/react-query-persist-client";
import { Stack, usePathname, useRouter } from "expo-router";
import { StatusBar } from "expo-status-bar";
import { useEffect, useRef, useState } from "react";
import { AppState, KeyboardAvoidingView, Modal, Platform, View } from "react-native";
import * as ScreenCapture from "expo-screen-capture";

import ElevationModal from "../components/elevation-modal";
import { LogosProvider } from "../components/merchant-avatar";
import { ext } from "../ext";
import { PINNED_SERVER_URL, type Me } from "../lib/api";
import { useAppUpdateCheck } from "../lib/app-updates";
import { markLaunchConsumed, settleLaunch } from "../lib/launch";
import { pushSupported } from "../lib/push";
import { pushRoute, pushSentAt, pushTapRoute,
         TODAY_SCREEN_TITLES } from "../lib/pure";
import { persistOptions, queryClient } from "../lib/query";
import { ENTRIES, SCREENS } from "../lib/settings-index";
import { SessionProvider, useSession } from "../lib/session";
import { C, isDarkTheme } from "../lib/theme";
import Unlock from "./unlock";

// Every Settings screen and its title, from the table that names them: a
// route with no entry here would show its file name as its title.
const SETTINGS_STACK = [
  ...SCREENS.map((sc) => ({
    name: sc.route.slice(1),
    title: sc.addon && ext.account ? ext.account.label : sc.label })),
  ...ENTRIES.filter((e) => e.sub).map((e) => ({
    name: e.sub!.slice(1), title: e.label })),
];
import { ConnectionWatch } from "../components/offline";
import { UnsentPhotos } from "../components/unsent-photos";

/** Warm the tabs someone taps next while they read Today — a first tap
 *  on Bills/Accounts then paints from cache instead of a spinner. Once per
 *  session: re-warming on every Today refetch (each foreground after the
 *  stale window) would re-run the heaviest page payload for tabs nobody
 *  opened. */
function Prefetcher() {
  const { phase, client } = useSession();
  // after Today has a FRESH answer from this session: the first screen's
  // request must not share the radio with three warm-ups nobody is looking
  // at yet. A persisted Today restored at launch does not count — its
  // refetch is still to come — so the answer must be newer than the mount.
  const todaySettled = useIsFetching({ queryKey: ["today"] }) === 0;
  const mountedAt = useRef(Date.now());
  const warmedFor = useRef<unknown>(null);
  const todayAt = queryClient.getQueryState(["today"])?.dataUpdatedAt ?? 0;
  const todayFresh = todaySettled && todayAt >= mountedAt.current;
  useEffect(() => {
    if (phase !== "ready" || !client || !todayFresh) return;
    if (warmedFor.current === client) return;
    warmedFor.current = client;
    queryClient.prefetchQuery({ queryKey: ["bills"],
      queryFn: () => client.bills(), staleTime: 60_000 });
    queryClient.prefetchQuery({ queryKey: ["accounts"],
      queryFn: () => client.accounts(), staleTime: 60_000 });
    queryClient.prefetchQuery({ queryKey: ["alerts"],
      queryFn: () => client.alertsHistory(), staleTime: 60_000 });
  }, [phase, client, todayFresh]);
  return null;
}

// Steers, never unmounts: the navigator must stay mounted for the whole
// app lifetime. Swapping the <Stack> for a <Redirect> navigates with the
// navigator unmounted, which makes expo-router remount the root layout —
// resetting SessionProvider to "locked" and trapping the app in a
// biometric-prompt loop.
function Gate({ children }: { children: React.ReactNode }) {
  const { phase, captureAllowed } = useSession();
  const path = usePathname();
  const router = useRouter();

  // Every screen behind the gate shows money, and the security screen
  // shows recovery codes: while the session is ready the window refuses
  // screenshots and screen recording (Android FLAG_SECURE, which also
  // blanks the recents thumbnail; iOS blocks capture) and iOS blurs the
  // app-switcher snapshot. Released outside "ready" so the connect /
  // login screens stay shareable for support.
  // The person can turn the block off (Settings → App & display) — to record a
  // walkthrough, share a screen with support, or because it is their
  // phone. Default stays on.
  useEffect(() => {
    if (phase !== "ready" || captureAllowed) return;
    ScreenCapture.preventScreenCaptureAsync("session").catch(() => {});
    if (Platform.OS === "ios")
      ScreenCapture.enableAppSwitcherProtectionAsync().catch(() => {});
    return () => {
      ScreenCapture.allowScreenCaptureAsync("session").catch(() => {});
      if (Platform.OS === "ios")
        ScreenCapture.disableAppSwitcherProtectionAsync().catch(() => {});
    };
  }, [phase, captureAllowed]);

  // and the app's own cover goes up the moment it leaves the foreground,
  // so what the switcher / recents shows is the brand colour, not the
  // ledger — belt to the native braces above
  const [inFront, setInFront] = useState(AppState.currentState === "active");
  useEffect(() => {
    const sub = AppState.addEventListener("change", (st) =>
      setInFront(st === "active"));
    return () => sub.remove();
  }, []);
  // the store may hold a newer build: offer it each time the app comes
  // to the front (throttled inside)
  useAppUpdateCheck(inFront);

  useEffect(() => {
    if (phase === "loading") return;
    const inSetup = path === "/connect" || path === "/login";
    // a build pinned to one server skips the URL screen entirely
    if (phase === "setup" && !inSetup)
      router.replace(PINNED_SERVER_URL ? "/login" : "/connect");
    else if (phase === "ready" && (inSetup || path === "/unlock"))
      router.replace("/");
  }, [phase, path, router]);

  // The lock is drawn OVER the open screen rather than navigated to:
  // replacing the route would unmount whatever the person was in the
  // middle of, and the steps that send them to another app (copying a
  // two-factor secret into an authenticator, a bank's sign-in tab) take
  // longer than the lock's grace period, so they would come back to a
  // fresh screen with that state gone. The token is still dropped and the
  // cache frozen while locked (session.tsx), so nothing underneath can
  // call out. A Modal, not a View, so it also sits above any sheet the
  // screen had open; its close request is swallowed so Android Back
  // cannot pop the stack hidden behind it.
  const locked = phase === "locked";
  // the cover hides screens until the gate has steered — the navigator
  // stays mounted underneath it
  const covered = phase === "loading" || locked ||
    (phase === "ready" && !inFront);
  return (
    <View style={{ flex: 1 }}>
      {children}
      {covered ? (
        <View style={{ position: "absolute", top: 0, left: 0, right: 0,
                       bottom: 0, backgroundColor: C.bg }} />
      ) : null}
      <Modal visible={locked} animationType="none" statusBarTranslucent
             onRequestClose={() => {}}>
        <Unlock />
      </Modal>
    </View>
  );
}

// The navigator and its screens. Every screen but the two that sign
// someone in exists only while there is a session: when it ends the guard
// falls, and the router drops those routes with everything they hold. A
// replace alone would leave the routes under the top one mounted, and a
// screen keeps rows in its own state that no cache wipe reaches, so the
// next person's Back would open the last household's ledger. A lock is not
// the end of a session: the screen under it stays as it was.
function Screens() {
  const signedIn = useSession().phase !== "setup";
  return (
    <Stack screenOptions={{
      headerStyle: { backgroundColor: C.bg },
      headerTintColor: C.text,
      headerShadowVisible: false,
      contentStyle: { backgroundColor: C.bg },
      // instant swaps: any transition reads as
      // latency; tab switches are already instant, pushes now match
      animation: "none",
    }}>
      <Stack.Protected guard={signedIn}>
        <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
        {/* the web's names for these three (its wizard step, its
            Merchants page, its business setup page) */}
        <Stack.Screen name="connect-hub"
                      options={{ title: "Connect your accounts" }} />
        <Stack.Screen name="merchants" options={{ title: "Merchants" }} />
        <Stack.Screen name="business-wizard"
                      options={{ title: "Set up a business" }} />
        <Stack.Screen name="unlock" options={{ headerShown: false }} />
        <Stack.Screen name="txn" options={{ title: "Transaction" }} />
        <Stack.Screen name="bill" options={{ title: "Bill" }} />
        <Stack.Screen name="bill-history"
                      options={{ title: "Bill history" }} />
        <Stack.Screen name="budget" options={{ title: "Budget" }} />
        <Stack.Screen name="month" options={{ title: "Month" }} />
        <Stack.Screen name="year" options={{ title: "Year" }} />
        <Stack.Screen name="spending" options={{ title: "Spending" }} />
        <Stack.Screen name="networth" options={{ title: "Net Worth" }} />
        <Stack.Screen name="cashflow" options={{ title: "Cash Flow" }} />
        <Stack.Screen name="alerts" options={{ title: "Alerts" }} />
        {/* the screens Today opens, titled as on the web */}
        <Stack.Screen name="needs-you"
                      options={{ title: TODAY_SCREEN_TITLES.needs }} />
        <Stack.Screen name="today-goals"
                      options={{ title: TODAY_SCREEN_TITLES.goals }} />
        <Stack.Screen name="today-budget"
                      options={{ title: TODAY_SCREEN_TITLES.budget }} />
        <Stack.Screen name="today-cash"
                      options={{ title: TODAY_SCREEN_TITLES.cash }} />
        <Stack.Screen name="activity" options={{ title: "Activity" }} />
        <Stack.Screen name="items" options={{ title: "Receipts" }} />
        <Stack.Screen name="doctor" options={{ title: "System health" }} />
        <Stack.Screen name="retire" options={{ title: "Retirement" }} />
        <Stack.Screen name="debt" options={{ title: "Debt" }} />
        <Stack.Screen name="reimburse" options={{ title: "Reimbursements" }} />
        <Stack.Screen name="rules" options={{ title: "Rules" }} />
        <Stack.Screen name="business" options={{ title: "Business" }} />
        <Stack.Screen name="merchant" options={{ title: "Merchant" }} />
        <Stack.Screen name="imports"
                      options={{ title: "Import & sync" }} />
        <Stack.Screen name="assistant" options={{ title: "Assistant" }} />
        <Stack.Screen name="settings" options={{ title: "Settings" }} />
        {SETTINGS_STACK.map((sc) => (
          <Stack.Screen key={sc.name} name={sc.name}
                        options={{ title: sc.title }} />
        ))}
        {/* an installed add-on's screens — every screen needs its own
            entry, since an unregistered route falls back to its FILENAME
            as the title */}
        {ext.screens.map((sc) => (
          <Stack.Screen key={sc.name} name={sc.name}
                        options={{ title: sc.title }} />
        ))}
        <Stack.Screen name="welcome" options={{ title: "Welcome" }} />
        <Stack.Screen name="help" options={{ title: "Help" }} />
        <Stack.Screen name="feedback"
                      options={{ title: "Feedback & bug reports" }} />
      </Stack.Protected>
      <Stack.Screen name="connect" options={{ title: "Connect" }} />
      <Stack.Screen name="login" options={{ title: "Sign in" }} />
    </Stack>
  );
}

export default function RootLayout() {
  // React Query only refetches stale data "on focus" if something tells
  // it focus happened — on native that signal is AppState. Without this,
  // reopening the app shows day-old numbers until a manual pull.
  useEffect(() => {
    const sub = AppState.addEventListener("change", (st) => {
      focusManager.setFocused(st === "active");
    });
    return () => sub.remove();
  }, []);

  // a push is a tickle — its body is at most the daily verdict line, so
  // receiving one just means "your server has something newer than your
  // cache"; tapping one lands on the page its event kind is about
  const router = useRouter();
  useEffect(() => {
    if (!pushSupported()) { settleLaunch(); return; }
    const subs: { remove(): void }[] = [];
    // the tap that opened the app is handled once — a cold start hands
    // it to getLastNotificationResponseAsync, a warm one to the response
    // listener, and some platforms to both
    const handled = new Set<string>();
    // refresh what the event is ABOUT, not every mounted observer: a
    // bare invalidate would refetch Today, Bills, Accounts, the alert
    // history and the whole stack behind every tickle
    const refreshFor = (event: string) => {
      const inv = (key: string[]) =>
        queryClient.invalidateQueries({ queryKey: key });
      if (event === "monthly") inv(["lens", "month"]);
      else if (event === "yearly") inv(["lens", "year"]);
      else { inv(["today"]); inv(["alerts"]); }
    };
    import("expo-notifications").then((N) => {
      // a push that lands while the app is FOREGROUND is handed to the
      // app instead of shown — without this handler it vanishes, including
      // "send test push", which is always tapped inside the app
      N.setNotificationHandler({
        handleNotification: async () => ({
          shouldShowBanner: true, shouldShowList: true,
          shouldPlaySound: false, shouldSetBadge: false,
        }),
      });
      subs.push(N.addNotificationReceivedListener((n) => {
        refreshFor(String(n.request.content.data?.event ?? ""));
      }));
      const onTap = (resp: { notification: { date?: number; request: {
        identifier: string; content: { data?: Record<string, unknown> } } } }) => {
        const id = resp.notification.request.identifier;
        if (handled.has(id)) return;
        handled.add(id);
        const data = resp.notification.request.content.data;
        const event = String(data?.event ?? "");
        markLaunchConsumed();   // the tap decides where the app opens
        refreshFor(event);
        // a report push opens the period it reports on, dated from when it
        // was sent rather than when it was tapped
        // and on the household's clock, which the cached profile knows
        // an alert tap while a two-factor recovery is pending opens the
        // screen that cancels it; the profile is refetched too, so a
        // recovery the cache has not seen yet shows on Alerts' banner
        const cachedMe = queryClient.getQueryData<Me>(["me"]);
        if (event === "alert" || event === "security")
          queryClient.invalidateQueries({ queryKey: ["me"] });
        const route = pushTapRoute(pushRoute(event, data,
          pushSentAt(resp.notification.date), cachedMe?.timezone), cachedMe);
        if (route === "/") router.navigate("/");
        else router.push(route as never);
      };
      subs.push(N.addNotificationResponseReceivedListener(onTap));
      // A tap that COLD-STARTED the process was delivered before any
      // listener existed, so without asking for it the app opens on the
      // default home instead of the alert the person tapped. Ask once,
      // then let the home redirect proceed either way.
      N.getLastNotificationResponseAsync()
        .then((resp) => { if (resp) onTap(resp); })
        .catch(() => {})
        .finally(settleLaunch);
    }).catch(settleLaunch);
    return () => subs.forEach((x) => x.remove());
  }, [router]);

  return (
    <PersistQueryClientProvider client={queryClient}
                                persistOptions={persistOptions}>
      <SessionProvider>
        <Prefetcher />
        <ConnectionWatch />
        <UnsentPhotos />
        <LogosProvider>
        <Gate>
          {/* Android draws edge-to-edge, so the window no longer shrinks
              for the keyboard (adjustResize is a no-op): pad the whole
              navigator by the keyboard's height instead, or the input at
              the bottom of a screen sits under the keys. iOS keeps its
              per-sheet avoidance; a second layer there would double-pad */}
          <KeyboardAvoidingView style={{ flex: 1 }}
                                behavior={Platform.OS === "android" ? "padding" : undefined}>
          <Screens />
          </KeyboardAvoidingView>
        </Gate>
        </LogosProvider>
        {/* the one "confirm it's you" sheet every guarded call shares —
            outside the Gate so it never depends on which screen asked */}
        <ElevationModal />
        <StatusBar style={isDarkTheme ? "light" : "dark"} />
      </SessionProvider>
    </PersistQueryClientProvider>
  );
}
