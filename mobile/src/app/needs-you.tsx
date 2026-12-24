// What needs you — everything Today's one next-thing row stands for,
// listed: the alerts, the cash ask, and the setup checklist whole
// (specs/today-layout.md). Built from what Today already reads; nothing
// is stored. Mirrors the web's /needs-you.
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "expo-router";
import { Pressable, ScrollView, StyleSheet, Text, View } from "react-native";

import { FailedLine, StaleLine } from "../components/loaded";
import PullRefresh from "../components/pull-refresh";
import { cashAskOf, SetupChecklist, sevColor,
         useTodayDay } from "../components/today-cards";
import { checklistOpen } from "../components/wizard-logic";
import { todayNextThing } from "../lib/pure";
import { useSession } from "../lib/session";
import { C } from "../lib/theme";
import { useOwner } from "../lib/viewer";

export default function NeedsYou() {
  const { client } = useSession();
  const router = useRouter();
  // setup is the owner's: the wizard connects banks and configures the
  // household, so a member's row would lead to a page that turns them
  // away (the Today screen's rule)
  const owner = useOwner();
  const q = useTodayDay(null);
  const ob = useQuery({
    queryKey: ["onboarding"],
    queryFn: () => client!.onboarding(),
    enabled: !!client,
    staleTime: 5 * 60_000,
  });
  const d = q.data;
  const alerts = d?.alerts ?? [];
  // each thing alone, in the words and with the target Today's row gives it
  const quiet = { isToday: true, alerts: [], cashAsk: null, setup: null };
  const alertRow = todayNextThing({ ...quiet, alerts });
  const cashRow = d ? todayNextThing({ ...quiet, cashAsk: cashAskOf(d) })
    : null;
  const setupOpen = owner && !!ob.data && checklistOpen(ob.data);
  const nothing = !!d && !alertRow && !cashRow && !setupOpen
    && !(owner && ob.isError && ob.data === undefined);
  return (
    <ScrollView style={s.wrap} contentContainerStyle={s.content}
                refreshControl={<PullRefresh tintColor={C.accent}
                                             colors={[C.accent]}
                                             progressBackgroundColor={C.card}
                                             onRefresh={() => {
                                               q.refetch(); ob.refetch();
                                             }} />}>
      <StaleLine query={q} />
      {!d && !q.isError && <Text style={s.mut}>Loading…</Text>}
      {q.isError && !d && <FailedLine q={q} what="what needs you" />}
      {alertRow && (
        <Pressable accessibilityRole="link"
                   style={[s.row,
                           { borderLeftColor: sevColor(alertRow.severity) }]}
                   onPress={() => router.push("/alerts" as never)}>
          <Text style={s.lead}>Alerts ({alerts.length})</Text>
          <Text numberOfLines={2} style={s.msg}>{alertRow.text}</Text>
          <Text style={s.go}>›</Text>
        </Pressable>
      )}
      {cashRow && (
        <Pressable accessibilityRole="link"
                   style={[s.row,
                           { borderLeftColor: sevColor(cashRow.severity) }]}
                   onPress={() => router.push(cashRow.to as never)}>
          {cashRow.lead ? <Text style={s.lead}>{cashRow.lead}</Text> : null}
          <Text numberOfLines={2} style={s.msg}>{cashRow.text}</Text>
          <Text style={s.go}>›</Text>
        </Pressable>
      )}
      {/* an unread setup state is not "setup finished" */}
      {owner && ob.data === undefined && ob.isError && (
        <FailedLine q={ob} what="the setup progress" />)}
      {/* while the guided wizard is unfinished it is THE setup path: one
          door into it, not a parallel checklist whose links bypass it */}
      {setupOpen && !ob.data!.wizard_done && (
        <View style={s.card}>
          <Text style={s.h2}>Welcome — let&apos;s finish setting up</Text>
          <Text style={s.mut}>
            The guided setup picks up right where you left off —
            connect accounts, bring in history, confirm bills, set
            budgets.
          </Text>
          <Pressable accessibilityRole="button" style={s.btn}
                     onPress={() => router.push("/welcome" as never)}>
            <Text style={s.btnText}>Resume setup →</Text>
          </Pressable>
        </View>
      )}
      {setupOpen && ob.data!.wizard_done && <SetupChecklist ob={ob.data!} />}
      {nothing && <Text style={s.mut}>Nothing needs you right now.</Text>}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  wrap: { flex: 1, backgroundColor: C.bg },
  content: { padding: 12, gap: 10 },
  card: { backgroundColor: C.card, borderColor: C.border, borderWidth: 1,
          borderRadius: 12, padding: 14, gap: 6 },
  h2: { color: C.text, fontSize: 16, fontWeight: "600" },
  mut: { color: C.mut, fontSize: 13 },
  // the left edge carries how serious the row is, as Today's row does
  row: { flexDirection: "row", alignItems: "center", gap: 8, minHeight: 44,
         paddingHorizontal: 14, paddingVertical: 8,
         backgroundColor: C.card, borderColor: C.border, borderWidth: 1,
         borderLeftWidth: 4, borderRadius: 12 },
  lead: { color: C.text, fontSize: 13, fontWeight: "700", flexShrink: 1 },
  msg: { color: C.mut, fontSize: 13, flex: 1 },
  go: { color: C.accent, fontSize: 16 },
  btn: { backgroundColor: C.btn, borderRadius: 8,
         paddingHorizontal: 14, paddingVertical: 8, marginTop: 8,
         alignSelf: "flex-start" },
  btnText: { color: C.text, fontSize: 13, fontWeight: "600" as const },
});
