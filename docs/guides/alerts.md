# Alerts

Alerts answer one question: **what needs your attention today?** The same
list renders in several places — the one-line **N things need you**
row at the top of the Today page,
the **Needs you** section at the foot of the daily email, the **bell** in
the web header (its badge carries the count, coloured by the worst
severity, and opens the Alerts page), the phone app's Alerts screen, and
the Alerts page itself, which adds the full history and the dismiss
controls.

The Alerts page and the phone app's Alerts screen open on what needs
attention now — the live alerts, each with its link and its ✕ — and
nothing else. Everything else the log holds, resolved and dismissed
alerts included, waits behind **Show history** (the button counts the
lines it hides) and folds away again with **Hide history**.

The history says each thing once. A count that moves — "19 proposed
recurring changes", then 18, then 17 — is one line with its latest
wording, and so is one bill's amount drifting more than once or one
connection going stale again. A charge alert is about one occurrence: the
same double charge or fee in another month (a subscription billed twice in
March and again in September) is its own line. A charge or bonus line
names its days with their year ("on 03/14/26"), so a yearly fee or bonus
of the same amount on the same day reads as that year's. Each line shows the first day that subject
was ever seen and the last (or "today" while it is live), and its link
opens the page where it is acted on: a charge's alert opens Transactions
searched for that charge (a double charge or a fee on its own days). The
**Connection**, **Bills**, **Merchants** and **Cash** chips narrow the
list; the AI model and script tokens sit under Connection.

In the email the alerts go only to **owners and members** — the people
who can act on them. A viewer's copy, and a copy sent to an address that
has no login on the household, carries no alerts at all.

## What can fire

Each alert has a severity — red (bad), amber (warn), neutral (info) — and
the list always sorts worst first.

