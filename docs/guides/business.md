# Business tracking: keep an entity's money separate

Run a business — an LLC or sole proprietorship — alongside your personal
finances, with the entity's money kept genuinely separate rather than
mixed into your personal ledger.

Find it on the **Business** page. The **Business** tab in the main
navigation, just above Accounts, appears only once a business exists — most households never
run one. The first entity is created through the **Business wizard**
(Settings → App & display → Setup wizards, or the **Set up a business** card that the
`/business` page shows while it is empty); it walks you through naming
the entity, assigning its accounts and the start-up costs step — costs
dated before the start date count as start-up costs, and any
transactions you flagged as business can be imported there — and
the tab appears as soon as it saves. Until accounts are assigned the
page keeps a **Continue guided setup** link to finish; it picks up the
same business rather than starting a second one. An account that already
belongs to another business is not offered there: unassign it on that
business's **Settings** tab first.

The page has its own row of tabs: **Overview** (the handful of numbers
an owner actually checks), **Review** (the Schedule C queue), **Books**
(P&L, balance sheet, owner equity), **Tax** (set-aside, year-end
package, estimated taxes, contractors, compliance), **Receipts**
(capture and the mileage log) and, pushed to the right, **Settings**
(details, accounts, tax reserve, members, archive).

## Declare your business

Add an entity with its name, structure (single/multi-member LLC, sole
prop, S-corp), state, EIN, formation date, and the date it began
operating. The **EIN is encrypted at rest** — only its last four digits
are ever shown back. You can run more than one entity. Under its
**Settings** tab you can also list **members** (name, ownership %,
manager, and **this is us** on the member this household is — the
estimated tax then shows that member's share by their ownership %, and
the capital account shows that member's own account; the mark applies once every member has a
share and the shares total 100%, and a business has at most one such
member), and under **Tax** set an **income-tax rate %** and
**home-office sq ft** that feed the estimates below; the API additionally
accepts a registered agent and a fiscal year end (`MM-DD`). Both are
printed in the continuity packet; the books themselves are kept by
calendar year.

## Hard separation — the point

Assign a **whole account** to the entity (a business checking or card)
and every transaction on it becomes business money. For a one-off
business cost paid on a personal card, flag it on the Transactions page,
then **import your flagged transactions** into the entity from the
Business page — flagging alone is just a tag until it's imported.

Once money is assigned to a business, it **leaves everything personal** —
your daily verdict, Today page, the morning email, budgets and envelopes,
allowance, spending and cash-flow reports, net worth, and the cash
forecast. That's the whole "don't commingle" story, enforced in the
software. The one place you still *see* it beside personal money is the
Transactions page: a business account's rows are listed there, each with
a pill naming the business, so its history is one tap from the Accounts
page — but they never count toward the page's totals or day subtotals.
The **more ▾** filters can narrow the list to household only or business
only.

- **Combined view** — a checkbox that brings business + personal back
  together in every view when you want the full picture.
- **Archive** is how you remove a business you've closed (or stopped
  tracking). It's never destructive: the entity goes read-only and drops
  out of active use — no new assignments, no future filing deadlines —
  but **every record is kept**: its books, equity ledger, mileage log,
  1099 vendors, compliance entries, and transaction assignments all stay
  readable, from the collapsed *Archived* list on the Business page. You
  can **restore** an archived business any time. Tax records carry
  retention obligations, so this is the removal you almost always want.
- **Delete forever** exists only for a business created by mistake, and
  only the household **owner** sees the button (archive and restore are
  open to any editor). It asks you to type the entity's exact name (checked by the server, not
  just the screen), tells you exactly how many records will be destroyed,
  and then permanently deletes the entity and everything recorded under
  it. Its accounts and transactions are never deleted — they return to
  personal.

## Owner equity

