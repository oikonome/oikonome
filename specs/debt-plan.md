# What the debt payoff plan walks

The Debt page answers "when is the last payment, and what does the order
cost". It is only honest about debt the household actually carries from
month to month, and it has to see every debt the household told the
product about. Two rules decide that, and both live in ONE server
function: `engine/debt.load_plan_debts` (called by `debt.build`, the
`/api/debt-plan` reply). No client decides either.

## A card paid in full every month is not in the plan

A card whose statement is cleared each month never charges interest.
Walking its balance as revolving debt quotes a debt-free date years away
and interest nobody pays.

`debt.paid_in_full(raw, ledger, balance)` decides, per card:

- **Interest charged in the last 90 days** (an interest-charge row on the
  card in the ledger) means it is not paid in full, whatever else says so.
- **The issuer's statement**, when the aggregator sent one
  (`last_statement_balance`): paid in full when the last payment
  (`last_payment_amount`, made on or after the statement's issue date when
  both dates are sent) covers the statement balance, or the statement
  balance is zero. A statement the last payment did not cover means the
  card revolves. When the last payment predates the latest statement's
  issue date, that statement is not due yet and the previous cycle
  decides: the ledger's evidence below when it has it, else paid in full
  while the due date (`next_payment_due_date`, or 25 days after issue
  when none is sent) is still ahead. A $0 minimum on such a paid statement is the issuer
  saying nothing is due — evidence for this rule, not a missing figure.
- **The ledger alone**, when the issuer sent no statement: at least 90 days
  of the card's history, payments in at least two of the last three
  months, and payments over those 90 days at least the card's current
  balance.

Such a card leaves `debts` and is listed in `paid_in_full` with the
evidence (`basis`: `issuer` or `ledger`, the statement and the last
payment). The pages show the list under the plan as "paid in full
monthly — no interest". It is still money owed this month, so the
retirement projection keeps netting its balance out of cash.

## A hand-entered loan joins the plan

