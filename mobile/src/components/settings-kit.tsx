// What every Settings screen is made of: the scroll view that opens at a
// card, the row that opens another screen, the one line an owner-only
// block leaves behind for everyone else, and the question a risky action
// asks before it acts. The names, the search and the questions themselves
// are lib/settings-index.ts, shared with the web.
import { FailedLine } from "./loaded";
import { cardOf, stillFollowing } from "../lib/settings-pure";
import { useLocalSearchParams, useRouter } from "expo-router";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef,
         type ReactNode } from "react";
import { ActivityIndicator, Alert, Keyboard, Pressable, ScrollView, Text, View,
         type RefreshControlProps } from "react-native";

import { confirmFor, OWNER_MANAGES, type ConfirmAction, type ConfirmCtx }
  from "../lib/settings-index";
import { C } from "../lib/theme";
import { useMe } from "../lib/viewer";

/** Ask first, then act: the dialog the shared table writes for this
 *  action, and `run` only on its confirming button. */
export function confirmThen(action: ConfirmAction, ctx: ConfirmCtx,
                            run: () => void): void {
  const c = confirmFor(action, ctx);
  Alert.alert(c.title, c.body, [
    { text: "Cancel", style: "cancel" },
    { text: c.ok, style: c.danger ? "destructive" : "default",
      onPress: run },
  ]);
}

// What a card tells its screen: how to find out where it sits. The answer
// is asked for again whenever the content above it changes height, so a
// card under one that is still loading is still found.
type Measure = (then: (y: number) => void) => void;
const Focus = createContext<{
  add: (id: string, measure: Measure) => void;
  inner: () => unknown;
}>({ add: () => {}, inner: () => null });

/** A Settings screen: one scroll view that, opened with `?card=<id>`,
 *  scrolls to that card. Where the card sits is measured against the
 *  scroll view's own content — not against whatever wrapper the card
 *  happens to be inside — and measured again as the cards above it load.
 *  The shared demonstration login reads every screen and changes none of
 *  them, so the banner saying so is here once. */
export function SettingsScreen({ children, refreshControl, helper }: {
  children: ReactNode;
  refreshControl?: React.ReactElement<RefreshControlProps>;
  helper?: string;
}) {
  const { card } = useLocalSearchParams<{ card?: string }>();
  const ref = useRef<ScrollView>(null);
  const cards = useRef<Record<string, Measure>>({});
  const touched = useRef(false);
  const opened = useRef(Date.now());
  const want = typeof card === "string" ? card : "";
  const jump = useCallback(() => {
    if (!stillFollowing(want, touched.current, opened.current, Date.now()))
      return;
    // the card is named by the link that opened the screen: only one this
    // screen registered is followed
    cardOf(cards.current, want)?.((y) =>
      ref.current?.scrollTo({ y: Math.max(0, y - 8), animated: false }));
  }, [want]);
  const focus = useMemo(() => ({
    add: (id: string, measure: Measure) => {
      cards.current[id] = measure;
      if (id === want) jump();
    },
    // the view that holds the screen's content: a card's offset from it is
    // the offset to scroll to
    inner: () => {
      const sv = ref.current as unknown as
        { getInnerViewRef?: () => unknown } | null;
      return sv?.getInnerViewRef?.() ?? sv;
    },
  }), [want, jump]);
  useEffect(() => {
    touched.current = false; opened.current = Date.now(); jump();
  }, [want, jump]);
  // The opening scroll is the screen's only one. Any touch, drag or fling
  // is the person's, and so is a field taking focus (the keyboard opens):
  // from then on the screen stays where they put it.
  const stop = useCallback(() => { touched.current = true; }, []);
  useEffect(() => {
    const sub = Keyboard.addListener("keyboardDidShow", stop);
    return () => sub.remove();
  }, [stop]);
  const me = useMe();
  return (
    <ScrollView ref={ref} style={{ flex: 1, backgroundColor: C.bg }}
                contentContainerStyle={{ paddingBottom: 32 }}
                onTouchStart={stop} onScrollBeginDrag={stop}
                onMomentumScrollBegin={stop}
                onContentSizeChange={jump}
                refreshControl={refreshControl}>
      {me.data?.demo && (
        <Text style={{ color: C.warn, fontSize: 12, textAlign: "center",
                       padding: 8 }}>
          Demo instance — settings are read-only. Everything here is
          shown exactly as the real app renders it, but nothing can be
          changed: the login is shared, so a change would follow the
          next visitor. Explore freely; the data is synthetic.
        </Text>
      )}
      {helper ? (
        <Text style={{ color: C.mut, fontSize: 12, marginHorizontal: 14,
                       marginTop: 10 }}>{helper}</Text>
      ) : null}
      <Focus.Provider value={focus}>{children}</Focus.Provider>
    </ScrollView>
  );
}