Capital contributions, owner's draws and distributions, and
reimbursements are their own classes — they hit the entity's **capital
account**, never spend or income. The capital balance is contributions
plus retained earnings (cumulative net operating income) minus draws
and distributions — the page spells the sum out beside the figure. With
a member marked **this is us**, the page also shows that member's own
capital account: the contributions, draws and distributions recorded
against them, plus their ownership share of the retained earnings.
Movements that name no member are split by ownership, so a sole owner's
account is the whole capital account. A business cost paid on a personal
card or account counts as money you put in: unless a contribution or a
reimbursement is already recorded for it, it joins the contributions by
itself, and the page says how much of them is costs paid personally.
Nothing is written for it — delete the charge, move it back to the
household or record a reimbursement, and it drops out again.

Money you move between your own accounts and the business's — a transfer
into the business checking, or out of it to you — is not business income
or expense. The Books list leaves it out; Owner equity lists it under
**Money you moved in or out**, each row with a one-tap **Record as a
contribution** or **Record as a draw** at the row's own amount and date
(or *recorded as a …* once it is).

A contribution, draw or distribution you enter by hand under Owner
equity may be the same money as one of those transfers — or it may not:
a computer you gave the business is a contribution that never passed
through a bank. When one you entered and a transfer have the same
amount to the cent, the same direction and dates within five days of
each other, Oikonome counts them once and asks:

- on the transfer's row, *Is this the contribution of $… recorded for
  MM/DD?* — **Yes, same money** links your entry to the transfer;
  **No, other money** keeps your entry apart from every transfer for
  good and records the transfer as well, so both count;
- on your entry's row, when the transfer was already recorded with the
  button, *Counted once: the transfer of MM/DD was also recorded as a
  $… draw. Same money?* — **Same — keep this one** keeps the entry you
  typed (with its kind, date, member and note) and removes the one the
  button made; **No, other money** counts both.

