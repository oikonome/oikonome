// Cash timeline — Today's cash card on its own screen: the figures, the
// chart for the card scenario on view, recent activity and what is
// scheduled (specs/today-layout.md). Mirrors the web's /cash-timeline.
import { Text } from "react-native";

import { CashCard, cashCardShown,
         TodayDayScreen } from "../components/today-cards";
import { C } from "../lib/theme";

export default function TodayCash() {
  return (
    <TodayDayScreen what="Cash timeline">
      {(d) => cashCardShown(d) ? <CashCard d={d} /> : (
        <Text style={{ color: C.mut, fontSize: 13 }}>
          Nothing on the cash timeline for this day.
        </Text>
      )}
    </TodayDayScreen>
  );
}
