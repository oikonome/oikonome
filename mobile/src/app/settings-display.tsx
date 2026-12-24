// App & display — how the app looks and where it opens, plus the doors to
// the things that shape how charges are named and sorted. Every role has
// the theme; the rest are for people who can change the household's data.
import { useQuery } from "@tanstack/react-query";

import { At, DemoHold, NavRow, SettingsScreen }
  from "../components/settings-kit";
import { useSession } from "../lib/session";
import { useOwner, useViewer } from "../lib/viewer";
import { FeedbackToggleCard, HomePageCard, LogosToggleCard, ThemeCard,
         WizardsCard } from "./settings";

export default function AppAndDisplay() {
  const { client } = useSession();
  const owner = useOwner();
  const viewer = useViewer();
  const me = useQuery({ queryKey: ["me"], queryFn: () => client!.me(),
    enabled: !!client, staleTime: 5 * 60_000 });
  return (
    <SettingsScreen>
      {/* outside the demo hold: the shared login's theme is this
          phone's own and follows nobody */}
      <At card="theme"><ThemeCard /></At>
      {!viewer && (
        <DemoHold>
          <At card="home"><HomePageCard /></At>
          <At card="logos"><LogosToggleCard /></At>
          <At card="categorize">
            <NavRow label="Rules" href="/rules"
                    sub="how charges get their categories" />
            <NavRow label="Merchants" href="/merchants"
                    sub="rename or merge stores, and see where they are" />
          </At>
          {/* the walkthroughs start by connecting a bank and end at the
              household's mail — both the owner's */}
          {owner && <At card="wizards"><WizardsCard /></At>}
          {!me.data?.demo && (
            <At card="feedback"><FeedbackToggleCard /></At>)}
        </DemoHold>
      )}
    </SettingsScreen>
  );
}
