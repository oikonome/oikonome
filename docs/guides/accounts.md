# Accounts and connections

The Accounts page lists every account grouped by institution, with a
status dot per connection, a per-connection sync (↻) action — plus a
fix (↗) action on Plaid connections — and two collapsed sections at the
bottom: **Hidden** for accounts you chose to set aside and **Archived**
for closed ones. Each institution shows its own mark beside its name —
the bank's logo when the provider supplied one at link time, otherwise a
monogram in the bank's brand colour. **Show store logos** under
Settings → App & display turns these off along with the ledger's. The total
at the top is **Financial accounts**, the same figure as on the Net Worth
page; loans are listed under it as owed rather than taken off it.
Where a section's printed total is not what the headline counts from it,
its name carries the counted part — a card section reads **−$250 in the
total** (owed, so it comes off), a loan or an uncombined business section
reads **not in the total**. A login whose only account is the one row
carries no subtotal of its own, and a login whose accounts are all the
backup copies of a linked pair (see below) prints **backup of Plaid — not
counted** (naming whatever serves) in place of a subtotal, over dimmed
rows: their balances are already in the total through the serving copy.

On an instance whose operator supplies the provider keys, the button that
adds one reads **Connect an account** — a card, a brokerage, and a bank all
arrive the same way. On self-host it reads **Add via Plaid**, with SimpleFIN
and other ways to connect tucked under a "more ways to connect" disclosure
beside it.

On the phone the same choices are two small doors in one row at the top
of the screen instead of a card of explanatory text: **＋ Connect
account ↗** goes to the bank's own sign-in, and **＋ Add account** opens
the manual-account form. They are not the same permission — connecting a
bank is the **owner's** door, while any **member** can add a manual
account, so a member sees only the second. A self-hosted owner also gets
a quiet **SimpleFIN…** link there that unfolds the token box in place. A
view-only login sees neither door. Where an institution cap applies and is
reached, the Connect door goes flat and the count says why. A connection
brought back by a restore and still waiting to be reconnected holds no
place in that count.

## Ways data gets in

- **Bank connections** — automatic sync of transactions and balances
  on a schedule (hourly by default), via SimpleFIN (recommended, US/CA) or Plaid/MX (bring your
  own keys on self-host). Where an operator runs the instance for other
  people, connections run through the operator's provider keys — you never
  add your own. After an owner's password, login email or second-factor
  change, or an account recovery, new links on the household's own Plaid
  or MX keys are held until the owner confirms those keys in Settings;
  banks already linked keep syncing (see the security guide).
  A new bank is saved the moment the link finishes at the bank, even if
  the window or tab was closed before it reported back; its first pull
  of history (up to two years, minutes for a big bank) then runs in
  the background, and the row reads "first sync running — accounts
  appear in a minute" until it lands. If you closed the bank's window
  yourself, **cancel — I closed the bank window** under the button ends
  the wait. Linking a login whose every account is already connected at
  that institution is refused and takes no place in the institution
  count; a login that adds any account is kept. On a hosted instance an
  unconfirmed address may have to confirm first: the card above the
  button then says "Confirm your email to connect a bank", with a way to
  resend the link, and file imports and manual accounts stay open
  meanwhile.
