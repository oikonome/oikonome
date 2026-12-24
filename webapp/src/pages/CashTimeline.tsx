// Cash timeline — Today's cash card on its own page: the figures, the
// chart for the card scenario on view, recent activity and what is
// scheduled (specs/today-layout.md). The phone's /today-cash.
import { CashCard, TodayDayPage } from "../components/TodayCards";
import { cashCardShown, TODAY_SCREEN_TITLES } from "../todaylayout";

export default function CashTimeline() {
  return (
    <TodayDayPage title={TODAY_SCREEN_TITLES.cash}>
      {(d) => cashCardShown(d) ? <CashCard d={d} /> : (
        <p className="mut">Nothing on the cash timeline for this day.</p>
      )}
    </TodayDayPage>
  );
}