Until you answer, the figures already count the money once, the way
"same" will leave them (a greyed *Not counted* entry is the exception,
below: it waits for your answer), and the capital figure says how many questions
wait (*· 1 question*). When the two dates fall in different years the
question names both and says which year the money counts in: the date
you typed. The same question appears under the form right after you
save an entry that matches. To undo **No, other money**, delete the
entry and record it again. If a transfer you answered **Same** about
later leaves your books while your entry stays — its account's data
deleted, an import undone — what happens depends on the transfer. One
that was on the ledger when it left was money that moved: your entry is
an ordinary entry again and goes on counting, and it waits for that
transfer: when a matching transfer comes back you are asked again, but
it is never taken for a repeat of another transfer you already recorded. One the bank had already
withdrawn was money that, as far as the books can tell, never moved:
your entry is kept on the list, greyed, with a line that begins *Not
counted: its transfer is no longer on the ledger.* It stays out of every
capital figure. When a matching transfer is on the ledger you are asked
whether it is the same money, and the entry's line reads *Not counted
until you answer whether it is the same money as the transfer that
matches it.* It counts once you answer **Yes, same money**; **No, other
money** records the transfer and leaves the entry greyed. If the money
did move some other way, delete the entry and record it again. After an
upgrade, entries an earlier version removed along with their transfer
may reappear the same way, greyed and not counted. When the bank
withdraws a transfer that an entry was already recorded on (with the
button, or by answering **Yes, same money**), that entry stops counting
too, and the capital figure says so: *1 record's transfer was withdrawn
by the bank — delete it, or record the money again when it arrives.* No
question is asked about it; only you can settle it. A transfer between two of the
business's own accounts, and paying the business card, are neither
income nor expense either. A
business cost you paid personally can be **capitalized** (recorded as a
contribution) or **reimbursed** (the business owes you back) — both keep
the books straight. Do it right from the **Transactions page**: open any
expense's category menu and pick **capitalize (owner contribution)** or
**reimburse from business** under your business; the transaction moves
to the entity and the equity movement is recorded in one step.
When the charge itself leaves the ledger — an import undone, an account's
data deleted, a wallet or plan unlinked — its capitalized or reimbursable
movement goes with it, with a line in the activity log saying what was
removed, so importing the charge again and booking it counts once. A draw
or distribution that merely names the charge is an entry of its own and
stays (greyed and not counted, as above, when the bank had already
withdrawn the charge).
Movements recorded before deletes took them along may have lost their
charge and still count; when the household has any, the owner sees one
line at the top of the Business page with the count and a link to the
**Unlinked capital** list, where each one can be removed by hand — see
[troubleshooting](../troubleshooting.md#unlinked-capital).

## Books, P&L, and Schedule C

Each business transaction sorts into one of three buckets:

- **Organizational (§248)** — the cost of *creating* the entity (filing
  fees, legal).
- **Start-up (§195)** — other costs before you opened. The app shows the
  first-year deduction — up to $5,000, shrinking dollar-for-dollar once
  total start-up costs pass $50,000 — and the remainder that amortizes
  over 180 months. Anything dated before your business start date lands
  here by default; move filing and legal costs to organizational
  yourself. The first-year deductions of both buckets belong to the year
  the business began. A refund is matched to the same merchant's charge
  in the year before it and nets against that charge's bucket, except
  that a refund of an organizational or start-up cost arriving after the
  year the business began counts as operating in its own year; with no
  such charge it is bucketed by its own date.
- **Operating** — ordinary post-open expenses, tagged to a Schedule C
  line.

A cost nobody has put in a bucket yet counts in its default bucket (by
its date), and the Books row says so: "Operating (not chosen)". Picking
any bucket, the same one included, makes it a choice.

The **Review** tab is the **Schedule C review** queue: every business
transaction without a line yet, with a suggested bucket and line you
accept or override one row at a time; it says "Nothing to review" when
the books are caught up. A suggested line comes from your own earlier
line for the same merchant in this business (marked **learned**) or,
failing that, from the kind of business the merchant is — its card-network
merchant code when the bank sends one, else words in its name or website —
with the kind named on the badge ("software and hosting"). The bank's own
category never suggests a line; with neither source, there is no
suggestion. An operating expense's line can also be picked
on its row in the Books list, and a row that already has a line keeps
the picker there: choose another line to change it, or **clear line**
to take it off (an operating row returns to the review queue).

**Loan payments.** Only the interest of a loan payment is a business cost;
the rest pays the debt down. Your bank does not say how a payment splits,
so a loan payment in the Books list has a small **Interest** box: type the
interest from the lender's statement (0 when the payment was all
principal) and save. The row then reads, for example, "$210.00 interest,
$1,040.00 principal", and the P&L, the tax estimate and your capital account
count the interest alone, on the line **Interest** unless you chose
another. Clear the box to take it back. Until you enter it the whole
payment counts, the row says **includes principal**, and every figure it
is in says how much of it is loan payments. A payment that comes back
reverses what was counted for it. Banks sometimes file a returned payment
as something else, such as a bank fee: it then comes off your costs in
full, principal included, and the P&L says so. If it is the loan payment
coming back, change its category to **Loan Payments** on the
Transactions page. For a mortgage, enter the part you can
deduct. A lease your bank calls a loan is a cost in full: give it the line
**Rent or lease** and nothing is flagged.