- **Anomalies** (warn) — the "is something wrong?" watch. Three signals:
  a **possible double charge** (the same bank descriptor and the same
  amount, twice within 2 days, $10 minimum — pending rows are ignored,
  and two separate orders at a common price point don't count) and a
  **first-ever merchant** charging $200 or more — a merchant absent from
  your entire ledger history. Both scan the budget's own spend rows, so
  transfers and card payments can't false-positive, and accounts you've
  excluded from the budget are skipped. The third is a **fee or interest
  charge** that just posted ("Fee charged: …", "Interest charged: …" —
  an interest line says how long since the last one on that account),
  $1 or more; a refund of one says nothing.
- **Stale sync** (warn) — bank sync hasn't succeeded in the last
  6 hours, or has never completed. The never-completed alert points
  at the Accounts page; the stale alert reports the date of the last
  successful sync and warns the data may be stale. File-only installs
  with no linked connections are exempt.
- **Connection removed** (warn) — a **Plaid** connection that stayed broken
  for 30 straight days gets released automatically, and this alert asks
  you to reconnect it on the Accounts page (other connection types are
  never auto-removed). Only failures **you** have to fix (expired
  login, revoked consent) count toward the 30 days;
  institution outages and transient errors never cost you a re-link.
  The same alert fires when the bank connection **no longer exists at
  Plaid** (the bank or the aggregator dropped it), and when an operator's
  add-on releases an account's connections.
  The alert stays until a live connection to the same institution
  exists again. Self-hosted installs can change or disable the window
  with `OIKONOME_PLAID_REAP_DAYS`.
- **Source failover** (warn) — a linked account's serving source went
  down and its backup took over (see the Accounts guide). The alert
  lands on the Alerts page and, once each, in an email and a push
  notification; data keeps flowing from the backup while you fix the
  primary.
- **Investment funding** (red) — money moved from an investment
  institution into checking this month, i.e. spending covered by
  selling investments. Shows the month total and year-to-date. A single
  transfer of $15,000 or more is reported separately (info) as a
  one-time asset purchase, never in the shortfall figure. A payroll
  deposit far above your normal paycheck is flagged as a **bonus**
  (info) and excluded from all budget math.
- **Awaiting reimbursement** (info; warn once the oldest charge is
  45+ days old) — count and the amount still owed, net of partial
  receipts already recorded. Points at the Reimburse page (see the
  Reimbursements guide).
- **Smart categorization failed** (warn) — the nightly categorization run
  reached the model backend and got nothing back: the model was removed
  from the server, the endpoint is unreachable, or every call timed out.
  It names the date and the error, counts the merchants and store orders
  waiting on it, and points at the System health page (its **Smart
  categorization → last run** row carries the same verdict); on a hosted
  instance, which has no health checks to open, it points at Settings →
  Advanced → AI. Nothing else
  would tell you — the work simply stops — so this alert exists to make a
  silent backend loud. It clears on the next run that produces answers.
- **Bills housekeeping** (info) — a nudge to run the recurring-bill
  finder when transactions exist but no bills are tracked, a count of
  proposals awaiting review, and a note when a bill's amount drifted
  and was auto-updated (see the Bills guide).
- **1099 mark to place** (warn) — payments you marked for a 1099 turned
  out to come from differently named payees, and the mark was not moved to
  any of them. Mark the right payee on the Business page and the alert
  clears.
- **Merchant pairs** (info) — "N new merchant pairs look like one merchant"
  when the nightly pass finds names it would offer to merge. The count is
  the pairs that pass found, not every offer still waiting (the Merchants
  page counts those); it links to the offers on the Merchants page (see
  the Merchants guide).

Alerts are **now-facts**: viewing a past day on the Today page shows
none, because they describe the present, not that date.

## Edge-triggered, not repeating

Alerts are built to say a thing once, not every morning:

- Anomalies only report when the newest transaction in the pattern is
  from yesterday or today — the same pair doesn't nag as the scan
  window slides.
- Amount-drift notes appear only the day the change happened.
- The log tracks each alert by kind + message with a **first seen** and
  **last seen** date. When the condition clears, the alert goes
  inactive — and any dismissal on it resets, so a later recurrence
  shows again. **Recurrence is news.**

Separately from the alert list, a broken bank connection sends an
**immediate email** — fired only on the healthy → broken transition
(and again on recovery), so a multi-day outage emails exactly once, not
every sync. For a Plaid bank it links to the Accounts page to re-link;
for an MX, SimpleFIN or Coinbase connection it says what to do instead,
since those rows have no fix button. Break and
recovery notices — along with source-failover and stale-collector
alerts — also go to any push channels you've enabled, except the devices
of a person who turned household push off for themselves. The **Alerts** box
under *Who gets which email* (Settings → Notifications) turns these
emails off for one person without touching their daily or report mail.
It is about email only: with it off for everyone, the alert still lands on
the Alerts page and still goes to your push channels.

A community-script collector whose **script token was revoked** after its
last push (a password change or reset revokes every token) gets its own
alert on the Alerts page, in the daily email and on the System health page, naming the
source and pointing at Settings → Advanced → Script tokens to mint a replacement — a
collector in that state is not stale, it is locked out until you do. If you
retired the script instead, follow the Script tokens card's link to the list
of data collectors and set its expected hours to 0: the alert goes away.

## Acting from the email

Each alert in the daily email carries a **mute ✕** link, and the section
above it lists the things the alerts point at that can be settled in one
tap: a **proposed bill** (Confirm bill / Not a bill — Confirm income /
Not income for a paycheck the finder spotted) and an **uncategorized
charge** from the last day or two, with a few likely categories to pick
from and an *other…* link into the app. Tapping a button opens a small
page that says exactly what it is about to do, with one button to do it.
No sign-in: the link is signed for the address the mail was sent to, does
that one thing only, and works for seven days. Filing a charge from the
email sets that one charge; it never writes a merchant rule (open the
charge in the app for that). A button whose work is already done — the
proposal decided from the app, the alert already cleared — says so and
changes nothing.

Buttons appear only when the instance has a public https address
(`OIKONOME_BASE_URL`); a LAN-only install gets the alerts as text.

## Dismissing

The ✕ on an alert hides it everywhere — Today, the email, and the
active list — **while its condition persists**. Once the condition
clears, the dismissal resets automatically. Today does not list the
alerts one by one: a single line says how many need you and shows the
most serious one, and tapping it opens the Alerts page, where each is
fixed or dismissed. Dismissed alerts keep their
row on the Alerts page with a **dismissed** pill and a **restore**
button. Dismissing is household-wide, and the owner or a member
can do it; a view-only login sees alerts but can't dismiss them.

## History

**Show history** on the Alerts page (and on the phone app's Alerts
screen) opens the log: up to 200 lines, one per subject, live ones
first, each in today's wording with the first day the subject was seen
and the last (MM/DD/YY, or "today" while it is live), its kind chip, an
**open** link to where it is acted on, and an **active** or
**dismissed** pill; a condition that has since cleared keeps its kind
chip with a **resolved** pill beside it. The filter chips — **all**,
**connection**, **bills**, **merchants**, **cash**, **dismissed** — sit
inside the history and narrow the log; they appear only while it is open. The
history keeps an alert for 400 days after it was last seen; an alert
still active is never dropped, and one that comes back after that is
news again. Each active alert also carries a link to the page that deals with
it: **Fix ›** for something broken (a dead connection, a funding
gap), **Review ›** for a queue waiting on your decision (bill proposals,
drift, anomalies, reimbursements). The phone app uses the same words.

## Gotchas

- Dismissal matches the alert's **exact message text**. When the facts
  change — a new charge joins the reimbursement total, the stale-sync
  date advances — that's a new message, and it shows up again on
  purpose.
- Accounts excluded from the budget can't fire anomaly alerts; a
  suspicious charge on an excluded card won't be flagged.
- The broken-connection email is not part of the daily strip and can't
  be dismissed — it fires once per break and once per recovery, driven
  by the connection's status change itself.
