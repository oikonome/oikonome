// Advanced — for connecting other programs and running your own server.
// The owner's, and last in the list: nothing here is needed to use the
// app. On an operator's hosted instance only what works there is shown.
import { useQuery } from "@tanstack/react-query";

import { At, DemoHold, NavRow, OwnerManages, SettingsScreen }
  from "../components/settings-kit";
import { SharedLock } from "../components/ui";
import { SCREENS } from "../lib/settings-index";
import { useSession } from "../lib/session";
import { useOwner, useSharedLock } from "../lib/viewer";
import { ConnectionsBackupCard, DatabaseDumpCard, EndpointsCard, LlmCard,
         ScriptTokensCard, SmtpCard, WebhooksCard } from "./settings";

const HELPER = SCREENS.find((s) => s.id === "advanced")!.helper;

export default function Advanced() {
  const { client } = useSession();
  const owner = useOwner();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  // the shared demonstration login may not mint a token, a hook or point
  // mail, the AI endpoint or a restored bundle anywhere new; those cards
  // stay visible, switched off, saying why
  const lockGrant = useSharedLock("grant");
  if (!owner || !me.data)
    return <SettingsScreen>{me.data ? <OwnerManages /> : null}</SettingsScreen>;
  const selfHost = !me.data.hosted;
  return (
    <SettingsScreen helper={HELPER}>
      <DemoHold>
        <At card="ai">
          <SharedLock note={lockGrant}>
            <LlmCard hosted={!!me.data.hosted} />
          </SharedLock>
        </At>
        {/* hosted included — the web renders script tokens everywhere */}
        <At card="tokens">
          <SharedLock note={lockGrant}><ScriptTokensCard /></SharedLock>
        </At>
        {!me.data.demo && (
          <At card="webhooks">
            <SharedLock note={lockGrant}><WebhooksCard /></SharedLock>
          </At>)}
        {!me.data.demo && (
          <At card="readtokens">
            <SharedLock note={lockGrant}>
              <ScriptTokensCard scope="read" />
            </SharedLock>
          </At>)}
        <At card="endpoints"><EndpointsCard /></At>
        {selfHost && (<>
          <At card="keys">
            <NavRow label="Data sources & keys" href="/connect-hub"
                    sub="providers compared · Plaid and MX keys · SimpleFIN" />
          </At>
          <At card="smtp">
            <SharedLock note={lockGrant}><SmtpCard /></SharedLock>
          </At>
          <At card="move">
            <SharedLock note={lockGrant}>
              <ConnectionsBackupCard />
            </SharedLock>
          </At>
          <At card="system">
            <NavRow label="System health" href="/doctor"
                    sub="checks that this server is running well" />
          </At>
          <At card="dump"><DatabaseDumpCard /></At>
        </>)}
      </DemoHold>
    </SettingsScreen>
  );
}