The **P&L** shows revenue versus categorized expenses, the equity
summary, and a CSV export your CPA can consume. Its operating lines are
Schedule C lines only: an operating cost with no line yet is summed under
**Uncategorized — needs a line**, never under a bank category. In the
ledger CSV every row's Schedule C column says what the row is — its line,
*Organizational cost (§248)* or *Start-up cost (§195)* for a capitalized
cost (never its line as well, so it cannot be deducted twice), or words
such as *Owner contribution* or *Transfer between business accounts*. A refund from a vendor
reduces that vendor's expense rather than counting as revenue, and the
CSVs carry the net amounts; their last column, **Counted as cost**, is
what the P&L adds up (for a loan payment, its interest). A charge a client or the household paid back
through a reimbursement link counts only for what was not repaid.
Income and self-employment tax paid out of a business account (and a
refund of it) is the **owner's**, not a business expense, so it stays
off the P&L and out of the 1099 list; it counts instead as estimates
**paid** on the Tax tab's Set aside card (a January payment counts toward
the year before, since the fourth estimate falls due then). Give such a
payment a Schedule C line yourself if it really is a business tax. These figures are
informational — Oikonome categorizes and exports; your CPA decides the
tax treatment. The CSVs — including the itemized expense CSV on the
Receipts tab — and the year-end package are the household owner's to
download, like every file that carries the ledger; a member or
view-only login is not offered the button.

## Self-employed tax hygiene

For freelancers and single-member LLCs, the pieces QuickBooks Self-Employed
is known for — kept lean:

- **Estimated taxes** — from your net profit the app estimates self-employment
  tax (Social Security capped at the wage base, less the W-2 Social
  Security wages — box 3 — of the person the business belongs to (only
  a W-2 whose person was said is counted: one an older app filed under
  the primary earner without asking is not counted until you press
  **Confirm whose** beside it under **Stored tax & income documents** on
  the Import page, and the line says how many are waiting). Set
  **Whose business** (Primary earner, Spouse or Not set) in the business's
  **Edit details**; for a partnership it is the person who is the member
  marked **this is us**. Only the year's own W-2 counts: it arrives the
  next January, so during the year the regular paychecks that person
  has already received count instead — but only pay you said has Social
  Security withheld. Beside the estimate each of the year's paychecks
  asks **Is Social Security withheld from this pay?** (pensions,
  benefits and some public-sector pay are not): **Yes — the primary
  earner's job pay**, **Yes — the spouse's job pay** or **No**. Each
  shows the payer (and, when one payroll processor pays for two
  employers, which employer it pays for), the account, how often it
  arrives and the usual check. Pay the bank describes in more than one
  way is one row that lists every description with its number of checks
  ("and 3 more descriptions, 5 checks" with **show all** past the first
  twelve), and the answer covers only the checks the row lists. When
  newer checks arrive under an answered pay, the row keeps its answer
  and says "2 more checks under this pay are not counted yet":
  **Count them too** lists them, and pressing it again counts them with
  the same answer. Pay that arrives every week asks instead whether
  **all of it** is one person's job pay — two people paid every other
  week, a week apart, look like one weekly paycheck. A household of two
  or more people also gets **two people's pay** as an answer of its own
  (it counts for nobody's wage base, and is Shared in
  [income by person](people.md#income-by-person)). A
  paycheck not answered, answered No, or arriving as two people's checks
  from one payer into one account counts for nobody, and pay still to
  come never counts, so the line says the estimate may be high. Once the year's W-2 is
  added and confirmed it replaces the paychecks (an earlier year's W-2
  is never used — a job may have ended). Until the
  setting is made, no W-2 wages are counted either, and the line says
  so. The line also says when the same W-2 was stored
  twice (W-2s with the same box 1 and no EIN telling them apart count
  once), two W-2s of one year came from one employer (an original and its
  correction: the smaller counts), a W-2's box 3 was not read, a W-2 is not marked
  whose, or a partnership's shares are incomplete or no member is marked.
  Businesses set as the same person share that person's one wage base:
  each gets a share of it in proportion to its profit (a loss in one never
  lowers another's estimate), and the line says this business's share; a
  partnership with nobody marked is figured on its own, and the line says
  so. Nothing at all when the person's net self-employment earnings are
  under $400) and, if you set an assumed income-tax rate, income tax; in the year the business began, the
  start-up and organizational deduction comes off net profit first, and
  the equation names it (organizational costs, start-up costs, or both);
  a year that ends in a loss reads "a loss of $X, so $0 taxable", says
  whose return the loss goes on, and says nothing about W-2 wages; and it
  gives you a **quarterly set-aside** number.
- **Set aside for tax** — the card at the top of the **Tax** tab puts the
  year's estimate beside the cash that covers it and says **Covered by**
  or **Short by**. An account hidden on the Accounts page, or the second
  copy of a linked account, is left out of business cash. Measured against all business cash it answers "is the
  money there"; with a member marked **this is us**, the card shows your
  share of that cash, and the payments and the rate are measured on your
  share of the profit; nominate a **Tax reserve** account (a business checking
  or savings, under the entity's **Settings**) and it measures that
  account instead, answering "is it ring-fenced". Once the business has
  paid estimates this year, the card shows how much is **paid** and how
  much is **still to pay**, and measures the cash against what is still
  to pay. A prior-year balance paid in April can't be told apart from
  that day's first estimate, so it counts as paid here.
- **Year-end package** — pick the tax year beside the heading, then one
  **Download 2025 package** button (it names the year you picked) on the Tax tab zips the P&L, the ledger with Schedule C lines, the balance sheet, the
  1099 vendor totals and the mileage log for your accountant. From
  January through April the year picker opens on last year, the return
  being filed; the 1099 list below follows the same year. A package is
  always one tax year's, every file in it: fetched with no year named,
  it is the current year's.
- **Mileage** — log trips; the IRS standard rate in force on each trip's
  date turns them into a Schedule C car-expense deduction (2026 has two
  rates, 72.5¢ through June 30 and 76¢ from July 1, so a year's summary
  lists each rate with its miles).
- **Home office** — the simplified method ($5/sq ft, up to 300).
- **Balance sheet** — a plain snapshot of business assets minus liabilities
  next to your capital account (not double-entry books). Under it, a few
  sentences say why the two differ: the part of capital that is costs
  paid personally, owner money moved in or out not yet recorded as a
  contribution or draw, loan principal paid when the loan itself is not
  linked to the business, and what the books cannot see (balances from
  before the ledger begins, money moved outside the linked accounts).
  `balance-sheet.csv` carries the same sentences.
- **1099 contractors** — mark who's a contractor; anyone you paid at least
  that year's IRS reporting threshold gets flagged as needing a 1099-NEC —
  $600 for payments made through 2025, $2,000 from 2026 (the panel states
  the figure it used). Payments made by card don't count toward it: the
  card processor reports those on a 1099-K. Everything paid from a credit
  card counts as a card payment; from a checking account only a payment
  the bank marks as made **in store** (a debit card at the counter) does
  — an online or ACH payment from checking stays in the 1099 figure,
  since that is exactly what a 1099-NEC reports. The panel lists the top
  payees by amount, with any card payments shown beside the 1099 figure
  ("+$X by card"); `vendors-1099.csv` inside the year-end package has
  every vendor with **Total paid**, **Paid by card (not 1099-NEC)** and
  **1099-NEC amount** columns.

All of these are **estimates to help you set money aside and file** — not tax
advice. Oikonome doesn't do payroll, invoicing, inventory, or sales-tax
filing; for those you want full accounting software.

## Compliance calendar

Upcoming filing deadlines with reminders and an **.ics** download for
your calendar. For the three states in the built-in table the LLC
annual-report deadline is derived from the entity's state and formation
date — the last day of the anniversary
month. Beside it the calendar lists the federal dates for the entity's
structure: the next quarterly estimated-tax payment (1040-ES), the
1099-NEC filing on January 31 when the business paid any vendor at least
the 1099-NEC amount the year before, and the annual return — Schedule C
with the owner's 1040 (April 15) for a sole proprietor or single-member
LLC, Form 1065 (March 15) for a multi-member LLC, Form
1120-S (March 15) for an S corporation. A federal date on a weekend or a
federal holiday moves to the next business day. Add another state's
deadline, or any other obligation (a franchise tax), by hand. An archived
business owes no future derived dates; the ones you added stay listed.