- **Community scripts / collectors** — host-side scripts that push
  data for institutions no aggregator covers. They run on **your**
  machine (that's where the credentials stay); the **run** button shows
  the exact host command rather than pretending the app can run them.
- **File imports** (CSV/OFX/QFX/QIF and app exports) — free, works
  everywhere, manual, carries no balances. A file import is not a
  connection: it shows as an informational row with no heartbeat.
- **Manual accounts** — you type the balance; nothing syncs.

They mix freely: connect for the ongoing feed, import files for older
history — the importer deduplicates against connected sources.

**Linking several banks.** Each **Connect an account** opens the bank's
sign-in in its own tab and hands the button straight back: the sign-ins
still open are listed under the button, one line each, and you can start
the next bank while the first is still at the sign-in. A line turns into
the bank's row as soon as you return to the app's tab (it checks at
once, then every second for a while); a tab you closed without finishing
is cleared with **cancel — I closed the bank window**.

**Several banks in one sign-in.** After the first bank in Plaid's window,
you can choose to add another bank there before you finish, instead of
starting over from the button. The line under the button says when this
is on, and — on a plan with a limit — how many more banks you can connect.
While the window is open, the row under the button names each bank as it
connects. When you finish, or about a minute and a half (a few minutes in
an older version of the app) after the last
bank if you simply close the window, the line names every bank that
connected — *Connected Harbor Bank and Northwind Credit Union* — and any
that could not be kept, with why (a login already connected, or the
plan's last connection used by the banks before it). A bank that could
not be kept is handed straight back to Plaid; the others stay. A bank you
add after that answer is still taken: within a few minutes it appears in
your connections, or — if it could not be kept — the activity log says
which bank and why. Reconnecting a bank and **more history** for a bank are
always one bank. If one sign-in brings more than two banks that could not
be kept, sign-ins go back to one bank each for a day, and the activity log
says so. A self-hosted install can turn several banks per sign-in off with
`OIKONOME_PLAID_MULTI_ITEM=0`.

**How far back a new link reaches.** The household's history window —
**Last month**, **3 months**, **6 months**, **1 year** or **Everything
available** (the default), chosen in the setup wizard's Connect step or
on the Import page — sets how much history a new Plaid link asks the
bank for; banks share up to two years, so "Everything available" means
two. The window is read when the link starts, so change it before
linking; a bank already linked keeps what it brought — its row says so
(**history: last month**), and the history control names any linked bank
narrower than the current choice. To widen a linked bank's window, use
**more history ↗** on its row (the wizard's list says **pull more
history**): you sign in at the same bank again, and the moment the new
connection is in, the old one is released and its accounts carry over,
keeping everything already in. The old connection keeps syncing until
then, so a sign-in you abandon changes nothing; the swap does not count
against an institution limit, and it is offered only while the bank's
window is narrower than your choice. Signing in to a different bank from
that door simply adds that bank. The same window applies to
file imports.

**A bank that moved** (one bank bought another's cards and the login now
lives at the buyer): the old connection stops signing in, and
**reconnect** can only reopen the old bank. Use **Connect an account**
and sign in at the new bank instead. When the accounts it shows are the
ones the dead connection held (same last digits and the type the bank
gives it — an account you retyped by hand still matches), the app
treats it as the same connection moved: the old one is released, and its
accounts carry over with all their history — nothing is imported twice.
A new bank whose accounts do not match is simply added. To bring in older history from files instead, widen the
window and import the older statements from Accounts → Import.

## Connection states

The dot left of each institution carries most of the signal, though a
row can carry one extra line of context beside it:

- **Green** — healthy; last sync succeeded.
- **Amber** — nothing for you to do, for one of two reasons. Either the
  connection has not synced recently, or the bank itself is down or
  slow — Oikonome keeps retrying and the row says **bank having
  trouble — retrying**. Or the connection is syncing fine but the
  bank's own sign-in rail is down fleet-wide — Plaid tracks each
  bank's login health separately from your connection, refreshed by
  the scheduled sync and only shown while the reading is under a day old
  — and the dot turns amber with a **bank-side trouble — may clear on
  its own** note even though nothing here is actually broken. (A bank
  merely *degraded* on Plaid's tracker leaves a healthy connection
  green — big banks sit degraded for weeks — but a broken row will
  still warn that its fix may not go through yet.) Either
  way, an outage is never offered a "fix" button, because
  re-authenticating cannot repair a bank that is not answering, and it
  clears on the bank's side on its own. A SimpleFIN, MX or Coinbase
  connection that does not answer is amber too; after three days without
  a good sync it turns red.
- **Red** — broken (expired login, revoked consent). On a Plaid
  connection a **fix ↗** button re-authenticates the existing
  connection; your accounts and history stay attached. Other broken
  connections have no fix button; their row says what brings them back
  instead, and so does one restored from an export. For **MX**, open MX
  Connect under Settings → Advanced → Data sources & keys → MX, choose
  the bank, sign in again, then press **Sync now**. The bank keeps
  needing attention until MX says it is connected, and the days it was
  down are filled in once MX has read the bank again. If **Sync now**
  says MX refused the saved API key, save working keys there first. For **SimpleFIN**, create a new setup token at
  bridge.simplefin.org and paste it in the same place. For **Coinbase**,
  create a new API key and link it again under the same label with
  `POST /api/accounts/coinbase/link`; no screen does this.
  You get an email when a connection breaks and another when it
  recovers. A **sign-in expired** or **needs attention** row can carry
  the same bank-side-trouble note as extra context — it means the fix
  may bounce off the bank's own error page until the outage clears, not
  that anything about the fix is wrong; worth trying again a little
  later if it does.
- A connection the bank feed removed stops needing attention once you
  have linked that bank again: it is no longer counted in the
  **needs attention** figure (here, in the header and on the phone, all
  one count from the server), and Settings → Banks & data lists it once as
  **removed by the bank feed on 11/02/26 — replaced** beside a
  **forget** button, which stops listing it and keeps its history.
- Script-fed items get the same dot: green means a successful push
  within the last 26 hours; red means the collector has gone quiet —
  its error lives in its own logs on your machine.
- **New accounts to share** — your bank reports that you opened an account
  it is not sending yet. **share ↗** opens the bank's own checklist so
  you can decide whether Oikonome sees it.
- **card due dates not shared** — a healthy connection can still not
  be sharing one product (card due dates, investment holdings) because
  it was never granted at link time. The **grant ↗** button re-links so
  the bank can share it; for a credit card that is what puts the real
  due-date and autopay lines on the cash forecast. A self-hosted install
  asks the bank for these at link time by default, so this normally
  turns up only on connections made before that — or where the bank
  declined. An operator who would rather not pay their aggregator for
  them sets `OIKONOME_PLAID_PRODUCTS_EXTRA=none` (or `off`): then nothing is
  asked for and nothing is pulled, and the note does not
  appear. The same
  word also stops the other billed calls — the nightly cross-check
  against Plaid's recurring streams and enriching imported history —
  so nothing beyond transactions is billed. (Leaving the
  value blank is *not* the opt-out — a blank means "use the default",
  which for a self-hosted install is both.)

## Two clocks: "synced" and "bank sent data"

These are different, and confusing them is why a sync can look broken
when nothing is wrong:

- **synced 12m ago** — when *Oikonome* last read your aggregator's copy
  of the connection.
- **bank sent data 3 h ago** — when your *bank* last gave the
  aggregator anything new. Banks refresh on their own schedule, a few
  times a day; nothing in Oikonome can make them do it sooner.

So a sync that finds nothing is the ordinary case, not a failure — the
second clock is what tells you whether "nothing new" means nothing
happened or your bank simply has not reported since this morning.

The **↻** beside each institution reads the aggregator's copy for that
one bank and tells you what it found, naming that bank's own clock when
the answer is nothing. For a bank whose first sync has not finished
yet, it queues that first sync and says its history is still arriving.
Whatever it pulls is categorized right away —
new merchants classified, bill charges matched — so the rows do not sit
under the bank's generic category until the next scheduled run. It is
limited to 20 presses in ten minutes from one address and 30 per
household; past that it says so and asks you to try again shortly. There is no global "sync now" button on the web: everything
it could reach is already on a schedule, and where webhooks are
available new transactions arrive within seconds of the bank sending
them. The phone app's **Imports** screen does have **Sync now**, which
pulls every connection at once: it says so when a sync is already
running, and shows the reason when one is refused (more than six presses
in ten minutes from one address, say). It is not
offered on a demo instance.

## The auto-removal (Plaid, 30 days by default)

A **Plaid** connection that stays **unrecoverably** broken — a state
only you can fix, like an expired login or revoked consent — for **30
consecutive days** (the operator sets the count with
`OIKONOME_PLAID_REAP_DAYS`) is automatically released (a Plaid Item keeps
billing for as long as it exists, even while dead). Other connection
types are never auto-removed — they just stay red until you fix or
disconnect them. Institution outages and transient errors never count
toward the 30 days; they heal on their own and must never cost you a
re-link. Any successful sync resets the clock.

After removal, your transaction history is kept. The row shows a
persistent **connection removed after N days of failure — reconnect**
pill (or, when Plaid itself dropped the connection or the subscription
ended, a pill naming that cause), and the daily email carries a one-line notice until you relink. Reconnecting is one
click — **reconnect ↗** starts a fresh link (the old connection no
longer exists, so there is nothing to "fix").

A reconnected bank sends its past charges again. The ones your history
already holds stay one row each, and what the bank later corrects or takes
back is applied to that row; what you set by hand stays. When the bank
changes an older charge that nothing in your history matches, nothing is
altered and the bank's row says how many changes were not applied, for 30
days.

The window is configurable (`OIKONOME_PLAID_REAP_DAYS`; `0` disables
it). With `0`, a disconnect you asked for whose removal at Plaid failed
is still retried: the connection bills until that removal goes through.

## When an instance caps connected institutions

An instance run for other people can cap how many **institutions** may be
connected; the cap, and the wording it is explained in, come from whoever
runs it. A self-hosted instance has no cap. The check happens only when
you **add** an institution — re-authenticating or repairing an existing
connection is always allowed, even at the cap. Disconnecting an
institution frees its slot.

The connect card shows where you stand — "**N of M** institutions
connected" — and the figure comes from the server, so an account whose
ceiling has been raised sees its real one. At the cap the
**Connect** button is disabled rather than left live — better than
sending you through your bank's sign-in only to have the connection
refused at the end.

The same count and the same disabled button appear on the **Connect**
step of the welcome wizard, so what onboarding promises and what the add
door allows are one number.

## Multi-source linking: best serves, rest shadow

One real-world account can have several sources — say a checking
account on both an aggregator and a collector script. The page
suggests likely same-account pairs (same mask and type from different
connections); you confirm — nothing is ever merged silently. **Link**
them into a group and rank them by preference. The default order asks
what each source actually delivered first — one that brings transactions
or holdings goes ahead of one that brings only a balance — and only then
prefers the richer kind of connection. That is what you want when a
retirement plan is reached two ways at once: an exported statement with
the full ledger leads, an aggregator that returns a balance and nothing
else for that plan backs it up, and the plan is counted once instead of
appearing twice in net worth. A scheduled collector that leads a group
is held to a live feed's freshness clock, so a scraper that quietly
stops pushing fails over like any other source instead of staying
"healthy primary" forever. Then:

- The best healthy source (lowest rank whose feed is up) **serves** —
  marked with a **serving** pill; its transactions and balance are the
  ones every number uses.
- The rest show a **backup** pill: excluded from spending, budgets,
  net worth, and every other money aggregate, so nothing double-counts
  — but they **keep syncing** in the background.
- A source is considered down when it errors or a live feed goes
  silent for ~48 hours (a **source down** pill). Then the next rank's
  data is already complete and simply becomes visible. You get one
  email on failover; recovery is just as automatic — the old favorite
  wins again when it's healthy.

Reordering and unlinking live with the account: open its editor (✎ on
the web, tap the row on the phone) and the link line there says who it
is linked with and whether it serves or backs up, with **make primary**
(prefer this source) and **unlink** (separate them — each counts on its
own again, so a shared balance shows twice until you hide or remove
one). Restoring an older backup does not link them again while both
are still on the connections they had then. The **Linked sources** card at the top of the page is status, not
a control: once you have read it, **dismiss** puts it away. It comes
back by itself when there is something to decide — a new pair that looks
like the same account, or a linked source that went down.

Nothing is rewritten during failover — which source serves is computed
at read time, so flapping sources can't corrupt anything.

## Balances and the forecast

Connected accounts get balances from the provider each sync. File-only
and manual accounts start at $0 — edit the account and type the real
balance (for a credit card or a loan, the amount you owe: the box reads
**amount owed**, and a minus sign typed there is ignored), and mark your **primary checking** account so the cash
forecast anchors on it. The edit row offers that switch only on a bank
account, and **excl. from budget** on every account whose transactions
can count as spending — bank accounts and cards, and also investment and
other accounts (an HSA's card charges, a brokerage's fee rows), but not a
loan, whose rows never count; a switch that is already on always shows,
so it can be turned off. With exactly one checking account the pin is
set for you (after the first bank's pull, a file import, or the setup
wizard's Connect step); with two or more you pick, on the Today card or
here. An account whose bank was disconnected, one excluded from the
budget, a hidden one, a business account (outside the combined view) or
the backup source of a linked pair cannot be pinned — the editor says
which, and including an account in the same save as pinning it works.
A pin left on such an account is ignored, and the Accounts page says why
beside it — the forecast falls back to the live checking
account with the largest balance, and the nightly pass moves the pin
there so you are not asked again; change it here any time. Closed
accounts kept only for their history (an import with no balance) are
not offered as choices. Until balances are set, forecast surfaces stay
hidden rather than show numbers seeded from $0. A checking account that
came from a file and has no balance yet asks for one (Today's "Cash
forecast is waiting on your balance") rather than being read as missing, and a checking row with a
balance is preferred as the forecast's anchor. With no checking account
at all, the forecast stays off and Today says "No checking account
linked" instead of reporting a shortfall.

When the bank shares them (from the liabilities pull), a card's due
date and statement balance appear under its balance on the account
row; a bank that shares nothing shows nothing. The due words never name
a date already gone: **due 11/25** while it is ahead; once it has
passed, **paid 11/14** when a payment came in after the statement (the
bank's last payment date, or a posted payment or transfer onto the card
— a refund or cashback does not count), otherwise **past due since
11/15**. A card with nothing owed shows no due words.

The ✎ edit row also sets the account's default **owner** — a reporting
filter for whose money it is (yours / mine / ours); it never affects
the budget.

## Top holdings

The **Top holdings** card lists the largest positions your investment
accounts report, with the date beside the title (**holdings as of
11/16/26**, the oldest one listed) and the day each position was priced
under its value (**priced 11/16**). Prices can be a day behind the
balance, so on a day the market fell the positions may add up to a
little more than the account shows; they are still listed. An account is
left out only when its holdings were last priced more than two days ago,
or add up to more than 3% above its balance, and the line under the
title names each such account, its reason said once for all the accounts
it holds back ("Holdings not shown: Brokerage (last priced 03/02) —
priced more than 2 days ago"). Its balance still counts
everywhere; it is only the position list that waits for the next fresh
pull.

## Hiding an account

The owner's ✎ edit row has a **hide account** button: one account off a
shared login stops pulling new data and leaves every list and total,
while the bank connection and the account's other siblings keep
syncing and the history stays. It is the middle ground between **excl.
from budget** (the account still shows, with its balance) and
disconnecting the whole institution. Hidden accounts sit in the
collapsed **Hidden (N)** section at the bottom of the page with a
**hidden** pill; open the ✎ row there and **unhide** brings one back.

Hiding changes only what you see — not what the bank shares or what
the aggregator bills for. On a Plaid connection the owner's ✎ row also
has **edit connected accounts ↗**, which reopens the bank's own
checklist of accounts to share; an account you untick there stops
syncing, stops counting toward Plaid usage, and is hidden automatically
when the checklist closes.

## Renaming an account

The first field in the ✎ edit row is the **display name** — rename
"CREDIT CARD" to "Groceries Card" and the new name shows everywhere;
sync never overwrites it. The bank's own name is kept underneath: the
editor shows it beside the field, and **revert** (or simply clearing
the field) drops the custom name and goes back to it — including any
future rename the bank makes. Transaction search finds the account by
**either** name (see the Transactions guide). A full card or account
number typed into the name is cut to its last four digits before it is
stored, the same rule imports follow, and the field then shows the
name as saved. A number inside the bank's own name for the account is
cut the same way; a date or a year in it stays.

## Removing an account

Open the ✎ edit row → **remove…** (only the owner sees this button,
along with **hide account** and **edit connected accounts ↗**). Options
depend on whether the account still has a live bank connection:

- **Disconnect only — keep history** — stops syncing the whole
  institution login and, for **Plaid**, releases the Item
  (`/item/remove`) so it stops billing. Every account under that bank
  stops syncing; transaction history stays. Same effect as the ✕ on
  the connection in Connect.
- **Disconnect and delete data** — disconnect as above, then
  permanently delete all local accounts and transactions for that
  institution. Cannot be undone. (Imported rows a bank feed relies on are
  the exception — see below.)
- **Hide this account only** — soft-removes one account from active
  lists while the bank connection (and its other accounts) keep
  syncing. History is kept. Does **not** free a Plaid slot — use
  disconnect for that. A **removed** pill marks it, and it lives in the
  collapsed **Hidden (N)** section (same as **hide account** above).
- **Delete account and its transactions** — hard-delete for manual or
  already-disconnected accounts only (a live Plaid Item would recreate
  the account on the next sync). An account a script feeds comes back on
  the script's next run, without your changes: stop the script or revoke
  its token first, or hide the account instead.

**Rows a bank feed relies on are kept.** When a bank feed found a charge
you had already imported from a file, it set its own copy aside and will
not send it again, so the imported row is the only copy. Both deletes
keep such rows, and the account that holds them, and the reply says how
many were kept. When the feed did not note which of its accounts set the
copy aside (older imports), nothing can tell whether it still relies on
the row, so the delete stops first and asks: **Delete anyway** removes
those rows with the account; cancelling changes nothing. Undoing an
import asks the same question for the same rows — see
[Import history](import-history.md).

**An archived business's rows are kept too.** A transaction booked to a
business you have archived (or sitting on an account that business owns)
is one of its retained records, so deleting the account, disconnecting
and deleting the institution, or unlinking a retirement plan or crypto
wallet keeps it — with its Schedule C class — and keeps the account that
holds it, until the business is restored or deleted forever (see
[Business](business.md)). The other rows on the account still go.

Plaid cannot drop a single sub-account under an Item — disconnect is
always per institution.

## Bringing a disconnected bank back

A disconnected bank stays disconnected until you say otherwise — a
routine sync, or simply opening a provider's connect widget again, never
revives it. How it comes back depends on the provider:

- **MX** — open the account's ✎ edit row (on the phone, the account
  editor) → **reconnect** (owner only;
  the button appears only on a disconnected MX account). Syncing
  resumes, history is kept, and the next sync reaches back to a week
  before the disconnect, so what posted while it was disconnected fills
  in. The instance's MX keys must still be configured.
- **SimpleFIN** — a bridge you disconnected comes back by connecting a
  **new setup token** from the connect section, and the banks that were
  disconnected with it come back too, their first pull filling the gap
  since the disconnect. A bank you disconnected on its own comes back
  with **reconnect** in its account editor, like MX. A bank you removed
  at the bridge itself must be added there again first; one the bridge
  no longer carries stays disconnected, and a bank whose history you
  deleted stays deleted, also when the bridge starts to spell the bank's
  name differently. To start one over, remove it at the bridge and add it
  there again: it comes back as a new bank with the next sync. While
  SimpleFIN still sends a bank you deleted, **Settings → Banks & data**,
  under Manage accounts (on the phone, Accounts), says so to the owner in one line, with
  **Add it back**: the next sync brings it in as a new connection.
  If the same bank is also connected another way, or could be under another
  name, the line says so and asks once more, because its balances would then
  count twice.
- **Plaid** (and other linked providers) — link the bank again from the
  connect section; a released connection no longer exists to revive.

## Gotchas

- The ✎ edit row also reclassifies an account (checking / savings /
  credit / investment / …) — classification drives net worth grouping
  and the retirement tax buckets.
- **Excl. from budget** (in the edit row) removes an account's
  spending from budget math entirely — the **excl** pill marks it. The
  cash runway leaves it out too: an excluded checking account is never
  the runway's starting balance, and an excluded card's balance is not
  counted as debt to cover.
- An account with no current balance is treated as closed and moves to
  the collapsed **Archived (N)** section — hidden from daily surfaces,
  history kept. It carries a **closed** pill when its connection still
  exists and **archived** when it does not. An account MX reports as
  closed is filed this way, whatever balance MX still sends for it. A
  closed card or loan is the exception: what is still owed on it keeps
  counting as debt.
