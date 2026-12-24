# Bills

The Bills page manages the bills the plan spends against. Bills are
**ledger-driven**: detection reads your transaction history and proposes
them; you approve. Nothing invents a bill you didn't have.

The page is titled **Bills & Income**. Its headline is the month's plan —
the same figures the Budget page and Today's plan line print, sent by the
server and added up nowhere on the page — in the plan line's order:

- **Income** — the plan's income, with where it comes from: "this
  month's money in" (every deposit that landed — paychecks, interest,
  refunds — plus the paychecks still due, named with their amount when
  there are any: "incl. $1,200 of paychecks still due"), "your income
  scenario", or "the monthly income set on Budget".
- **Bills** — "monthly average": the schedule as an average month (a
  weekly or every-2-weeks bill at its exact rate over an average year, so
  a year with a 27th payday or a 53rd week does not inflate it). The bill
  load uses the same math as the Budget page's flow line, so the pages
  can't disagree about the same schedule.
- **Left after bills** (**Left after bills and savings** when the plan
  saves) — the plan's to-spend plus what is spare, and the note says so
  ("to spend $2,000 + spare $1,500").
- **Still due** — the bills not yet paid this month, the one figure
  Today counts, under the name the Bills row on Today gives it. With a
  bill still unpaid from an earlier month, its note gives the two parts
  ("$380 of bills due this month + $45 late from Aug 2026").

