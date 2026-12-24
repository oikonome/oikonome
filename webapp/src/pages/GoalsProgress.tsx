// Savings goals — Today's goals card on its own page, for the day on view
// (specs/today-layout.md). The phone's /today-goals.
import { Link } from "react-router";
import { GoalsCard, TodayDayPage } from "../components/TodayCards";
import { goalsCardShown, TODAY_SCREEN_TITLES } from "../todaylayout";

export default function GoalsProgress() {
  return (
    <TodayDayPage title={TODAY_SCREEN_TITLES.goals}>
      {/* the card exactly when Today shows its row */}
      {(d) => goalsCardShown(d.savings_goals ?? [])
        ? <GoalsCard d={d} />
        : (
          <p className="mut">No savings goals yet.{" "}
            <Link to="/budget">Add one on Budget ›</Link></p>
        )}
    </TodayDayPage>
  );
}
