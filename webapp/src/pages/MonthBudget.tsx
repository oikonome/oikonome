// Monthly budget — the plan line and the money map with its footnotes,
// Today's card on its own page, for the day on view
// (specs/today-layout.md). The phone's /today-budget.
import { BudgetCard, TodayDayPage } from "../components/TodayCards";
import { TODAY_SCREEN_TITLES } from "../todaylayout";

export default function MonthBudget() {
  return (
    <TodayDayPage title={TODAY_SCREEN_TITLES.budget}>
      {/* a day whose reply carries no budget rows says so, rather than
          leaving the page blank */}
      {(d) => d.plan_rows?.length ? <BudgetCard d={d} /> : (
        <p className="mut">Nothing to show for this day yet.</p>
      )}
    </TodayDayPage>
  );
}
