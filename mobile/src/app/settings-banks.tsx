// Banks & data — where the household's money comes in from, and the ways
// to take a copy of all of it out. The owner's: every control here is
// refused to anyone else by the server, so nobody else is shown one.
import { useQuery } from "@tanstack/react-query";

import { At, DemoHold, NavRow, OwnerManages, SettingsScreen }
  from "../components/settings-kit";
import { useSession } from "../lib/session";
import { useOwner } from "../lib/viewer";
import { ContinuityCard, EnrichCard, ExportCard, InvestmentFeesCard,
         PlaidRecurringCard } from "./settings";

export default function BanksAndData() {
  const { client } = useSession();
  const owner = useOwner();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  const conns = useQuery({ queryKey: ["connections"],
    queryFn: () => client!.connections(), enabled: !!client && owner });
  if (!owner || !me.data)
    return <SettingsScreen>{me.data ? <OwnerManages /> : null}</SettingsScreen>;
  // a removed link linked again since is history, not a connection; the
  // count that needs a hand is the server's (the web's header and list)
  const n = (conns.data?.connections ?? []).filter((c) => !c.replaced).length;
  const bad = conns.data?.attention ?? 0;
  return (
    <SettingsScreen>
      <DemoHold>
        <At card="conn">
          <NavRow label="Bank connections" href="/accounts"
                  sub={conns.data
                    ? `${n} linked${bad ? ` · ${bad} need${
                        bad === 1 ? "s" : ""} attention` : ""}`
                    : "link, fix, sync or remove a bank — on Accounts"}
                  warn={bad > 0} />
        </At>
        {/* on a household's own server the providers and their keys are
            under Advanced; here the operator runs them, and this door only
            compares what each can reach */}
        {me.data.hosted && (
          <At card="sources">
            <NavRow label="Where your bank data comes from"
                    sub="the ways a bank can be connected, compared"
                    href="/connect-hub" />
          </At>
        )}
        <At card="sync">
          <NavRow label="Sync now" href="/imports"
                  sub="refresh every bank, or bring in a file" />
        </At>
        {/* the plan may not include the cross-check; the server refuses
            the setting then, so the switch is not offered */}
        {me.data.features?.plaid_recurring !== false && (
          <At card="plaidrecurring"><PlaidRecurringCard /></At>)}
        {!me.data.demo && me.data.features?.enrich !== false && (
          <At card="enrich"><EnrichCard /></At>)}
        <At card="export"><ExportCard /></At>
        {!me.data.demo && <At card="continuity"><ContinuityCard /></At>}
        <At card="invest"><InvestmentFeesCard /></At>
      </DemoHold>
    </SettingsScreen>
  );
}
