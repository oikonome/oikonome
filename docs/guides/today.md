# Today: the daily verdict

The Today page (and the daily email — same content, same math) answers
one question: **are you on plan today, and what's the one number to
hit?** Every word on it is explained in [What the words mean](words.md).

The page is laid out in that order, on the web and in the phone app
alike. The number comes first — **Left to spend today** — with one
sentence under it saying how the month is going. Under that is **one
row** for the single most important thing to do, if there is one. The
rest is a tap away: the **View** switch, the lines behind the number,
and on the Detail face three rows that open **Savings goals**, **Monthly
budget** and **Cash timeline** as pages of their own. Only two things
ever sit above the number, because they say whether it can be trusted:
a notice that someone asked to remove your two-factor methods, and the
"Viewing a past day" banner.

## Before you have a budget

The verdict card does not appear until you have set a monthly budget, and
the daily email does not go out either. There is nothing honest to say
yet: with no plan the arithmetic is "on budget, $0 of $0 left", which is
a judgement on a plan you have not made. Finish setup — or just set Food
and Everything-else in **Budget** — and both start the next day. In your
first month the Budget page may show suggested figures drawn from the
spending seen so far; those are a starting point, not a budget, until
you save them.

("Send today's email now", the owner's card under Settings → Notifications, still
sends at any time, if you want to see what the message looks like
before then.)

## The next thing, and the setup checklist

Under the number Today shows **one row** — never a stack of cards above
it. It is the first of these that applies:

1. **An alert.** "2 things need you" and the most serious of them; the
   row opens the Alerts page (see [Alerts](alerts.md)).
2. **A cash ask.** "Cash forecast is waiting on your balance" or "No
   checking account linked" (both open Accounts), or "Add your paycheck
   under Bills & Income…" (opens Bills & Income). When the cash notice
   is critical — checking is about to run short — its ask comes before
   alerts that are only news; a warning or worse still comes first.
3. **Setup.** "3 setup steps left" opens the checklist; while the guided
   setup is unfinished the row reads "Resume setup" and opens it
   instead. (Setup is the owner's, so only the owner sees this row, on
   the web and in the phone app.)

When more than one applies, the row shows the first one's message and a
single count of the rest — "· 2 more" — and the whole row opens **What
needs you**, a page that lists them all: an **Alerts** row, the cash
ask, and the whole setup checklist. The row's left edge is coloured by
how serious it is, there as on Today. With nothing to do there is no row.

The checklist has five steps: connect a bank or add an
account, bring in history, find your recurring bills, set your two
budgets, pick your primary checking. Each step is ticked by what is in
the household's data, not by having walked past it in the wizard — at
least one account, one transaction, one approved bill, a saved budget,
and a primary checking account pinned (a household whose accounts
include no checking account has nothing to pin, so that step counts as
done; with no account at all it stays open). The
checking step lists your checking accounts right on the checklist — tap
the one your bills and paychecks run through; closed accounts kept only for
their history are not offered, and when at least two of them have had
a transaction in the last 90 days, only those are offered. The checklist — and its row on Today — goes away once all five are done;
the wizard's last step shows where it stands, and its heading counts what is
still open ("Almost there — 2 things left") instead of saying "Done".
In the wizard's row of dots a step you skipped is a hollow ring, not the
green of a finished one.

Until a budget is saved there is no plan to report on, so the number,
its sentence and the **Monthly budget** row are left out. The owner
sees one line in their place — "Set your budget to see today's
number" — which opens the Budget page's planner. Anyone else sees one line saying the
budget isn't set up yet and the numbers appear once the owner finishes
setup.

A budget the app set for you from your spending (you skipped the budget
step) is a **starting budget**, and Today says so under the number:
"Starting budget, guessed from your spending before March 2031."
**Review ›** opens the Budget page to change it; **Looks right** keeps
it as it is and makes it yours, and the line goes away. The daily email
carries the same note. See the Budget guide.

## The verdict card

The card opens with the number left to spend today, and under it the
verdict as **one sentence** that leads with its words — **On plan**,
**Under plan so far**, **Over plan so far**, or, only once the month's
money is gone, **Over budget** — and wears their colour. (The Month and
Year lenses show the same words as a chip.) It judges
**everyday spending only** — your Food and Everything-else budgets,
prorated to how much of the month has gone by:

- expected-so-far = month budget × (days elapsed ÷ days in month) —
  today has not elapsed yet, so on the 12th eleven days count; a closed
  month counts every day
- variance = what you actually spent − expected-so-far
- tolerance = the larger of $50 or 5% of expected-so-far