A mortgage or loan typed in on Net Worth (`manual_assets`, kind
`mortgage` or any negative value) is a debt. It joins the plan as an
`origin: "hand_entered"` row with the id `manual:<name>` (the id its
overrides are saved under; the name lowercased), unless a linked mortgage account replaces it
(`reporting.replaced_mortgages`: every typed-in mortgage not marked a
separate loan, specs/counted-figures.md, "A typed-in mortgage the
household marks a separate loan counts beside a linked one") —
the same rule net worth applies to it, over the same accounts net worth
counts (`reporting._live_accounts`: a current balance, not a linked twin,
not a business's unless the combined view is on).

- **Two typed loans of one name**: the name is the loan's identity (its
  overrides and its ledger payment are found by it), so two loan rows —
  kind `mortgage` or a negative value — may not share one, case and
  spacing not counted (`debt.loan_name_key`). The settings save refuses
  such a list in the words of `debt.shared_loan_words` ("Two loans are
  both named "X" — give one a different name so the debt plan can tell
  them apart."), and both editors say the same before saving; rows the
  plan does not read may share a name. Rows already stored that way, or
  restored (the restore keeps them and adds the sentence to its notes),
  are read safely: every one joins the plan and net worth, flagged
  `shared`, with the id `manual:<name>#<n>` — n counted over every typed
  loan row of the name, so a linked mortgage replacing one never
  renumbers the rest, and past any id another row holds. That id is a
  display key only: no stored override (bare or numbered) applies and
  the minimum is the estimate, never the ledger's payment (it would be
  the other loan's too). The override door drops an empty row under such
  an id (every client sends one per listed debt) and refuses a typed
  rate, minimum or skip with the same words. `loan_name_note` on the
  plan and on the net-worth report says what is wrong and what to do;
  both pages print it as sent. Once one is renamed each name is unique
  and reads its own overrides again. An override kept under the shared
  name itself (`manual:<name>`, typed while one of the loans stood
  alone) could be either loan's, so the settings save that leaves the
  name unique — by a rename or a delete — drops it
  (`debt.drop_shared_name_overrides`) rather than hand it to whichever
  loan kept the name, and its reply carries `loan_override_notes`, one
  sentence per name, which both Net Worth editors print as sent. A household with unique names reads
  a byte-identical plan.
- **Payment**: the ledger's matching recurring payment
  (`debt.ledger_payment`): outgoing rows of the last 100 days whose name
  or merchant carries a distinctive word of the loan's name ("Northwind" in
  "Northwind Mortgage"; generic words like mortgage, loan, home are not
  distinctive), in at least two different months, at amounts within 15%
  of the latest. The latest amount is the minimum, `min_basis: "ledger"`.
  It can include escrow; the household can type the principal and
  interest in its place. No match: the usual estimate.
- **Rate**: asked once. Until the household types it (saved in the plan's
  per-debt overrides, like any other APR), the row walks at the typical
  rate, lowered to what the payment retires, and carries
  `rate_needed: true` so the page asks for it.

## A bill that pays a loan faster is believed

A household that pays its car loan every two weeks pays thirteen months
a year, not twelve. Walking that loan at its minimum quotes a payoff date
and an interest total the household will never see.

**The link.** A bill may name the loan it pays, stored in the bill's own
document as `raw.loan_account_id` (no column: `raw` is the bill's JSON,
carried through every save, export and restore). It is set and cleared
in the bill editor on the web and the phone ("This bill pays down: none |
<loan>"). `bills.account_id` is not it — that column means "paid from" —
and the ledger's fuzzy name match (`debt.ledger_payment`) is not it
either: a guess never moves a payoff date.

- **Write** (`POST /api/bills/save`, key `loan_account_id`; "" or null
  clears): the account must be one of `bills.loan_choices` — an account
  of type `loan` in this household and this entity view (the Debt page's
  scope, `CARD_SCOPE_SQL`), not removed, with a balance (an account with
  no balance is a closed lineage). Anything else is a 400 and the whole
  save is refused. A card is not a loan here: its payment already is the
  statement, and the plan clears a card paid in full on its own evidence.
- **Read**: a link to an account that is not (or no longer) one of those
  choices is no link — never an error. A restored link to an id the
  restoring household does not have reads the same way; one to an id the
  restore renames (a comma id, an account this household moved) follows
  the rename.
- **The loan part.** The link alone never moves a payoff date. The
  editor asks, beside the loan, "Of each payment, how much goes to this
  loan itself (not escrow, tax, insurance or another loan)?", stored as
  `raw.loan_part` — dollars per payment, on the bill's own cadence.
  Nothing in the data can say it: Plaid sends no field separating
  principal and interest from escrow, a servicer may report the whole
  collection or P&I alone, and a feed may type a mortgage as "other". So
  the server never infers it. A link with no stated loan part is not
  used: the walk keeps the minimum and the row says
  (`payment_note`) "say how much of your <bill> bill goes to the loan
  itself and the payoff will follow it".
  - Write: `loan_part` on `POST /api/bills/save`, 0 < part ≤ the bill's
    amount (400 otherwise, the whole save refused); "" or null clears
    it; clearing the link clears it. Read: a part above the bill's
    current amount (the amount was lowered since) counts as the amount.
  - **Prefill** is a suggestion in the form. The clients send
    `loan_part` only when the person touched the loan picker or the part
    box in that edit, so a save of another field never turns a prefill
    into a statement. A save naming a different loan without a part
    leaves the new link without one; the same loan without a part keeps
    its part. The detail reply offers it per loan (`loans[].prefill`): the
    bill's amount, only for a loan whose kind carries no escrow (auto,
    student, personal, consumer, business, commercial, line of credit),
    that is the household's ONLY open loan of that kind in scope (one
    servicer bill often pays two student loans, and the whole bill is then
    neither one's part), AND whose minimum — the servicer's reported one or the household's
    typed one — is at most the bill's amount. A home-equity loan or a
    loan of unknown kind starts empty.
  - **A mortgage's prefill** (`debt.mortgage_part_prefill`) is the bill
    less the escrow the servicer's report shows: the reported monthly
    payment (`next_monthly_payment`, `payment_reported`) less the
    CONTRACT principal and interest (`debt._contract_payment`): the
    original principal amortized over the original term at the loan's
    rate, never a guessed 30 years (which halves a 15-year loan's
    payment) — and only when it agrees with today's balance amortized over
    the payments left. A reported $2,000 against $1,500 of principal and
    interest is $500 of escrow, so a $2,200 bill is offered $1,700. It is
    a suggestion like any other prefill — the walk never uses it until the
    household saves it, which is what keeps "the server never infers it"
    true of the plan. It starts empty unless all of these hold: the
    reported payment exceeds principal and interest by more than $1; the
    household has not typed the loan's payment; the rate is the issuer's
    or the household's (at the typical rate principal and interest is a
    guess); the servicer sent the original principal and the term
    (`loan_term`, or origination and maturity dates) and payments are
    still left; today's balance over the payments left and the contract
    payment agree within 1% either way (apart, the loan is paid ahead,
    recast, behind or its rate moved, and which figure the servicer
    collects cannot be told); the liabilities report is
    at most 45 days old; the bill is
    paid once a month (the reported payment is monthly — weekly, every
    two weeks, twice a month or an envelope offers nothing) and is at
    least the reported payment; the loan is the household's only open
    mortgage; and no other bill already names this loan. The detail reply
    needs the bill (`payee`, its document) to decide; a caller that does
    not pass it gets nothing for a mortgage.
