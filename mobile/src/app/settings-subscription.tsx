// The account section an add-on supplies (its plan and payment). The
// product itself has none: without an add-on this screen has nothing to
// show and the Settings list has no row for it.
import { At, DemoHold, OwnerManages, RoleLoading, SettingsScreen }
  from "../components/settings-kit";
import { ext } from "../ext";
import { useMe, useOwner } from "../lib/viewer";
import { useAccountSection } from "./settings";

// the add-on's account card, fixed for the life of the bundle
const AccountCard = ext.account?.Card;

export default function Subscription() {
  const owner = useOwner();
  const me = useMe();
  // a household the add-on gives no account section has nothing here,
  // exactly as its Settings list has no row for it
  const enabled = useAccountSection();
  if (!me.data) return <RoleLoading />;
  if (!AccountCard || !enabled)
    return <SettingsScreen>{null}</SettingsScreen>;
  if (!owner) return <SettingsScreen><OwnerManages /></SettingsScreen>;
  return (
    <SettingsScreen>
      <DemoHold><At card="account"><AccountCard /></At></DemoHold>
    </SettingsScreen>
  );
}
