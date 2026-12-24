// Monthly budget — the plan line and the money map with its footnotes,
// Today's card on its own screen, for the day on view
// (specs/today-layout.md). Mirrors the web's /month-budget.
import { Text } from "react-native";

import { BudgetCard, TodayDayScreen } from "../components/today-cards";
import { C } from "../lib/theme";

export default function TodayBudget() {
  return (
    <TodayDayScreen what="Monthly budget">
      {/* a day whose reply carries no budget rows says so, rather than
          leaving the screen blank */}
      {(d) => d.plan_rows?.length ? <BudgetCard d={d} /> : (
        <Text style={{ color: C.mut, fontSize: 13 }}>
          Nothing to show for this day yet.</Text>
      )}
    </TodayDayScreen>
  );
}