Within tolerance you're on plan; past it you're over plan so far (or
under). One exception: while less than a tenth of the month has elapsed
— the first few days — "under" reads as on plan, because barely any month has
passed to spend in and the good news would be about the calendar, not
your spending. "Over" is never suppressed: running past the plan on the 1st
is worth saying immediately.

A ledger that starts partway through the month (a new account, a first
import) counts its elapsed days from its first transaction rather than
the 1st, and the month's budget is the share for the days from there to
month end (see the Budget guide). Until it has at least a week of
finished days behind it, "under" likewise reads as on plan.

**"Over budget" means the month's money is gone.** While any of the
month's everyday budgets is left, the words are about the plan so far:
you can be over plan on the 10th and still have money for the month.
Once what is left for the month is below zero the sentence says Over
budget, in red, whatever the plan-so-far figure reads. A budget the app
suggested and nobody has reviewed is named **Starting budget** and is
not judged — until its money is gone: then the sentence says Over
budget, in red, and the line under it still names the starting budget.

**Fixed bills never make you "over."** A bill is an obligation with its
own schedule — rent posting on the 3rd instead of the 1st is timing, not
overspending. Bills are recognized at payment (paying early is never
"over" either), tracked in the plan and the cash timeline instead of
the verdict. Matching also reaches into next month's schedule: rent
autopaid on the 28th for the 1st is this month's fixed spend, not a
variable purchase. And a bill you track by hand as a card payment is
left out of the plan and the verdict while a linked card carries a
balance — the card's own payoff already covers it, and counting both
would reserve the same money twice.

After the words, the same sentence says how spending so far compares
to the plan and what is left of the month:

- "Under plan so far — $120 less than planned by today; $1,200 of this
  month's $2,000 left, 10 days to go."
- "Over plan so far — $62 more than planned by today; $340 of this month's
  $900 left, 9 days to go."
- "On plan — $340 of this month's $900 left, 9 days to go." (On plan
  is a band, not a point.)
- "Over budget — this month's $900 is spent and $45 more, 9 days to
  go." Once the month's whole budget is gone the sentence says that,
  whatever the plan-so-far figure reads.