/** Marks where a card sits, so a link or a search result can open the
 *  screen at it. The id is the card's in lib/settings-index.ts. */
export function At({ card, children }: { card: string; children: ReactNode }) {
  const focus = useContext(Focus);
  const view = useRef<View>(null);
  const measure = useCallback<Measure>((then) => {
    const inner = focus.inner();
    const v = view.current;
    if (!inner || !v) return;
    // against the scroll view's content, whatever wrappers lie between
    v.measureLayout(inner as never, (_x, y) => then(y), () => {});
  }, [focus]);
  return (
    <View ref={view} collapsable={false}
          onLayout={() => focus.add(card, measure)}>
      {children}
    </View>
  );
}

/** While /api/me is on its way nobody's role is known: a screen that
 *  would tell an owner "the owner manages this" waits instead. */
export function RoleLoading() {
  const me = useMe();
  // a read that failed with nothing kept says so, with the way to retry —
  // a spinner would turn for ever
  const failed = me.isError && me.data === undefined && !me.isFetching;
  return (
    <SettingsScreen>
      {failed ? <FailedLine q={me} what="your account" /> : (
        <ActivityIndicator color={C.accent} style={{ marginTop: 32 }}
                           accessibilityLabel="Loading" />)}
    </SettingsScreen>
  );
}

/** Greys a block and stops its taps for the shared demonstration login,
 *  as the web's disabled fieldset does. */
export function DemoHold({ children }: { children: ReactNode }) {
  const me = useMe();
  const demo = !!me.data?.demo;
  return (
    <View pointerEvents={demo ? "none" : "auto"}
          style={demo ? { opacity: 0.55 } : undefined}>
      {children}
    </View>
  );
}

/** Where an owner-only block would be, for everyone else. */
export function OwnerManages() {
  return (
    <Text style={{ color: C.mut, fontSize: 13, marginHorizontal: 14,
                   marginTop: 14 }}>{OWNER_MANAGES}</Text>
  );
}

/** A row that opens another screen, with the line that says where things
 *  stand there. */
export function NavRow({ label, sub, href, warn }: {
  label: string; sub?: string | null; href: string; warn?: boolean;
}) {
  const router = useRouter();
  return (
    <Pressable accessibilityRole="button"
               onPress={() => router.push(href as never)}
               style={({ pressed }) => [{
                 backgroundColor: pressed ? C.hover : C.card,
                 borderColor: C.border, borderWidth: 1,
                 borderRadius: C.r, marginHorizontal: 12, marginTop: 8,
                 paddingHorizontal: 14, paddingVertical: 11,
                 flexDirection: "row", alignItems: "center", gap: 8 }]}>
      <View style={{ flex: 1 }}>
        <Text style={{ color: C.text, fontSize: 15,
                       fontWeight: "600" }}>{label}</Text>
        {sub ? (
          <Text style={{ color: warn ? C.warn : C.mut, fontSize: 12 }}>
            {sub}
          </Text>
        ) : null}
      </View>
      <Text style={{ color: C.mut, fontSize: 18 }}>›</Text>
    </Pressable>
  );
}
