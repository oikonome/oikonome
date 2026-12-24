// What needs you — everything Today's one next-thing row stands for,
// listed: the alerts, the cash ask, and the setup checklist whole
// (specs/today-layout.md). Built from what Today already reads; nothing
// is stored. The phone's /needs-you.
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import Onboarding from "./Onboarding";
import { checklistOpen } from "../checklist";
import { api } from "../api/client";
import { FailedLine } from "../components/Loaded";
import PageSkeleton from "../components/PageSkeleton";
import { cashAskOf, TODAY_SCREEN_TITLES, todayNextThing, todayRole }
  from "../todaylayout";

// a row's left edge carries how serious it is; a warning is the
// class's own colour (the Today page's rule)
const sevClass = (sev: string) =>
  sev === "bad" || sev === "info" || sev === "good" ? sev : "";

export default function NeedsYou() {
  const q = useQuery({ queryKey: ["today", "now"],
                       queryFn: () => api.todayFull() });
  const ob = useQuery({ queryKey: ["onboarding"], queryFn: api.onboarding });
  const me = useQuery({ queryKey: ["me"], queryFn: api.me });
  // setup is the owner's work — the wizard turns anyone else away (the
  // Today page's rule, and the phone's)
  const runsSetup = todayRole(me.data?.role).owner;
  if (q.isPending) return <PageSkeleton />;
  if (q.isLoadingError) return <FailedLine q={q} what="what needs you" />;
  const d = q.data;
  // each thing alone, in the words and with the target Today's row gives it
  const quiet = { isToday: true, alerts: [], cashAsk: null, setup: null };
  const alertRow = todayNextThing({ ...quiet, alerts: d.alerts });
  const cashRow = todayNextThing({ ...quiet, cashAsk: cashAskOf(d) });
  const setupOpen = runsSetup && !!ob.data && checklistOpen(ob.data);
  const obFailed = runsSetup && ob.data === undefined && ob.isError;
  return (
    <>
      <div className="lenshead">
        <h1>{TODAY_SCREEN_TITLES.needs}</h1>
        <Link to="/" style={{ whiteSpace: "nowrap" }}>‹ Today</Link>
      </div>
      {alertRow && (
        <Link to="/alerts"
              className={`needsrow ${sevClass(alertRow.severity)}`}>
          <b style={{ flexShrink: 0 }}>Alerts ({d.alerts.length})</b>
          <span className="needsrow-msg">{alertRow.text}</span>
          <span className="needsrow-go" aria-hidden="true">›</span>
        </Link>
      )}
      {cashRow && (
        <Link to={cashRow.to}
              className={`needsrow ${sevClass(cashRow.severity)}`}>
          {cashRow.lead && <b style={{ flexShrink: 0 }}>{cashRow.lead}</b>}
          <span className="needsrow-msg">{cashRow.text}</span>
          <span className="needsrow-go" aria-hidden="true">›</span>
        </Link>
      )}
      {/* an unread setup state is not "setup finished" */}
      {obFailed && <FailedLine q={ob} what="the setup progress" />}
      {/* while the guided wizard is unfinished it is THE setup path — a
          parallel checklist whose links bypass it just competes. The
          checklist takes over once the wizard is done or dismissed. */}
      {setupOpen && (ob.data!.wizard_done
        ? <Onboarding data={ob.data!} hosted={!!me.data?.hosted} whole />
        : (
          <div className="card" style={{ marginTop: "1rem" }}>
            <h2 style={{ marginTop: 0 }}>Welcome — let's finish setting up</h2>
            <p className="mut" style={{ margin: ".2rem 0 .8rem" }}>
              The guided setup picks up right where you left off — connect
              accounts, bring in history, confirm bills, set budgets.</p>
            <Link to="/welcome"><button className="pri">
              Resume setup →</button></Link>
          </div>
        ))}
      {!alertRow && !cashRow && !setupOpen && !obFailed && (
        <p className="mut">Nothing needs you right now.</p>)}
    </>
  );
}