The first figure is against the plan by today, the second the whole
month's budget. The days count today, so the last one reads "last day of the
month". On a past day the sentence is in the past tense and dated
("Over plan — $62 more than planned by 06/08/26; $340 of the month's
$900 was left."). Tapping the sentence opens **Monthly budget** for the
day you are looking at, with that month's plan and budget bars. Both bodies of the daily email
print the same sentence, and its subject leads with the same words
("Over plan so far — 06/08/26: …"); text messages and the home-screen
widget lead with them too.

The sentence is written by the server. An app talking to a server from
before it shows the three lines it replaced — the verdict word, the plan-so-far
figure and the month's remainder — in its place.

### With a one-number budget

If the household budgets by **One number** (see the Budget guide), the
card is shorter. Its big figure is **"$133 a day for the 14 days left"**
and its sentence **"$1,870 of $2,000 left this month"**, or **"Over by $130 this month"**
once spending passes the figure. There are no category tiles and no "under": the words are **Within
budget** until you are over, then **Over budget**. The plan line reads as the sum itself, "$4,000 in − $1,500 bills
− $500 savings = $2,000 for everything else", and the Monthly budget card has one judged row, **Everyday spending**, which opens the purchases behind it.
The daily email, the text, and the home-screen widget carry the same two
sentences.

## The one number to hit

The card's big figure is literally one number, on both faces: what's
still spendable **today** across all your variable budgets. On the
**Summary** face (a new account opens on **Detail**; the **View** switch
changes it) a day meter follows it (today's spend of today's allowance),
with a small chip per
category ("Groceries $12
today", "Dining over by $4 today"). A category already over contributes $0 —
its allowance can't be borrowed by another bucket, and its chip says
so. Once the month's whole budget is spent, the label reads "Left to
spend today, in budgets not yet over": the number is what the categories
still under their budget hand out today.

The **View** switch (**Summary** / **Detail**) sits below the number and
the day's meter — it is a preference, not information — and scopes the
whole page: Summary shows the number, its sentence and the day's meter;
Detail lists each budget's day under the total and adds three rows that
open **Savings goals**, **Monthly budget** and **Cash timeline**. The choice
is remembered on your account and the mobile app follows it — except on
a demo instance, whose shared login makes every settings write refuse, so
there each browser and each phone remembers its own. The daily
email does not — its short or full shape is its own **Email style**
setting on the daily row of Settings → Notifications → Household schedule.

The email also ends differently from the page: the alerts sit at
the **bottom**, in a *Needs you* section that adds one-tap buttons for
proposed bills and uncategorized charges (see [Alerts](alerts.md)). Only
owners and members get that section; a viewer's or guest's copy stops at
the timeline.

The email wears the household's theme: light when the theme is
**Light**, dark otherwise (**Auto** cannot follow a device in a mail, so
it reads as dark), charts included. A person who ticked **Plain-text
email** gets the same report as text alone, with no charts.

In the detail view, under the total, each category gets a full-width row — the same bar style as the Monthly budget card — whose number is **left today**: today's
allowance (fixed at the start of the day) minus what you've spent
today. It moves the moment you spend, so it answers "can I spend more
*today*?" Overspending a day shows red; tomorrow's allowance
recomputes and absorbs it. Under each figure one short line says how the
day stands ("of $40 today · nothing spent yet", "of $40 today · spent
$12", "over today by $8 · spent $48 of $40") — on the page at every width,
in the app and in the email. Every allowance is printed in whole dollars,
rounded down once on the server: a spend-at-most figure is a promise the
rest of the month must keep, so the tile, the day line, the recovery
sentence and the text message all name the same dollar. A category with nothing to hand out today
and nothing spent today folds to one line — its name, "$0 today" and
its daily note — instead of a big $0 over an empty bar. At phone width each row is one line — the name and what is left (or
"over by $X") — over its bar. The bar is day-scoped — fill = today's
spend against today's allowance, with overspend striped past the
budget divider; there is no plan tick because the day is the unit.
The month gauges (with their plan ticks) live on the Monthly budget
page. Under them one line says which money is not counted: "Money sent
by Venmo or Zelle and cash withdrawals are usually not counted as
spending. To count one, open it and give it a spending category."

The daily rate — (month budget − spent before today) ÷ the days left,
today included — still drives every number (for a ledger that began
this month, the month budget is its paced share), but it only speaks up when it changes: a tile
whose allowance drifted from the plan says so in prose ("daily reduced
from $61 to $52"). A move too small to change the printed dollars says
nothing, so an untouched plan is never called reduced. A reduced daily also says how to get the old one
back — "skip 3 days of spending and the daily is back to $61" — or,
when the month can't get there, says so. Hold the stated daily and the
month lands on budget.

Hit the daily, end the month on plan — that's the whole game.

## Pinned bills


Bills flagged "pin to Today" (Bills page, edit a bill) get their own
rows under the categories, in the daily email too. An envelope pin shows
what its pool has used of itself this month (or this year, for annual
pools) — "used $X of $Y this year", the pair every place that names the
pool prints; a
fixed pin shows what's still to go out and its next due date, loud
when overdue. See the Bills guide.

## The Why block

Only when you're **over plan** (or over budget), a Why section —
**Biggest spends** — appears with the lines
behind the number and names the drivers with dollars: top merchants in the
bucket that's running hot, envelope overflow, and charges that look
like a bill but land beyond its schedule. Custom budget categories
running over their own plan are named too. Open "by category ▸" and
each category gets its own line, plus — while days remain — a way back:
the most you can spend per remaining day in each bucket and still end
the month inside its budget ("To get back on track over the 14 days left:
spend at most $18/day on Food"); a bucket
already through its budget is named as a $0-a-day one. On or under
budget there is no Why — the verdict speaks for itself. Each "by
category" line is headed by its bucket's name, and that name opens the
same rows its tile does.

Every category and bill name on Today — the Food / Everything else
tiles, the Monthly budget rows, the Why's category lines, the pinned bills
— opens the rows behind its number: the category's transactions for
this month, or the bill's history. The Monthly budget card's **Bills** row opens
the month's bill payments, and the **Envelopes** row the charges your
pools took. Plain text at rest, a button on hover
or a press on the phone.

## Detail's three rows

On the Detail face the foot of Today is up to three rows, each one line
with one figure, each opening the full card on a page of its own:

- **Savings goals — 2 of 3 on track ›** counts the goals that have a
  target date (a funded one is on track). With none dated the row is
  just its name. With no goals at all it reads "Savings goals — none
  yet, add one ›" and opens Budget — for anyone who can edit; a viewer
  sees no row. Goals that are only a plan, with no account to measure,
  have no progress to show, so a household with nothing else has no
  row either.
- **Monthly budget — $340 of the month's $900 left · 9 days left ›**
  is the month's remainder in the same words the sentence uses.
- **Cash timeline — low point $1,200 on 06/19/26 ›** is the lowest
  balance ahead with your usual card payments; "waiting on your balance"
  or "link checking to see it" when there is no forecast yet. On a
  past day there is no cash ahead to describe, so the row reads
  "activity 06/07/26–06/08/26" and opens that day's recent activity.

The pages are **Savings goals**, **Monthly budget** and **Cash
timeline** — the same names on the web and in the app. Each shows the
day you were looking at: step back to a past day on Today, open
Monthly budget, and you get that day's card. In the daily email, which
has no pages, the same three cards follow the hero as before.

## The plan, in one line

The top of the **Monthly budget** page shows the month's plan as a flow —
**in → bills → to spend → saved → spare** — with a link to the
Budget page, which owns the detail (income, per-category budgets,
carve-outs, the savings plan). Every figure on the line is the plan's
own: **bills** is the monthly average of the year's bills (a $600 annual
premium counts $50) and **to spend** is the budgets as set, so the line adds up to what is **spare** in every month — or to
"$200 short" when the plan assigns more than comes in. Beside the bills, a month whose schedule
is well away from that average says so and gives its own bills —
"monthly average; this month lighter: $940" or "monthly average; this
month heavier: $1,420" (nothing within $100).
What this month's bills actually come to is the Bills row of the Monthly
budget card. The "saved" step appears only when you
have a fixed savings plan; a sweep-mode goal sits beside the chain as
its own short sentence ("sweep up to $X — $Y available so far this
month").

The **Savings goals** page — and the card in the daily email's detail
face — shows each goal's progress.
A goal with a target and a date reads *on track for MM/DD* or *behind
for MM/DD* against its schedule (the Budget guide has the rule); one with
a target and no date reads *~MM/DD at the current rate*; one with no
target reads what the last 3 months saved (*$1,000 in the last 3 months*).
A goal with no account is a plan only and shows just its plan; one with
match words but no account says "match words need an account — pick one
on the Budget page", because without an account it cannot be measured.

## Monthly budget

Every budget line as a gauge of its own budget: green is posted
spending, light green is what's still to come, amber is a bill that's
due but hasn't posted, and anything past the budget divider renders
striped (hover a segment for what it means; the email, which has no
hover, keeps a one-line key). A red segment means the line is past its plan so far but still inside
its budget. The words beside each spending line
read against where it should be by today — "$270 over plan so far", "$120 under
plan so far" or "on plan" — the same basis as the verdict's "more than planned
by today", and the dollars beside the lines add up to the **Variable
spending** line's, which is the verdict's own figure. The **Bills** line
reads posted / what the month's bills come to (posted plus still due),
with the one still-due figure the cash tiles subtract beside it — "$450
still due", and "over plan by $X" once the bills that posted came to
more than the plan — and "posted $X · $Z awaiting · plan $Y" in its
caption, the awaiting part (the amber of its bar) being bills due
already and not yet posted. **How this adds up**,
under the row, opens a small table: what was paid, what is still due,
and what bills that posted left under (or over) their plan — each with
its + or −, adding up to the plan. The Bills row is the bills with a
due date; envelopes, monthly and yearly, are the **Envelopes** row just
under it: what the pools paid out this month of what they held, with
"$Y still expected this month" in its caption while the month runs —
the envelopes half of what the month still owes — and "set aside in the
plan $S", the plan's monthly share of the pools. The two differ from
the bar's right figure on purpose: a yearly pool's bar holds the rest of
its year, while the plan sets aside a twelfth of it each month. **Each pool**, under
the row, lists every pool by its own figures ("used $410 of $960 this
year") and ends with what the plan sets aside for them each month. A
pool paid in one go reads as a full bar, never as over; a charge past
a pool reads "$Z past the pool this month, counted in spending" and is
counted once, in Food or Everything else — $Z is exactly what was
counted there this month. The Year lens says the same for the whole
year ("$450 past the pool in 2026"), and a pool resized during the year
is a line of its own there.
The plan line's bills leg is the bills and the pools together, as a
monthly average ("bills & envelopes" when you have a pool). A bill still unpaid from last month is in the still-due
figure but in none of this month's plan, so the table lists it below
the total, with its month and year ("Late from Aug 2026"). A
non-monthly bill already paid this month is listed at what it cost and
marked paid ("annual, paid"). Plan-only lines with nothing
measurable (a savings plan without a destination account, spare money)
fold into a footnote instead of drawing empty bars.

## Cash: quiet until it matters

Cash warnings have one home — the lines behind the number, under the
**View** switch — and three states:

- **OK** — no cash line at all. Silence is the signal.
- **Tight** — one calm line: "Cash is tight — $X left until your next
  paycheck (06/14/24) if you paid off all $Y on your cards and the bills
  due before then" ($Y is the card debt the cash card shows, pending
  charges included; with nothing on your cards it ends "after the bills
  due before then"). When the forecast is what runs low, it reads "Cash
  gets tight around 09/16/26 (low $150)", or, when it goes below $0,
  "Cash runs out around 09/10/26 (low −$640 on 09/16/26)". The chart
  marks the same day ("runs out 09/10/26").
- **Critical** — a red block that says what to do ("Short $2,100 by
  07/16/26 — cover it from savings, or slow spending to $X/day"; when
  checking is short today, "Short $X today if you paid off all $Y on your
  cards and the bills due before your next paycheck (06/14/26). …").
  The lines that stop at the next paycheck name its date.
- **No paycheck scheduled** — neither line appears. A forecast that
  counts no income always runs short, so Today asks instead: "Add your
  paycheck under Bills & Income to see what's left to spend" (or that
  your income is switched off there). An ask is something to do, so it
  is the next-thing row under the number, and opens that page.

## The cash timeline

Cash lives in one card, on the **Cash timeline** page (Detail's third
row opens it; the card scenario picker and "all events" are that page's
own controls): **checking now**, **card debt**, **paychecks
still due** (the paychecks your income series still have due this
month, each at the size of its series' regular check (the latest
deposit, less a bonus that came with it), with up to three of the
dates; a paycheck already posted as pending counts as landed, not still
due), **checking at month end**, and the forecast's **low point**, over a
60-day chart. **Checking at month end** is the balance the cash timeline
ends the month on — the forecast's realistic walk on the month's last
day, "after this month's bills, paychecks, card payments and spending as you usually do" — and the timeline carries that day as its own
**checking at month end** row, so the tile and the row are one figure.
Under it a line says what is still on your cards that day and when the
next card payment after the month comes ("with $1,240 still on your
cards then · next card payment $1,180 on 08/03/26"). Without an
income series that is switched on under Bills & Income the note under it
says the figure counts no paycheck, and why: "no
paycheck set up — add your income under Bills & Income and this counts
it"; or, when your income is a budgeted amount rather than a schedule of
paychecks, "your income is budgeted, not scheduled — this counts no
paycheck"; or, when your income series are all switched off, "your
income is switched off under Bills & Income — this counts no paycheck".
Bills and paychecks stop at the same month end: on the month's last day a
bill or paycheck due that day and not yet posted still counts, while one
due on the 1st belongs to next month. A bill from last month that has
not posted yet stays reserved — in this figure, the forecast and the
headroom — for as long as a payment could still be that bill's (its
matching window), so the number does not jump by the bill on the 1st
and then drop again when it posts. Below it, one
chronological table: the month's paid bills and your recent
transactions, a **TODAY** divider, then every scheduled event —
bills on their due dates, envelopes spread evenly, paychecks on their
cadence, card payoffs — with a running balance (the balance column
appears only once checking has a balance to walk from; until then
Today's next-thing row asks you to set it); an event due today or
tomorrow is dated **today** or **tomorrow**. Events show through
the forecast's low point; the rest sit behind an "all N events"
control (the email says how many more there are instead). Paychecks are
matched to the ledger the way bills are: a deposit that has already
posted is in today's balance and is not walked in again on payday, and
a paycheck that is late is simply not projected — unlike an overdue
bill, it is never re-dated to tomorrow. Payday itself is the one
exception: a paycheck due today that hasn't posted yet is walked in
tomorrow, since the walk starts tomorrow, while its line in the table
still names today.

A paycheck that has stopped arriving leaves the forecast. That takes
evidence the money stopped, not just a quiet feed: at least two of its
paydays have passed with the account it lands in still being read, and
no deposit since could be the same check under another name or amount.
A pay pattern with a break about a year earlier (a school-year salary in
its summer) is not counted as stopped. The page names it under the
forecast: "Harbor Payroll has not arrived since 04/10/26, so it is not
in this forecast — turn it off on the Bills page or it will be expected
again when it returns." On the phone this line stays in view, above
**About this forecast**.

Money moves on bank business days. A payday that falls on a weekend or a
US bank holiday is walked in on the business day before, the day a direct
deposit usually lands — unless your own deposits show that the last time
it happened the money came the business day after (or on the day), in
which case the forecast follows them. A bill due on a weekend or holiday
is walked out on the business day after, when an automatic debit posts.
Only the forecast moves: Budget still counts a paycheck in the month it
pays, so a check due Saturday the 1st is next month's income there while
"checking at month end" already holds it on Friday the 31st. The calendar is
the US one; outside the US, only weekends and US holidays move dates.

The forecast spends as you usually do: your everyday spending (Food,
Everything else and their carve-outs) over the last 60 days, per day, so
the 1st of a month is an ordinary day and one heavy week moves it only by
its share of the 60. A ledger younger than 60 days is read over the days
it has; under a week, the forecast spends your plan's daily figure. A
charge your bills now cover is walked as that bill, never as pace. It
leaves out a large one-off purchase — at least $200, at least five times
the window's median day — so one furniture order is not spent again every
day for two months. A pending charge is judged like a posted one. A
merchant's charges in the window count as one purchase (a small
diagnostic before the repair, a deposit before the delivery), as long as
one charge carries most of it; a shop you visit every few days stays in
the pace. The merchant must have no habit: a charge there before the
window of a third of the purchase or more in the last six months, or two
in the last year, keeps it in the pace. The sentence under the chart says
the rate and what it leaves out ("The forecast spends $125 a day on
everyday spending — your last 60 days, less a one-off charge: … — plus
$33 a day of envelope money"): the envelopes' money is spent beside the
everyday pace. The verdict,
the tiles and "running $X/day" still read this month alone: they say how
the month is going, and still count a one-off, since it was spent.

Most of what you buy goes on cards, and a card's charges leave checking
when you pay the card, not on the day you buy. The forecast times them
three ways, and one switch above the chart picks which one the chart and
the timeline show; the low point of all three sits side by side above it:

- **Your usual** (the default, and the one the cash warning and "left at
  month end" read) — each card is paid the way your own payments show.
  If you usually pay your cards within a few days after payday (most of
  your card payments over the last six months), the forecast does the
  same: the business day after each payday it pays every card off when
  checking can cover it and keep what you usually keep after paying them,
  and otherwise waits for each statement's due date. Otherwise:
  A card you pay about two weeks after you buy is paid about two weeks
  after each charge, never later than the due date of the statement the
  charge is on; a card you pay at its due date (by autopay, say) is paid
  at its statements' due dates. A card whose balance you carry from month to
  month is paid what you have been paying, on the days you usually pay it,
  and the rest stays on the card; a payment you already made for that day
  is not taken again, and one that is late stays in the forecast for about
  two weeks. A card with too little history (two
  months of activity, two payments, $300 of charges in the last 90 days)
  is read as paid at its due dates. A sentence under the chart says how
  long card spending takes to reach checking on each card.
- **Pay all cards today** — every card is paid off in full tomorrow at
  the latest (a payment already on its way is not paid again), then
  everything goes on as in "Your usual": can you afford to clear every
  card right now? Its low reads "If you paid every card off today, your
  low would be …".
- **Pay on the due date** — every card paid in full at each statement's
  due date: the latest you would pay.

Money you move between your own accounts by hand — into savings, back
from a brokerage — is not in the forecast. When at least $500 went that
way out of checking, or came back into it, over the last 60 days, a line
under the chart says so and how much ("Transfers between your own accounts
are not in this forecast unless you set one up as a bill — over the last
60 days they moved about $1,200 out of checking.", or "… about $4,000
left checking for your other accounts and about $3,800 came back."). A
bill you set up to pay one of your own accounts is walked like any bill.
A savings plan you set up is in the forecast too; while one is, the line
is not shown.

When your bank moves money to savings on its own — a set amount after
each paycheck, or at the start of each month whatever checking holds
above a set balance — and it has done so at least three times in a row,
the forecast moves it too, and a line says so: "This forecast includes
your usual $310 transfer to Willow Savings after each paycheck." or "This
forecast includes the transfer to Willow Savings at the start of each
month of what checking holds above about $1,900." The money is still
yours in savings; it is just not in checking. The first paycheck or month
start that passes without the transfer takes it out of the forecast
again. A transfer to another checking account is not counted this way,
and neither is one to the account of a savings plan you set up (the plan
already is). While a transfer like this is counted, the line about other
transfers between your own accounts counts only the rest ("Other
transfers between your own accounts are not in this forecast …"). On the
phone the line is under **About this forecast**.

If you are paid in many small deposits with no set day or amount —
delivery or rideshare payouts, freelance work, tips — that no paycheck on
the Bills page covers, the forecast counts that income at its slow pace:
what a slower four weeks has brought over the last 16 weeks (one stretch
of four weeks in five brought less). It is added at the end of each week,
and a line names it: "This forecast counts your irregular income from
Corvid Tutoring and Pebblebrook Deliveries at its slow pace: about $1,800
every four weeks, where a usual four weeks has brought about $1,800." A
payer counts once it has paid you in at least 6 of the last 12 weeks,
so a tax refund or a one-time payment is never counted this way. A payer
that goes quiet drops out once it has been silent longer than it usually
is between payouts (one skipped payout is allowed, and never more than
four weeks of quiet).
A small side income beside a salary is left out, and so is a payer that
pays the same amount on the same schedule every time — that is a
paycheck: add it on the Bills page. While a paycheck you set up has
missed its last payday, nothing is counted as irregular income, in case
the paycheck is arriving under another name. On the phone the line is
under **About this forecast**.

A bonus or commission that has come on top of your paycheck about every
three months, at least three times in a row, is counted too — at half
its usual size, five days after it usually lands, and marked as an
estimate on the timeline, because a bonus can come late, smaller or not
at all. It is found even when your employer pays it under the same name
as your paycheck: an extra deposit in a month that already had its
paycheck, one clearly not the size of your check, or a bonus paid inside
the payday deposit itself (a check well above the plain checks before
it, about every three months). A paycheck that simply came a few days
early or late, a raise, or a last check with a payout, is never taken
for a bonus. A line says so: "This forecast expects about $1,800 from Acme
Bonus on 08/23/26: half its usual size and a few days after it usually
lands, since a bonus can come late, smaller or not at all." Once it
lands (pending, or posted) it is in your balance and is not counted
again. If that day passes without it, it leaves the forecast until the
next one arrives, and for two weeks a line says so: "The bonus this
forecast expected from Acme Bonus around 07/04/26 has not arrived;
it is no longer counted." In "Why it missed" an expected bonus has its
own line, Bonus.

Irregular income already in today's balance — pending, or posted today —
comes off the first weeks the forecast adds, so it is not counted twice.

Income the forecast only estimates — irregular income at its slow pace,
an expected bonus — is drawn on the chart, but the cash warning and the
low points quoted for each view are worked out without it. If that income
is what would keep you above $0, the warning still shows and says so:
"Cash runs out around 08/25/26 (low -$550 on 08/25/26) unless the
expected bonus from Acme Bonus arrives."

Under each low point, a line says what that view still has on your
cards that day ("with $2,950 still on your cards then"): paying at the
due date keeps more in checking only by leaving more on the cards.

On the phone the card keeps to the figures and the chart: it shows the
low of the view you have selected, and the sentences about how the
forecast is made — what the month-end figure counts, the daily pace, the
heavier month, how you pay each card — open under **About this
forecast**.

Every view marks each card's statement due dates on the chart ("Harbor
card due"), whenever that view pays the card; hover a due date to see
what that view still owes on the statement then, or "paid".

Beside each balance in the list, **after card balances** is checking
less everything owed on your cards that day — the most cautious measure.
When your usual pattern stays above $0 but this does not, a quiet line
says so: "On <date> your card balances would be about $X more than your
checking — you could not clear every card that day."

The forecast's daily spending splits by where your last 60 days of
spending were charged: the part you spend from checking leaves that day,
each card's part is charged to the card. A bill you pay with a card (the
card that paid most of its last three payments in the last 400 days) is
listed on its day as "… — on <card>" and leaves checking with the card's
payment. Card spending the chart's last day still owes is not dropped:
a line under the chart says how much is paid after it ends. Hover a day
on the chart to see every scenario's balance that day.

A bill whose amount moves with the seasons (a power or heating bill paid
monthly for well over a year, whose amounts vary) is walked at last
year's amount for that month, scaled by how this year's last three months
compare with the same months last year — "Acme Power (estimate)" on
the timeline. Set the amount by hand on Bills and your figure wins for 60
days. Only the forecast uses the estimate; Bills, Budget and the
still-due figures keep the bill's amount.

A paycheck that changed through last year — lower in January while
benefits and taxes reset, higher once a yearly maximum was paid — is
walked the same way this year: with more than a year of deposits, a
coming paycheck is today's amount scaled by how last year's check at that
point in the year compared with last year's check now (by no more than
15% either way), when last year's change held for at least two checks in a
row — or, for January, when a steady paycheck's first check of last year
came in 3% to 10% under the checks before it, even for that one check. A small deposit from
the same payer (a reimbursement) is not read as a paycheck. A raise since
last year is kept. It reads "(estimate, from last
year's pattern)" on the timeline; Budget, the plan and "paychecks still
due" keep today's amount.

Beside each scenario the chart draws a dashed **heavier month** line:
the same walk with everyday spending a set share above the forecast's
pace — the share by which one 30-day stretch in five of the last year ran
above the pace the forecast had going into it, surprise purchases (a
repair, a trip) included, held between 5% and 100%; with under six months
of history, 25%. The legend says the share ("spending 32% above the
forecast's pace, as one 30-day stretch in five ran in the last year") and
the line under the chart its dollars a day. When your usual line stays
above $0 but checking after card balances, or a heavier month, would not,
a quiet line under the verdict says which: "Your usual pattern stays
above $0 (low …). On … your card balances would be about $X more than
your checking — you could not clear every card that day.", or "… A
heavier month … would take it to …". When the usual line itself goes
below $0, the cash warning speaks alone.

**The forecast checks itself.** Every night the app keeps what the
forecast said, and when each day it pointed at arrives it compares the
prediction with your real checking balance. Once there are enough results,
a line under the chart says how close it has landed ("Over your last 13
weeks, the 14-day forecast landed within $… of your real balance 4 times
in 5. Over your last 13 weeks the 30-day forecast was typically within
$…"), then how close the low it quoted has come ("Over your last 13
weeks, the low point the forecast quoted was typically within $… of your
real low, and your real low usually stayed above it."), and the shaded
band around each scenario becomes the forecast's own record: the range its past misses suggest. Until then the
heavier-month line stays, and for the first weeks a note says so ("The
forecast now checks itself against your real balance each night; the
first results show here in about 6 weeks."). Tap the line to see how it has done day by day and why
it missed on any day. See [The forecast's track record](forecast-record.md).

**Card debt** on the cash card counts each card's pending charges as well
as its posted balance, since they will leave checking too. A pending
charge is on no statement yet, so a card paid at its due dates pays it with the
card's next statement after the current one, not at the coming due date.
Once it posts it is in the card's balance instead — counted once either
way. The Debt page shows the posted balance, the one your issuer charges
interest on.

A statement you have already paid is not paid again: when your issuer's
last payment came after the statement was issued and covers it, nothing
leaves at the coming due date and the card's balance waits for the next
statement; a partial payment leaves the rest of the statement at the due
date.

If you pay a card by hand, the card usually shows the payment a few
business days before the money leaves checking. Until it does, the
timeline lists it as **Card payment on its way** and takes it out of
checking three business days after the card showed it (never before
tomorrow); once the payment appears in checking, the row goes.

These scenarios test the next few weeks' cash, so they pay each card off
in full. The longer question — when every card and loan is gone,
and in what order — is the Debt page's (see the debt guide).

Each card's **payment date** (a card paid at its due dates) is drawn on the chart as a dashed line
labelled with the card, so a step down in the curve says which payment
caused it. Only dates your card issuer actually reports are marked;
a card that reports none is still paid in the forecast — conservatively,
tomorrow — but gets no line, because a marked date nothing is known to
happen on would read as fact. Cards due the same day share one line.

If any account still sits at an unset $0 balance, the forecast hides
rather than present $0 as truth; Today's next-thing row says so instead
("Cash forecast is waiting on your balance", opening Accounts;
the daily email links it too, when the instance has a public https
address). Set real balances on the Accounts page and it appears.

The forecast starts from your checking balance, so with no checking
account linked (only cards, or only savings) there is nothing to start
from. The forecast and the cash warnings stay off, and Today's
next-thing row and the daily email say "No checking account linked" with a pointer to
Accounts (in the email a link to the Accounts page, when the instance
has a public https address) instead of reporting a shortfall against an account you do not
have. Link your checking account and the cash picture appears.

## On your phone's home screen

The mobile app ships a home-screen widget that shows the simple face of
this page: the one number left to spend today, the verdict, and the day
bar. The wider size adds the per-bucket chips. Tap it to open Today.

- **Same number as the app.** The widget is fed by the same door that
  composes the hero, in whole dollars, so it can never disagree with the
  page or the daily email.
- **Refreshes on the phone's clock** — about every half hour, and again
  whenever you open the app. When the last refresh is more than an hour
  old, or was fetched before today began, the widget turns grey and
  shows the time it was fetched, rather than a verdict that may no
  longer hold.
- **Its own credential.** The widget never touches the token behind
  your biometric lock. It gets a lesser one that can read only this
  glance (no balances, no transactions, no account names) and that dies
  with the phone's sign-in: revoke the device in Settings, change your
  password, or sign out, and the widget goes back to "Sign in".
- **Before you have a budget** it says "Set a plan" — like the page,
  it does not render a verdict on a plan you have not made.

Add it the way you add any widget: long-press the home screen, find
Oikonome, pick "Left today" (Android) or the small or medium size (iOS).

## Gotchas

- A projected month-end number is pace, not fate — one big grocery run
  early in the month reads as a hot pace that usually cools.
- In a heavy-bill month the variable budgets may be automatically
  compressed so the month still breaks even (see the Budget guide);
  the card notes the scale, and the map's footnote lists the
  non-monthly bills that caused it.
- Totals, budgets and the map show spending as positive amounts; a list
  of single transactions (the Month view's Biggest transactions) shows
  money out with a minus sign. See the concepts guide for the sign
  convention.