- Several bills may name one loan; which of them count is decided below
  ("Two bills that name one loan").

**The payment** is decided by ONE server function, `debt.plan_payment`,
for every debt the plan walks, by ONE rule for every kind of loan:

`payment = max(minimum, Σ loan_part × occurrences per month)` over the
linked bills that count — and, of several bills naming one loan, over the
ones `debt.counted_bills` keeps.

- The linked bills that count: the budget's own bill set
  (`budget._recurring_bills` with the household's `occurrence_caps` and
  `disabled_bills`: active, money out, not paused) with a stated loan
  part, less any bill that is not paying NOW and for good — one with any
  recurrence end date (`endOn`, past or future: the walk runs for years
  and cannot stop a payment on a date), and one whose first occurrence
  is still ahead (its history floor or `scheduled_since` after today).
  Such a bill is ignored and the page says nothing about it.
- Occurrences per month are the budget's: `budget.evened_monthly_load`
  over that one bill (its companion fees left out) divided by the bill's
  amount — the count the Bills headline and the month plan use, per-month
  cap included (a weekly bill capped at one a month is one payment a
  month here too).
- A stated part whose monthly figure is below the minimum never lowers
  it. Nothing counts: the payment IS the minimum.
- **A slip of the hand is said, not corrected.** On a mortgage-kind loan,
  a loan part whose monthly figure is more than 1.15 × the walked minimum
  is still used (it is the household's statement), and the row adds
  (`payment_note`) "this is well above the minimum — check that it
  leaves out escrow".
- Two bills that pay the same charge twice (one entered by hand, one
  detected) do not both count: see "Two bills that name one loan".
- A hand-entered loan cannot be linked (it is not an account); it walks
  at its minimum as before.
- The household's typed extra stays on top of a bill's surplus (it is
  money beyond what the bills pay). When both are there the page says
  so in the same line: the server's `paying_line` under "Paying monthly"
  ("every minimum, and Example Auto Loan from your Example Auto bill, $180
  of each payment, every 2 weeks, plus your $75 extra").

The walk (`simulate`) pays `payment` where it paid `min_payment`, in the
plan and the other method, and a retired debt rolls its `payment` on.
The **minimums-only baseline** stays exactly that: every debt at its
minimum, no extra, nothing rolled — the comparison its label names. So
"saves $X vs minimums only" includes what a linked bill's pace saves, and
the page says "vs minimums only" whenever the plan carries an extra OR a
bill-paced debt (the "by moving each paid-off minimum on" words are true
only when rolling minimums is all the plan does).

### Two bills that name one loan

Cases this section must handle, each an acceptance test:

1. A mortgage bill found from the bank feed and a second one added by
   hand for the same loan: the loan must not look paid twice a month.
   Only the larger counts, and the Debt page asks "Two bills pay this
   loan — same payment?".
2. Answered "Separate payments" (a regular payment and a standing extra
   one): both count from then on.
3. A payment genuinely made in two halves a month, each about half the
   loan's payment: both count without an answer, and the row says so.

The bills engine keeps no twin relation between active bills, so nothing
in the data says whether two bills are one payment entered twice. The
household says; until it does the cautious figure is walked.

**The one function** is `debt.counted_bills(loan, paying)`: of the linked
bills with a stated loan part (`linked_bills`' answer for the loan), the
ones `plan_payment` adds up, and what the page says about it. A bill's
**monthly figure** is its loan part × its budgeted payments a month.

- One bill with a stated part: it counts, nothing is said.
- **The household's answer**, when every one of the bills carries the
  same one: "separate payments" — all count; "same payment" — only the
  bill with the largest monthly figure counts.
- **No answer yet** (any of the bills carries none, or they disagree):
  - *Together they are one payment*: when the loan's payment is known
    (its minimum is the servicer's, the household's typed one or the
    ledger's — not an estimate), no bill's monthly figure alone reaches
    it, and together they come to at most `SPLIT_TOGETHER_RATIO` = 1.15 ×
    that payment, all count. Two half-payments a month are this case; a
    wrong guess can overstate the payment by 15% at most.
  - *Otherwise only the largest counts*: one bill alone covers the
    loan's payment (the hand-entered twin of a detected bill), or the
    payment is an estimate, or together they are far above it.
  - **The question** is put in either case, with what is being counted
    meanwhile, but only when the answer would change the
    payment walked — `max(minimum, all)` differs from `max(minimum,
    largest)` by more than a cent. Two bills that together stay under
    the minimum walk the minimum either way and nobody is asked.
- "The largest" is read on every request from the bills as they are, so
  when an amount, a loan part or a cadence changes and the other bill
  becomes the larger, the other bill is the one counted. A tie counts
  the first by name. Nothing stored names which bill counts.
- Three or more bills: the same rule over all of them, one question
  ("Three bills pay this loan — same payment?"), one answer for the set
  — all count, or only the largest. A mix (two half-payments and a twin
  of one of them) is not expressible by the answer; the words under the
  question say what is: open the extra bill and set "This bill pays
  down" to none.

**Where the answer lives.** In each of the bills' own documents, as
`raw.loan_same_payment` = `{"same": true | false, "bills": [uid, …]}`
(true: the same payment as the others; false: a separate payment;
`bills`: the sorted `uid`s of the set the answer was given for; absent:
not said) — beside `raw.loan_account_id` and `raw.loan_part`, and for the
same reason: `raw` rides through every save, rename, archive and restore,
and export and restore.

**An answer stands only for the set it was given for.** It is read as an
answer when every bill `counted_bills` is deciding over carries the same
one AND each was given for exactly those bills. Any change of the set —
a bill linked, archived, deleted, paused, ended or re-pointed — leaves an
answer about another set, which is no answer: the unanswered rule
applies and the question is put again. (Twins answered "same", a third
bill added and the three answered "separate", the third archived: the
twins are asked about again, never walked as two payments on an answer
given for three.) The same set coming back (the archived bill restored)
finds its answer again.

**Each instance's own.** Like the loan link itself, the answer belongs to
the instance it was given on: each instance links its own loan accounts
and answers for itself.

- **Write**: `POST /api/debt-plan/same-payment` `{account_id, bills,
  same}` — `bills` are the `uid`s the question listed, `same` true, false
  or null (null takes the answer back and the question returns). The
  server marks exactly the bills `counted_bills` is deciding over for
  that loan right now; when they are not the bills the client listed
  (one was linked, paused or archived since — a stale tab), nothing is
  written and the reply is 409 "the bills paying this loan have changed —
  reload and answer again". Bookkeeping like the plan itself: a member
  may, the demo may, a viewer may not. The reply is the plan.
- **A bill is renamed**: its document moves with it; nothing changes.
- **A bill is archived, deleted, paused or ended**: it stops counting.
  One bill left counts alone whatever its mark says; several left are
  another set and are asked about again. Restored from the archive, the
  set is whole again and its answer stands.
- **A bill is added to the loan later**: the set is another one, so the
  unanswered rule above applies to all of them until the household
  answers again (the answer is then written to every one of them, for
  the new set).
- **The link is cleared or pointed at another loan** (`bills.set_loan_link`):
  the mark is dropped with it — it was an answer about the old loan —
  and the bills left behind are another set.
- **Two writers**: the answer holds the listed bills' rows (FOR UPDATE)
  before it reads which bills pay the loan, so a save re-pointing one of
  them either commits first (the set changed: 409) or waits; the write
  itself skips a bill that no longer names the loan, and an answer that
  did not reach every bill of the set is refused whole.
- **Export and restore**: the mark travels in `raw` and a restore keeps
  each bill's `uid`, so the answer stands; were a `uid` ever not kept,
  the answer would read as one for another set and be asked again. A
  mark on a bill whose link reads as no link (an account the restoring
  household does not have) is inert.
- **An older client** does not show the question and cannot answer it.
  It shows the schedule the server walked — the cautious one — and
  `payment_from` naming the bill that counts. **Known limit**: a
  household on an older phone build whose two bills really are separate
  (a regular payment and a standing extra-principal one) is walked at
  the larger alone, with nothing on that build to say why or to answer;
  the answer has to be given on the web or an updated app. Saving a bill from it
  sends no `loan_same_payment` and keeps the mark (save_bill carries
  every raw key it does not own).
- **A stale tab** on the Debt page answers for the bills it listed or
  not at all (the 409 above). A stale bill editor saving another field
  keeps the mark; one that re-points the loan drops it, as it should.

**What the page says** (`debts[].same_payment`, the server's words; null
when there is nothing to say):

- asked: `question` "Two bills pay this loan — same payment?", `words`
  "Your Example Mortgage and Home Loan bills both name this loan. Only
  the larger, Example Mortgage, counts until you say they are separate
  payments." (or, counted together, "… Together they come to about the
  loan's payment, so both count."), and two buttons, "Same payment" and
  "Separate payments".
- answered: `question` null, `answer` `same` | `separate`, `words` "You
  said your Example Mortgage and Home Loan bills are the same payment:
  only the larger, Example Mortgage, counts." / "… are separate
  payments: both count.", and one button, "Change" (sends null).
- not asked and not answered (the answer would change nothing): null.

**Who else reads a loan's payment.** Only the Debt page follows the
link. The cash forecast reads only cards' minimums and walks the bill
itself as a dated bill, so a linked bill is already in it; the
retirement projection reads card rates (`card_aprs`), never a loan's
payment; the continuity packet lists `load_debts`' minimum (what the
servicer requires, which is what a survivor must keep paying). The
assistant and the read-only connector do not read the plan. Moving any
of them is its own change.

## Fields

Added only; older clients keep reading what they read.

- `paid_in_full[]` — the cards left out, with `basis`, `statement_balance`,
  `last_payment`.
- `debts[].origin` — `account` or `hand_entered`.
- `debts[].min_basis` — where the minimum came from, including `ledger`.
  `min_source` keeps its three values: a ledger payment reads as
  `estimate` there, so an older client still says the figure is not the
  bank's.
- `debts[].rate_needed` — a hand-entered loan with no rate typed yet.
- `debts[].payment` — what the walk pays each month (`plan_payment`);
  equal to `min_payment` unless a linked bill pays more.
- `debts[].payment_source` — `minimum` or `bills`.
- `debts[].payment_from` — the page's words for a `bills` payment
  ("from your Example Auto bill, $180 of each payment, every 2 weeks"),
  else null.
- `debts[].payment_note` — a linked bill with no stated loan part, or a
  mortgage's loan part well above its minimum; else null.
- `debts[].same_payment` — several bills naming this loan: the question
  or the household's answer, in the server's words, and the bills' `uid`s
  to send back; null otherwise ("Two bills that name one loan").
- Bill detail: `loan_part` (null: not stated) and `loans[].prefill`
  (null: start empty). An older client saving a bill sends neither key
  and keeps both (save_bill carries every raw key it does not own).
- `paying_line` — the words under "Paying monthly"; an older server
  sends none and the client says "every minimum + $X extra" itself.
  The address change of an account (adoption onto a new link, a
  restore's comma rename or moved-account map) carries a bill's
  `loan_account_id` with it, as it carries `bills.account_id`. A save
  naming a loan holds its account as a key would (`bills.set_loan_link`,
  FOR KEY SHARE, only tried): a move that starts after it waits and then
  carries the new link; a loan whose account a move or another edit holds
  right now refuses the save (400) rather than store an id about to go.
- `alt_same_path` — the other method walks the same balances month by
  month (one line on the chart, not two).

## Older client, stale tab, restore

- An older client never sees the paid-in-full cards (they are gone from
  `debts`) and shows hand-entered loans like any loan, labelled estimate.
- A stale tab saving the plan keeps every stored override: the save
  re-reads the stored plan and `overrides` carries ids that are not
  listed, so a paid-in-full card's old override survives.
- A restore brings back `manual_assets` and the plan document; both are
  read at request time, so nothing is stored that could disagree.
- An older client keeps reading `min_payment` (its meaning is unchanged)
  and shows the schedule the server walked, which follows `payment`; it
  just cannot say why. An older client saving a bill never sends
  `loan_account_id`, so the link is kept.
