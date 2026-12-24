// Savings goals — Today's goals card on its own screen, for the day on
// view (specs/today-layout.md). Mirrors the web's /goals-progress.
import { useRouter } from "expo-router";
import { Text } from "react-native";

import { GoalsCard, TodayDayScreen } from "../components/today-cards";
import { goalsCardShown } from "../lib/pure";
import { C } from "../lib/theme";

export default function TodayGoals() {
  const router = useRouter();
  return (
    <TodayDayScreen what="Savings goals">
      {/* the card exactly when Today shows its row */}
      {(d) => goalsCardShown(d.savings_goals ?? [])
        ? <GoalsCard d={d} />
        : (
          <Text style={{ color: C.mut, fontSize: 13 }}>
            No savings goals yet.{" "}
            <Text style={{ color: C.accent }} accessibilityRole="link"
                  onPress={() => router.push("/budget" as never)}>
              Add one on Budget ›</Text>
          </Text>
        )}
    </TodayDayScreen>
  );
}