With no income in the plan, the headline shows Bills and Still due
only.
Under it, **Next 7 days** says what the week ahead holds ("$165 across 2
bills").

## Detection and proposals

Detection scans up to 48 months of history for merchants that charge on
a steady cycle — weekly, every 2 weeks, twice a month, monthly, every
2/3/6 months, or yearly. It wants at least 3 occurrences before proposing (2 for long
cycles like semi-annual and annual). A paycheck that has changed
through raises is proposed at its current amount: detection anchors on
the latest deposit, and when the same payer also sends a stipend or a
bonus, the series with the most recent on-cycle deposits wins. It runs
nightly, and on demand via the **Find bills & income** button (which
reads "scanning…" while it works).

**Twice a month.** A series paid on two fixed days of the month, such as
the 15th and the last day, is one bill with both days on its rule. Its
amount is one payment, and it counts once per day. Its next date is always
one of those days, so a date typed off them is refused: a deposit a few days
either side still counts as that payday. To change the days, pick another
cadence; the days come back when the ledger shows them again. A paycheck
already set up as every 2 weeks (or monthly) that the deposits show is
really paid on two days of the month, three months running, gets a
cadence-change proposal to twice a month — also when the two checks differ
in size (deductions taken from one of them); its amount is then the average
check, so the month adds up to what lands. Deposits of unrelated sizes on a
second day of the month, such as bonuses, are not offered as a second
payday.

**The 29th, 30th and 31st.** In a month without that day the bill is due on
the month's last day, and it goes back to its own day the month after. That
stays so when you accept the ledger's values on a bill's history page, or
change a twice-a-month bill to plain monthly.

Everything detection wants to change arrives as a **proposal** — new
bill, cadence change, a price change on the due date, "this bill seems
gone" — and sits pending until you approve or dismiss it. The one exception is **amount drift**.

Each offer reads the same on the web and the phone: what approving it
does ("new bill", "new income", "new envelope", "stop tracking", "fee",
"add merchant", "amount change"), its cadence ("every 2 weeks"; "varies
month to month" for an envelope), the next date — never a day already
past — an advisory tag in words ("looks like a subscription"), and the
evidence ("4 charges about every 14 days"). Only offers you can act on
are listed:

- a credit-card payment is never offered as a bill (approving it would
  count the card's spending twice — the card already reserves its
  payment);
- an offer to change, remove or join a bill that is no longer active,
  or one an active bill already covers, is not listed;
- several offers to add one merchant at different amounts show as one
  row, the one due next; turning it down turns down the others;
- an unanswered offer to add a bill lapses once its expected date is a
  full cycle past. Detection gives a standing offer its series' new date
  each night the series still charges, so only one that stopped lapses.
- a cadence-change or fee offer the nightly finder no longer finds is
  taken back on its next full pass, and comes back if the charges show it
  again — so the list is what the finder sees today, not what it once saw.

Two bills at one store (a plan paid on the 5th and another on the 19th,
say) each keep their own payments: a payment counts for the bill whose
due day and amount it is nearest, so the two are not read as one bill
charged every two weeks. An offer you turned down stays turned down
after you rename its bill.

**Approve all N** approves exactly the N offers on your screen — an offer
that a detection run filed after the page loaded waits for you to see it.
An envelope offered for a general store you shop at is marked
**Everyday shopping — usually not a bill**: approving it would move that
shopping out of your budgets and into your bills. Approve all does not
count it and leaves it pending ("Approved 6. 1 everyday-shopping offer
was left for you to decide."); approve or dismiss it on its own row.
An offer withdrawn because a bill already tracks it is reported as
withdrawn, not as one that stayed pending.

**Adjust before approving.** In the setup wizard each new-bill or
paycheck proposal has an **Adjust** button beside Dismiss and Approve.
It opens the proposal's name, amount, cadence and due day; change what
is wrong and **Save & approve**. Only the fields you changed are
applied — the rest keep the finder's values — and the bill is created
exactly as an unadjusted approval would be, so the charges and merchants
that proved it stay attached. A changed amount counts as your own edit,
so drift leaves it alone for 60 days (see below). A new name that
another bill already uses is refused and the proposal stays pending.
A bill approved after the due date its offer predicted moves on to its
next occurrence at once, so it does not open as late.

Bank connections that know their own recurring streams (Plaid does) are
cross-checked nightly: a stream Plaid sees that no bill covers arrives
as a proposal too, marked "Plaid sees this recurring". It goes through
the same approve/dismiss door. Switch the cross-check off in
Settings → Banks & data if you would rather rely on the ledger alone.

## Entering bills yourself (detection off)

The setup wizard asks how you want bills and paychecks set up. **Find
them for me, I'll adjust** is the path above. **I'll enter them myself —
bills and budget start blank** starts with an empty list and a short form — name, amount, cadence and
due day, added as a bill or a paycheck; each one matches its charges by
merchant from then on, so renames and price drift keep working.

Choosing it also switches off the nightly search for **new** bills and
paychecks, including the Plaid cross-check above, so no new-bill offers
arrive every morning. The upkeep of the bills you have keeps running:
due dates roll forward, amount drift applies, and change, amount-change
and "seems gone" proposals still appear for existing bills. **Find bills
& income** on this page always works — it is a one-off scan you asked
for, and its proposals still wait for your approval. To get nightly
new-bill offers again, tick **Look for new bills and paychecks every
night** — the switch sits on the Bills page next to **Find bills &
income**, on the web and on the phone's Bills tab.

## Amount drift

When a bill's real charge settles at a new amount (at least $1
different), the bill's amount **updates automatically** and leaves an
audit entry — subscription price hikes shouldn't need paperwork. If you
hand-edit an amount, it's immune to drift for 60 days, so detection
won't fight you. A detection run that is already under way when you
save an edit never writes over it either — your edit wins.

Drift only moves within the matching tolerance: half the bill, up to $30,
for a bill under $120, and a quarter of the bill above that ($15 → $7.50,
$80 → $30, $200 → $50). A bigger price change — a gym that goes from $80 to $45 — is
not applied on its own: when the merchant charges on the due date at an
amount the bill does not recognise, and nothing it does recognise
arrives that cycle, an **amount change** proposal appears with the
charge ("charged $45.00 on 10/01/26, the bill says $80.00"). Approve
it to make that the bill's amount, or edit the bill yourself. Dismiss
it and that price (within 5 % or $1) is not offered again until the
bill's amount changes. An offer you approve after editing the amount
yourself is refused and withdrawn — your amount
stands.

A bill remembers the amounts it had before. Payments made at an earlier
price keep their ⟳ mark and stay paid months after the amount changes,
whether the change came from drift, a proposal or your own edit.

## How matching works

- A transaction matches a bill by **merchant identity**: a bill carries
  the merchants it pays (shown as chips when you edit it), and its
  charges are that merchant's rows within an amount tolerance. Renaming
  or merging the merchant keeps the bill paid. Only a bill with no
  merchants on it falls back to matching words in the transaction's
  text (an apostrophe doesn't matter there: a bill named "Juniper's
  Market" finds the charge a bank prints as "JUNIPERS MARKET"). The app offers additions to a bill's merchants (a renamed payee,
  a sibling spelling) as proposals you approve; it never widens a bill on
  its own. Such a proposal reads "add merchant · Northwind — add to bill
  “Northwind Headquarters”", followed by how many charges that merchant
  has and which merchants the bill counts today, so you can tell whether
  those charges really are this bill.
- **One transaction per scheduled occurrence** — a second charge from
  the same merchant at bill-like size shows up in the verdict's Why
  pane as "beyond bill schedule", not as a silently absorbed bill.
- An occurrence is recognized **at payment** — paying early is never
  "over budget"; an unpaid occurrence starts counting on its due date
  and shows in the overdue list until it posts.
- **Each occurrence belongs to one month**: the month its payment is
  dated in, or its due month while it is unpaid. Rent due the 30th that
  posts on the 2nd is paid — it is planned and counted in the month the
  money left, and is neither *missed* nor overdue in the month it was
  due. The Bills page, the Month and Year lenses and the report card all
  count it once.
- **"Withdrawn by the bank feed"** means the bill *was* charged, but
  your bank's feed later took that posted charge back out of the ledger
  (banks sometimes withdraw and re-send a batch of transactions). Instead
  of calling the bill overdue, the Bills page, Today and the daily email
  show it in amber as "charge withdrawn by the bank feed" with the
  charge's date. It still counts as unpaid in your budget and forecast
  until the charge is back. It clears itself the moment the bank re-posts
  the charge; if it never does, the bill goes back to reading overdue
  once the withdrawn charge is older than the bill's matching window
  (about half its billing cycle, at most 35 days). The same goes for a
  bill's health: when the cycle it missed was charged and then withdrawn,
  its pill reads an amber "withdrawn" (hover for the charge's date)
  instead of a red "stale", and it is not counted as needing attention —
  a second missed cycle in a row still reads stale, and a later payment
  that is missed outright still reads overdue. Only a charge your bank's
  feed itself took back counts: a transaction merged into another
  source's copy, replaced by a file import or by an exchange's full
  re-sync, or on an account you excluded on the Accounts page never
  reads as withdrawn.

## Envelopes

Envelope bills have no due dates — the amount is a spending **cap**
(monthly, or an annual calendar-year pool for lumpy costs — see the
Budget guide). On Today, Budget and the lenses they are the
**Envelopes** row under Bills, not part of the Bills row, and the
"Still due" figure here notes what is set aside in them to month end. Detection can propose monthly envelopes for
grocery-style refill spending; **yearly envelopes are always created
manually** (pick "envelope (annual pool)" as the cadence).

An envelope can also pool a whole **category**: pick one from the
envelope's category list (a category typed in an earlier version stays
in the list as "Custom: …") and
check "count all … spending", and every transaction of that category
draws the pool even when the merchants share nothing — a pet-care pool,
say, where the money goes to a vet, a groomer and a pet store that no
merchant matcher can unify. Merchant matches (this
envelope's or any other bill's) still win first, so a scheduled bill's
charge never leaks into a category pool. Picking **Food and Drink**
warns first: all food spending would then count as this bill instead of
your Food budget.

## A bill that categorizes its own charges

Some merchants are several things at once: a gym's monthly membership
is fitness, while the café purchases there are dining — and a merchant
rule can only say one. When editing
an expense bill, set **matched charges are …** to a category, and every
charge the bill matches (its merchant, inside its amount tolerance — the
same rows that carry the ⟳ pill) is categorized that way, past and
future. A manual ↻ sync on the Accounts page runs that categorization
right away; the scheduled pull applies it on its next run (hourly by default). Charges
at the merchant that the
bill does *not* match keep the merchant's own category. A category you
set on a row yourself always wins over the bill's; changing, clearing,
archiving or deleting the bill puts its rows back the way they were.

## Fees that ride with a payment

Some payments arrive in two pieces: the bill itself and a small fee the
processor posts beside it — a utility portal's $1 convenience fee, a
rent portal's small service charge. On their own those fees look
like tiny bills (detection would propose "$1 monthly, Portal Fee"),
and the bill they belong to reads cheaper than it is.

Attach the fee to the bill instead. In the bill's editor, **Fees &
add-ons** takes one row per fee: the words that appear on the charge
("portal fee"), its amount, and how many days either side of the
main charge it may land (3 by default). From then on:

- a matching charge landing within that window counts as part of the
  **same occurrence** — the bill shows as one line, "$91.00 incl. $1 fee",
  and its paid total, health and the Today/email figures include the fee;
- the fee's ledger row keeps its own merchant, is marked "fee of <bill>",
  and — when the bill stamps a transaction category — takes that
  category too; on the month lists (the Month lens's bills paid and
  biggest transactions, Today's paid rows) it prints as "<bill> fee ·
  <its own name>" ("City of Springfield fee · Portal Fee"), so a charge
  that only happened to land beside the payment still shows what it is;
- detection never proposes an attached fee as a bill of its own.

Detection also **offers** the attachment: a small, fee-shaped charge
(fee, convenience, service, surcharge…) that lands within three days of
a bill's charge, on the same account, three cycles running, arrives as a
proposal — "fee · Portal Fee — a fee of City of Springfield" —
to approve or dismiss like any other.

## A bill that pays a loan

When a bill pays one of your loans — a car payment, a student loan, a
mortgage — its editor offers **This bill pays down**, with your open
loans to pick from. Once you pick one it asks **of each payment, how
much goes to this loan itself** (not escrow, tax, insurance or another
loan). Nothing in the bank data separates those, so the figure is
yours; for a loan with no escrow that is your only loan of its kind,
the box may start with the bill's amount. For a monthly mortgage bill
whose servicer reports a payment above principal and interest, it may
start with the bill less that difference (the escrow). Either way it is
only a suggestion, kept only when you save. The Debt page then plans that loan at the bill's pace when it pays
more than the minimum (see the debt guide). A link with no amount is
not used, and the Debt page asks for it. When two bills name the same
loan, only the larger counts until you tell the Debt page they are
separate payments.

## Pin a bill to Today

Any expense bill can be **pinned** ("pin to Today" when editing it):
it gets its own card on the Today page and in the daily email. An
envelope pin answers *how much is left in the pool this month* (or
year); a fixed pin answers *how much of this bill is still to go out,
and when* — paid so far, next due date, loud when overdue. A pinned
fixed bill only shows a card in months it's actually scheduled.

## Managing bills

Beside each bill, what is paid this month is said in words: "paid
05/03", "paid 05/03 · next 06/03" when the next due date is already
next month's ("paid 05/03 · next 05/03/27" for a yearly bill, whose next
date is in another year), "1 of 2 paid" for a bill due twice, "received 05/15" for
income. A used-up envelope pool reads "used up" ("used up this year" for
an annual one).

The **Cycle** column is a bar for where you are in the bill's billing
cycle, with the answer written beside it: "in 12 days", "due today",
"3 days late". Green while there is time, amber inside three days of the
due date, red once it is late; the mobile app colours the same words under
each bill the same way. A next due date of today or tomorrow reads **due today** or
**due tomorrow** (**today** / **tomorrow** for income). For a bill due
on a weekend or a bank holiday, the **Due** column adds the day it
posts, the business day after, which is the day the Today cash timeline
takes it: "tomorrow · posts 11/30". It says so only for a date the
forecast walks, and never once the bill is late.

Each bill row edits inline: rename, amount, cadence (the standard cycles,
or **Custom interval…** for every N months or years, up to about twenty
years per cycle (240 months, 20 years) — a bill already on
a custom interval keeps it listed in the picker, so editing something
else never loses it), next due date, an occurrence cap (at most N per
month), disable, archive, or delete. The ✎ edit form (the bill's own
screen on the phone) has one **Save**, at the bottom right, for
everything in it — the bill's fields and, with two or more people, whose
it is; Save stays off until something changed. The enable/disable button sets the
state it shows, so if someone else in the household changed the bill a
moment earlier, clicking it does not flip it back. A renamed bill is
still the same bill: past months, the Year and a restored backup all
count it under its new name, and an unpaid month before the rename is
not read as a second, missing bill.
Health pills flag problems — a bill that stopped appearing ("stale"; an
envelope is stale once a whole period of its own — a month, or a year
for a yearly pool — passed with nothing charged to it), one
whose due-date anchor sits more than a couple of days off the real charge
phase ("misdated"), and "mismatch": the merchant is charging you, but
never near the amount the bill is set to. A mismatch says what it did see
("ledger $42.00 on 03/18/26"), which is usually enough to tell a price
rise from a wrong bill. A bill whose merchant has never appeared in the
ledger at all — a cash or hand-tracked bill, usually — carries
"off-ledger" instead (a category envelope is on the ledger once its
category's charges fill it).

Bills that need attention also collect in a short queue at the top of the
page (and of the Bills tab on the phone): one line per bill, a severity
dot, a plain-language story ("missed its ~08/22 cycle", "charges now run
$150.00, bill says $100.00") and one button. The button is chosen from
the evidence, never guessed — **Accept** the new amount only when the
recent charges agree on it, **Disable** a bill that has missed two full
cycles, **Review** when the ledger is ambiguous, and **Dismiss** to hide
that exact story until the evidence changes. Every action is reversible
with Undo on the same line; nothing in the queue deletes anything.

Health counts **pending** charges as well as posted ones: a charge that
is still settling, at an amount the bill would accept, is evidence the
bill is right rather than something to nag about for two days. Detection
itself stays posted-only — a pending row can still change amount or
vanish — so a new bill is never proposed off one.

Click a payee for its full history: every charge (with the same
recategorize / reimbursement / business-flag / receipt controls as the
Transactions page) over the usual This month · 1m · 3m · 6m · 1y · 3y ·
5y · All picker —
All by default, so the list agrees with the lifetime total — monthly
totals, the lifetime total, and
**avg / mo (active)** — the average over months that actually had
activity, so sparse merchants aren't understated by empty months. The
monthly and lifetime figures count each settled charge and leave out
transfers and card payments, which stay in the list. That
lookup reads the whole ledger, so it is budgeted like the reports are —
60 payees a minute, far above reading and well under a loop. If a panel
ever says it's been asked too often, pause a moment and click again.

**Categorize this merchant** on the same page files every past and
future charge of the merchant under one category. The picker rests on
the category the merchant's rows carry today (the most common one, if
they are split); choosing another shows how many past transactions will
move and waits for your confirm, with an undo after. **✎ custom
category…** names a category nobody has used yet — on the phone, type
the new name in the picker's filter and tap **✎ Create** — so a merchant
that belongs somewhere new never needs a trip to the ledger to find one
of its rows first. The owner and members see the card; a view-only
login does not.

You can also create a bill or envelope straight from the Transactions
page: a row already matched to a bill carries a "⟳ recurring" pill,
and an unmatched charge's ⋯ menu offers "⟳ make recurring", which opens
that merchant's history with an add form — press "✨ suggest from
history" to fill it from the merchant's charges (you confirm; nothing
auto-saves).

## Past months

The page opens on this month. The ‹ › control under the heading steps
back a month at a time: the paid / received column then shows how that
month ended — paid ✓, **missed** (or **withdrawn**, when the bank feed
took the charge back), **not received**, or **not due** for a bill that
had no occurrence that month — and an envelope shows what it used. The
reading is the Month lens's own, so the two agree: a closed month is
read from the snapshot taken when it closed — the settings and bill
schedule it was judged under — so a bill archived, repriced or disabled
since still reads the way it did that month (an archived one keeps its
row). A month with no snapshot is read under the live schedule. The
headline shows that month's own figures too: Bills is the load frozen
with the month ("monthly average, as frozen when the month closed"),
Income is what landed, and Left after bills is that month's to-spend plus
what was spare. A past month lists no offers and no week ahead — those are
today's — and its calendar is that month's own: each bill on the day it
was paid, each paycheck on the day it landed (one due on the 1st that
landed on the 30th before sits on the 1st, "— landed 04/30", because it is
the month's it pays), and a bill the month left unpaid on its due day,
"— not paid". The
next dates and health flags are always the live ones: a bill added since
shows with nothing due in a month it did not exist for, and an edit made
while looking at a past month changes the live bill. **This month**
brings you back.

## Upcoming calendar

At the bottom of the page (web and mobile), **Next five weeks** shows a
Monday-anchored grid of every scheduled bill and income event over the
coming five weeks, with today highlighted and past days dimmed. Each day
with an event shows its money in and out apart, each signed ("+$2,400",
"−$15"), so a bill never hides behind a paycheck on the same day, and up
to two event labels, plus a "+N more" count when a day is busier (the
phone's opened day reads "+$2,400 in · $15 out"). A card's payments are
the ones the Today page's cash timeline shows by default ("your usual"),
on the same dates and for the same amounts, labelled with the card and
how it is paid ("Harbor card — projected balance, paid after payday",
"Summit card — statement due"; a payday round pays what the card will
hold by then, charges still to come included); a bill a card pays says so ("… — on Harbor card"), sits
on the day the card is charged — the same day the Today timeline lists
it — and is not counted in that day's out: the card payment that pays it
is the money leaving checking, so checking money is counted once. On
the web, hovering a day lists
every event with its amount, and on the phone tapping a day opens that
day's events under the grid (tap again to close). In a phone-width
browser the cells carry only the day's figures, and **The next two weeks**
under the grid lists what is due. A bill that is due
today, or is late and still unpaid, a paycheck due today and a card
payment its issuer dates today sit in today's cell — a bill a card pays
included, still marked as on the card (a card with no due
date sits on tomorrow, as the forecast assumes). Otherwise the grid is the
whole agenda — nothing repeats below it, so the **Archived** table follows it
directly.

Archiving a bill yourself is a decision, not a deletion: the bill keeps
its history, and the nightly detection pass treats that bill's own
series as declined — it will not offer it back the next morning, though
a different merchant that merely shares a word with it can still be
offered. A pending offer for it is withdrawn when you archive, and can
come back if you **Restore** or delete the bill. A bill the detection
pass retired itself (a one-time bill past its date, a subscription that
stopped) declines nothing. If the charges should be tracked again,
**Restore** it from the Archived table (or from its history page) rather
than approving a new offer.

## Bills by person

With two or more people in the household (see [people.md](people.md)),
the Bills page adds a **By person** card. Pick a person (or Shared) and it
lists the month's bills with a payment or fee of theirs, each with that
person's part of what the bill paid this month — "Sam's part $35.00 of
$70.00" — and the sum of those parts. Whose each payment is comes from
the same steps that decide every charge (your own choice on the charge,
an Amazon account, a card user, a store or category rule, the account's
person). Beside each bill's name the list shows whose its payments are —
"Sam", "Shared", or "Sam + Shared" when mixed. To say whose a bill is,
open its edit form and pick under **Whose bill is this?** — one person,
Shared, or **Split…** for a bill two people share by percent: that saves
a rule for the bill's store (for an envelope with no store, for its
category), so every charge there follows, not only the bill's payments
(details in [people.md](people.md)). The fees a bill counts are counted
with it, including a fee that posted this month for last month's payment,
so a month whose only payment is that fee shows the fee's person. Every
bill's people and Shared add up to what it paid. A paycheck row is
divided the same way — whose pay it is comes from the answer given on the
Income page — and its parts are totalled apart from the bills'. A bill's history page
shows each payment's people.

## Gotchas

- Deleting a bill doesn't touch transactions — they just go back to
  counting as everyday spending.
- A bill's schedule projects forward from its cadence and next-due
  date; if occurrences look off, the cadence or anchor date is the
  usual culprit.
- Disabled bills stop matching and stop reserving cash in the plan and
  forecast.
- A bill you track by hand for a **credit-card payment** stays listed on
  the Bills page, but while any of your credit cards carries a balance it is left
  out of the month verdict, Today's headroom and the forecast — the card
  itself already reserves that payment, and counting the bill too would
  reserve it twice. Once no card debt remains, the bill counts again.
