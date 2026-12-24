# Business books: which figure each row counts in, and who decides

The Business page (web and phone), the P&L CSV and the year-end package
read one set of books. Each figure below is decided by ONE server
function; the clients and the downloads print what it sends and compute
nothing. Amounts in examples are invented.

Shared rules (as in `specs/today-figures.md`):

- **Additive.** New fields sit beside the old ones, which keep their
  meaning unless a section says otherwise.
- **Older phone** reads the old fields and shows what it showed before.
- **Older server** (a current phone against a server that has not
  upgraded): a new field is absent and the phone leaves that line out.
- **Stale tab**: every figure arrives in its own reply; a write
  invalidates the replies it moves.
- **Restore** brings back transactions, classes and equity movements;
  every figure here is derived from them on the next read. Nothing below
  is stored.

## What a row is: `books.row_roles`

`books.entity_transactions` gives every row a `role`, decided once by
`books.row_roles` from the rules the P&L already applies:

| role           | what it is                                              |
|----------------|---------------------------------------------------------|
| `cost`         | money out the P&L counts (any bucket); how much of it: `cost_amount`, below |
| `revenue`      | money in counted as gross receipts                      |
| `refund`       | money in that reverses a cost, a returned loan payment included |
| `owner_in`     | a transfer INTO a business account from outside it      |
| `owner_out`    | a transfer OUT of a business account to outside it      |
| `owner_side`   | the owner's personal leg of such a transfer (a row on a personal account booked to the business) |
| `internal`     | a transfer between two of the business's own accounts   |
| `card_payment` | paying the business card — the charges were the costs   |
| `owner_tax`    | the owner's income or self-employment tax               |
| `loan_in`      | a loan's proceeds paid into the business (the aggregator's LOAN_DISBURSEMENTS): borrowed, so neither gross receipts nor offered as a contribution |

The two legs of an `internal` move can fall in two years (out on December
31, in on January 2). A year's rows take the roles the business's whole
history gives them, so both years' ledgers say "Transfer between business
accounts"; the leg in the other year enters no list and no sum.

Beside it, `paid_personally` (the row sits on an account that is not the
business's) and `owner_recorded` (the equity movement already written for
the row: `contribution`, `draw`, `distribution`, `reimbursement`, or
null).

- **Books list** shows `role == "cost"` rows only, with `effective_bucket`
  (never a client default). Owner transfers (`owner_in`, `owner_out`) are
  listed under Owner equity with "Record as a contribution" / "Record as a
  draw"; one tap posts `POST …/owner-transfer {txn_id}`, which records the
  movement at the row's own amount and date (`equity.record_owner_transfer`),
  refusing any row that is not an owner transfer of this business.
- **Undecided rows** (`undecided`): a cost that still needs its Schedule C
  decision — no class at all, or operating with no line — by the one
  predicate `books._UNDECIDED` that `unclassified_count` (the Overview's
  "N unclassified transactions") also counts, so the rows marked and the
  count agree. A row with no class still counts in its default
  `effective_bucket`; both clients show its bucket as "Operating (not
  chosen)" (the default's name), and choosing any bucket classifies it.
  An operating row with no line already shows "choose a line…". **Older
  server**: sends no `undecided`, and the bucket reads as before.
- **Older phone**: has no `role`; it lists `amount > 0` as before.
- **Year-end package and P&L CSV**: the ledger's "Schedule C line" column
  prints `books.ledger_line(row)` — the line for an operating cost,
  "Organizational cost (§248)" / "Start-up cost (§195)" for a capitalized
  one (never its stored line too, so a preparer cannot deduct it twice),
  " (includes principal)" after either for a loan payment counted whole,
  and the role's words for every other row ("Owner contribution", "Owner
  money in — not yet recorded as a contribution", "Transfer between
  business accounts", …). No row reads "Unclassified".

## Schedule C lines in the P&L: `books._pnl_core`

`operating_by_line` keys are Schedule C lines only. An operating cost with
no line is summed under one key, `books.UNLINED` ("Uncategorized — needs a
line"); a raw ledger category never becomes a line, even one spelled like
one. The CSVs print the
keys as sent. An older client prints the keys it is sent, so it shows the
new key too.

`books._count_lines` decides the line once and puts it on the row as
`counted_line`; the P&L sums by it and the ledger prints it, so the ledger
rows of a line, by "Counted as cost", add up to that line. A row's own
line comes first. A refund with none takes the line of the cost it
reverses (unless the person gave the refund its own bucket), else the
newest line that payee's charges of the refund's own year were filed under,
so a year's lines and all the years' lines agree.

## A loan payment: only the interest is a cost: `books.cost_amount`

The rest of a loan payment pays the debt down. No feed says how a
payment on a business loan splits, so the owner enters the interest
(`business_txn_class.interest_amount`, migration 253) and until then the
whole payment counts and every figure that holds it says so. It is never
derived from a balance, a rate or a bill: a guess on a tax figure is
worse than the flag. For a mortgage the owner enters the deductible part.

**Which row.** `books.is_loan_payment`: a cost whose interest was stated,
whatever its category is now; else one filed under LOAN_PAYMENTS, or that
the bank filed there when something other than the person's word on that
one row (`override_source` is not `'user'`) rewrote its category. A card
payment, a transfer and a loan's proceeds never are.

**How much of it.** `books.cost_amount` is the ONE function.
`entity_transactions` puts its answer on every cost and refund row as
`cost_amount`, and the P&L (lines and vehicle costs included), the
§195/§248 scan and the estimate read that field:

| Row | Counts |
|---|---|
| any cost with stated interest | the interest, never more than the row's net amount |
| any other cost | its net amount |
| a refund that returns loan payments | for each, what it counted × the part back ÷ payment (together never more than it counted), plus in full what no payment has room for |
| any other refund | its net amount |

A $1,250.00 payment with $210.00 of interest costs $210.00; when it comes
back, $210.00 is reversed, and $500.00 of it coming back reverses $84.00.

**Which payment a refund returns.** `books._match_returns` decides it once,
over the business's whole history (so a year and all years agree), oldest
refund first. The row says it, and the totals read the row and never match
again: `returned_payments` (each payment given back, how much of it, and
the cost that reverses), `unmatched_return` (the part no payment has room
for) and `unfiled_return` (below). The bucket and line are the first
payment's. In order, within a year before the refund:

1. the payee's charge of exactly this amount (for a refund filed as a loan
   payment, a loan payment before any other charge);
2. only for a refund filed as a loan payment: the payee's latest loan
   payment with room, the rest carried to the one before it, and so on;
   else a loan payment of exactly this amount on the same account,
   because a bank often names a returned payment after itself. A charge
   of the payee's that is no loan payment (a late fee in the lender's
   name) does not end the search.

A payment is returned at most once: each return uses up its amount. So
every dollar of a return filed as a loan payment is either a part of a
payment or unmatched, and the note says the unmatched part. A refund under
half a cent is skipped. A late fee the lender credits reverses in full. A
pre-opening payment that was all principal is no cost and never dates the
month the business began.

Money in that is not filed as a loan payment is never matched by account
and amount: a bank files many a client's payment under a spending
category, and one may equal a loan payment. When such a refund looks like
the lender's or the bank's own (the lender's name, one name beginning with
the other, or filed as a bank fee) and equals a loan payment that has not
come back, it reverses in full and the note asks the person to file it as
one. A category the person chose on that row is their answer.

The matching runs on every read of the P&L, so each cost is met at most
once per list it is in, and a payee's charges are searched by halving:
the work grows with the rows, not with rows × refunds.

What the row **moved** is unchanged: the owner's contribution for a
payment made personally (`personally_paid`) and the 1099 totals read the
whole payment. A 1099 total (`selfemploy.vendor_totals`) is one calendar
year's payments to the payee, less only what the payee itself sent back
in that same year, linked as a reimbursement or not: a January refund of a
December payment leaves December's year as it was paid.

**Said beside the figure.** `books.principal_unknown(rows, buckets)` sums
the payments counted whole in a figure: `{amount, count,
capitalized_amount, unmatched_returns, unfiled_returns}`, net of the ones that came back
(only where the payment itself is in the figure: the return of October's
payment hides nothing of November's),
null when nothing is left. A payment on the line "Rent or lease" (a lease
the bank calls a loan) is not among them; one on "Interest" with no
amount is. `principal_note` is the server's sentence for it, printed as
sent; clients compute nothing:

> Includes $9,600.00 of loan payments, principal included. Only the
> interest is deductible: enter each payment's interest under Books.

- The P&L: its own rows, operating and capitalized apart. This month's
  profit: its operating rows.
- The estimate: the year's operating rows; the capitalized ones of any
  year while a start-up or organizational deduction is taken; last
  year's when the estimate or the next payment stands on last year; and
  those of the person's other businesses that share the wage base. The
  sentence then says how much belongs to which.
- The capital account and the balance sheet, whose net income contains
  the profit.
- The part of a returned loan payment that matches no payment reverses in
  full, and the sentence says how much; a refund that may be a returned
  payment but is not filed as one is asked about.
- The CSVs, the package and its README print the same sentences. Both
  ledgers end with a "Counted as cost" column, which is what the P&L's
  expenses add up; it is last so a reader by position still finds the
  older columns.

**The door.** `POST …/transactions/{id}/class` takes `interest_amount`:
0 to the row's amount, on a row that `is_loan_payment`; null or "" forgets
it on any row; absent keeps it. With the field present the stored bucket
wins over the one sent, and a row with no line lands on "Interest", both
decided under the row's lock. A pending payment whose amount changes
keeps the statement, capped at the new amount.

**Older client** sends no such field, so it can never clear a statement;
it shows the right totals and no sentence. **Older server** (a current
phone): the fields are absent, so there is no box and no sentence.
**Restore**: the column travels with the class; an archive from before it
lands not said, and so does a value the page would refuse (negative, not
a number, past the column).

## Suggested lines: `books.suggest_lines`

Two sources, in order, and never the bank's category:

1. `merchant` — the owner's own earlier line for this merchant in this
   business. A saved line that is exactly what the retired
   category-guess would have offered for that row is not counted as the
   owner's choice (it was most likely a guess accepted), so it cannot be
   "learned" and repeated.
2. `kind` — the built-in list of business kinds (`business_kinds.KINDS`):
   the merchant's registered card-network code (MCC) when the bank sent
   one, else words in its name or website ("hosting", "ads", "service
   fee"). Each kind names a line, and `kind_label` says which kind matched
   ("software and hosting").

No match, no suggestion. `source` is `merchant`, `kind` or null; the
"learned" badge is for `merchant` only. An older client shows no badge
for `kind` (it knows only `merchant` and `category`).

## The capital account: `equity.capital_summary`

A business cost paid on a personal card or account (`paid_personally`,
role `cost` or `refund`) is money the owner put in. Unless the row
already carries a contribution or a reimbursement recorded by hand, it
counts as a contribution automatically: `contributions` includes it, and
`paid_personally` says how much of `contributions` it is. Derived on every
read — deleting the charge, moving it back to the household, or recording
a reimbursement for it takes it out again; nothing is written.

The movements it counts come from `equity.counted_movements` — the one
movement-total query, read by the household member's share of capital
and by the year-end sheet too (see "A contribution recorded by hand and
the transfer it may be" for what it leaves out while a pair waits). A
movement sitting on a removed row stops counting (`COUNTS_IN_CAPITAL`):
a fronted contribution or reimbursement explains a cost the books skip,
and a contribution, draw or distribution recorded from a transfer the
bank withdrew records money that, as far as the books see, never moved.
A twin the bank re-numbered takes the movement with it and it counts
again; only fronted movements are ever deleted for a withdrawal, and never a record the person typed and confirmed as the same money.
A record that loses its link while its row is off the ledger stays out
of capital too, as a stored fact (`stopped_at`): see "A record whose
withdrawn transfer left the ledger" below.

The year-end capital (`api_business._year_end_sheet`) counts the same
rows dated on or before the year end.

## Why capital and cash differ: `selfemploy.balance_sheet`

`reconcile` is a list of sentences the page, the phone and
`balance-sheet.csv` print under the balance sheet:

- the part of capital that is costs paid personally;
- when net assets and capital differ by a cent or more: by how much, the
  part that is owner transfers not yet recorded as contributions or draws,
  the loan principal the books know was paid (`books.known_principal`)
  when no loan account on the sheet shows that debt going down, and the
  rest, which the books cannot see (balances from before the
  ledger begins, money moved outside linked accounts).

`capital_gap` is the difference itself (net less capital). Older clients
ignore both.

### A contribution recorded by hand and the transfer it may be: `books.cover_owner_transfers`

A person may record a contribution, draw or distribution by hand under
Owner equity instead of pressing "Record as a contribution" (or "a
draw") on the transfer. The movement then carries no transaction, and
nothing says which transfer, if any, it is. Two things go wrong if the
books guess silently:

- a contribution of something other than cash (a computer given to the
  business) is taken for a later, unrelated transfer of the same amount,
  and capital shows half of what went in;
- a transfer recorded with the button and then typed again by hand
  counts twice.

So a pair is never decided silently: it is **taken to be the same money
until the person says otherwise, and the person is asked**. Until the
answer every figure is already what "Same money" will leave.

**The pairing.** The ONE function that decides it is
`books.cover_owner_transfers(rows, movements)`, run by
`books.entity_transactions` over the business's whole history (a year's
rows read the pairs the whole history gives them, so a pair across
December 31 reads the same in both years):

- The movements are `books.pairable_movements`: this business's
  contributions, draws and distributions **with no transaction link**,
  not answered about (`stands_alone`), and not the fronted-cost contribution of a
  cost paid personally whose charge was removed (that records the cost,
  never a transfer). Each comes with its `stopped_at`: a stopped record
  may pair, after the others.
- The candidates are the business's owner transfers — a `contribution`
  pairs with money in (`owner_in`), a `draw` or `distribution` with money
  out (`owner_out`) — of the same amount to the cent, dated within
  `OWNER_COVER_DAYS` (5) days either way, in **either** state: *open*
  (no movement linked) or *recorded* (a linked movement of a kind that
  records that direction).
- Left out of the candidates altogether (`books.settled_transfers`),
  so nobody is asked about them: a transfer a movement of ANOTHER
  business sits on (an account moved between businesses after its
  transfer was recorded — linking this business's record to it could
  only clash).
- Four rounds, each one-to-one, in this order:
  1. the hand records that count on their own (not stopped) against the
     OPEN transfers;
  2. those of them left over against the RECORDED transfers;
  3. the STOPPED hand records against the open transfers still unpaired;
  4. the stopped ones left over against the recorded transfers still
     unpaired.

  A transfer paired in one round is out of every later one. So a hand
  record that is the record of an open transfer is never drawn to a
  recorded one beside it, even one dated closer or on a tie; and a
  stopped record, which counts nothing until the person answers, never
  takes a transfer from a record that counts — typed again beside a live
  record of the same money, it stays stopped and the money counts once.
  Within a round the pairs closest in date are taken first, a tie going
  to the earlier movement, then the earlier transfer, so the order rows
  are read in never changes the answer. Candidates are indexed by cents.
- On an open transfer the pair is `owner_covered` = {kind, date, amount,
  movement_id} (the movement's); on a recorded one, `owner_repeated` =
  {movement_id, recorded_id} (the hand movement, and the one linked to
  the transfer). `books.owner_pairing(rows)` reads both back by
  movement: {state `covers` | `repeats`, txn_id, date and amount (the
  transfer's), recorded_kind}.

**Which row counts before the answer — one fixed rule.** In a `repeats`
pair the linked movement is left out (`books.uncounted_movements`); the
hand record always counts. "Same money" keeps the hand record, so
counting it alone makes every figure — the total, draw or distribution,
which member it names, the date that places it in a year — identical
before and after the answer. A business whose spouse member takes a
distribution typed by hand beside a draw recorded with the button shows
the spouse's distribution throughout, never a draw split by ownership.
In a `covers` pair the hand record counts and the transfer reads as
recorded, as before.

**The figures.** `equity.counted_movements(conn, entity_id, *, as_of,
rows)` is the only query that totals movements; it applies
`COUNTS_IN_CAPITAL` (a movement on a removed row is out; a stopped one
is out, paired or not), `date <= as_of` when given, and leaves out
the left-out half of each waiting repeats pair (`uncounted_pairs`) —
except where the hand record of that pair is stopped: it counts
nothing, so the transfer's own record is the one that counts. The live capital account, the household member's
share of it and the year-end sheet all read it. A pair waiting for an
answer is also: not in `unrecorded_owner_money`; printed in the ledger
downloads as the hand movement's kind (covers) or the linked one's
(repeats); a `reconcile` sentence ("N owner transfers are taken to be
money recorded by hand for a nearby day — answer under Owner equity.");
and `capital.questions` / the balance sheet's `questions`, which the
clients show beside the capital figure ("· 1 question"). The estimate,
Schedule C and the P&L do not move: owner money is outside profit.

**The answer** (`POST …/equity/{movement}/pairing`,
`equity.answer_owner_pairing`) carries `txn_id`, `expect` (the state the
person saw), `same` | `separate`, and for a repeats pair `recorded_id`
(the pairing's own `recorded_id`: the transfer's record the person was
shown — another record there now, or any `recorded_id` on a covers
pair, answers 409; a client that sends none is answered against the
record there now, and a confirmed record is never the one removed):

| state | answer | writes |
|---|---|---|
| covers | same | the hand movement is linked to the transfer |
| covers | separate | the hand movement stands alone; the transfer is recorded at once, as the button records it — unless another hand movement is now taken to be it, whose question comes back instead |
| repeats | same | the linked movement is deleted, then the hand movement is linked |
| repeats | separate | the hand movement stands alone: both count |

"Same" means one thing in both states: the row the person typed becomes
the transfer's record, keeping its own amount, date, kind, member, form
and note. A confirmed pair is a stored link, so nothing arriving later
can move it, and every carry a linked movement already has applies: a
transfer the bank re-numbers takes it to the twin, a restore keeps it,
deleting the transfer releases it. `stands_alone` means "the person
answered about this movement": unlinked ("other money") it never pairs;
linked ("same") it is a confirmed record, which never moves and never
stops counting. The answer is bound to its link: when the link empties
(the transfer deleted — the foreign key's SET NULL — or any writer
clearing it), the trigger `equity_movement_answer_follows_link` (migration
247) clears `stands_alone` too, and a restore that lands a linked,
answered movement without its transaction lands it unanswered. Such a
movement is an ordinary hand record again: when the transfer comes back
under a new id it is asked about, and counted once meanwhile. A link
carried to a twin keeps the answer; a movement never linked ("other
money") keeps it whatever happens to any transfer. A hand record of the same money typed after it (by any
client, or arriving in a restore) is still asked about as a repeat, but
the other way round: the NEW row is the one left out until answered,
"Same" deletes the new row, and "No, other money" marks it standing
alone so both count. The way
to undo an answer is to delete the movement and record it again, which
is asked again. Each answer writes one activity-log line; the movement a
repeats "same" deletes is in that line's detail. If a movement of
another business is met on the transfer at the moment of linking, the
answer is refused (409) with the words the record door uses, and
nothing is written.

The answer takes the household's pairing lock, then the business row
FOR SHARE, then the movements FOR UPDATE — the order of
`equity.record_by_hand` — and checks the pair is still exactly what the
person saw (the movement unlinked and not standing alone, the transfer
in the expected state and paired with it, its amount, date and account
unchanged, and its role re-read from the row itself under the lock —
`books.transfer_role_now` — so a transfer re-filed as a refund or a
cost meanwhile is never linked). Otherwise it answers 409
with `{"detail", "pairing"}` (the movement's pair as it stands now) and
writes nothing.

**Recording by hand is never refused** for a nearby transfer: the door
writes the movement and returns it with `pairing`, the question it now
asks, decided after the write in the same transaction; the clients ask
it at once under the form. Each door reads the business's whole history
once, BEFORE it takes the household's pairing lock; under the lock it
re-reads only the movements (`books.refresh_owner_pairs`) and checks the
transfer row itself, so a long history never holds the lock. The button (`POST …/owner-transfer`) still
refuses an open transfer a hand movement is taken to be (409), with
words an older client can act on ("Update the app to answer, or delete
that one first.") and `pairing` for a newer one. The two writers
exclude each other through the pairing lock, as before.

**Older clients and servers.** An older client records by hand as
before, shows no question, and the rule holds meanwhile; its movement
list shows the uncounted linked movement while the total leaves it out.
A newer client on an older server sees no `movement_id`, `pairing` or
`questions` and shows the earlier "recorded as the … of …" words with
no buttons.

**Known limit: a pair across New Year counts in the hand record's
year.** A transfer the bank dated in the last days of December, already
recorded with the button, and the same money typed by hand for the first
days of January: before and after "Same money", the money counts in
January's year, because the hand record is the one counted and kept.
To put it in the bank's year, delete the hand record instead of
answering. The question says which year the money counts in.

**Restore.** `stands_alone` travels with `equity_movement`; an archive
written before it lands every row as false (pairable, as it was there),
and a doubled pair in it counts once by the rule above.

### A record whose withdrawn transfer left the ledger: `equity_movement.stopped_at`

A record linked to a transfer the bank withdrew does not count: the
linked row says so, live. A row can then be deleted for good — its
account deleted, an import undone, a wallet or a plan unlinked — and the
foreign key empties the link. Without anything else the record would
count again, for money that never moved, because the evidence was
deleted; and deleting the record with the row would destroy what the
person typed. Neither happens. The one fact that has to survive is
stored on the record: `stopped_at`, the moment it lost its link while
its row was off the ledger.

**The rule — one sentence, one reader.** A movement counts in capital
unless it is linked to a removed row, or it is stopped (`stopped_at`
set). A stopped record paired with an owner transfer is a question for
the person and nothing more: it counts once they answer "Same money",
which links it, and never through the pair alone — so neither a delete
nor a transfer arriving can move a figure before the person answers.
`COUNTS_IN_CAPITAL` spells it and `equity.counted_movements` is the
only reader that decides it. What follows from it, and what the tests
hold: **hard-deleting transactions never
changes what capital reads**, whoever deletes them.

| the record | capital | what the person sees |
|---|---|---|
| linked to a live row | counts | nothing, or a pairing question beside it |
| linked to a row the bank feed took back | not counted | "Not counted: the bank withdrew this transfer." |
| linked to a row removed any other way (a person retired it) | not counted | "Not counted: its transfer is no longer on the ledger. It counts again if the transfer returns." |
| unlinked, not stopped | counts | nothing, or its pairing question |
| unlinked, stopped, not paired | not counted | "Not counted: its transfer is no longer on the ledger. If the transfer returns you are asked whether it is the same money, and it counts once you say it is." Once the row is gone nothing says why it left |
| unlinked, stopped, paired | not counted until answered | "Not counted until you answer whether it is the same money as the transfer that matches it." and the pairing question |
| stopped and answered "other money", or the record of a cost paid personally (linked to a retired row, or stopped) | not counted | "Not counted: its transfer is no longer on the ledger." — it never pairs, so nothing is promised |

A record that loses its link to a LIVE row is not stopped: the money did
move, and it goes on counting as a hand record (asked about again if the
transfer returns).

**Who writes it.** One trigger, `transactions_stop_their_records`:
before a row that is off the ledger (`removed <> 0`) is deleted, it
empties the link of that household's records on it and stamps them, in
one UPDATE, ahead of the foreign key's own action. It lives in the
database because the foreign key and the cascades from an account or a
connection are writers no application code runs; it names the household
because a transaction id is unique only inside one and a cascade runs
with row security off. Live rows never reach it.

**Who clears it.** Only a link: `equity_movement_answer_follows_link`
sets `stopped_at` to NULL whenever a movement is written with a
transaction, so "Same money" on the returned transfer makes an ordinary
confirmed record of it. A CHECK holds the shape: stopped means unlinked.

**What is still deleted.** `sync.base.release_fronted_movements`, run by
the writers that hard-delete rows, removes only the record of a cost
paid personally (a capitalized cost or one marked reimbursable) on an
active business: it is the other half of a cost that leaves the books
with its row. Never a draw or a distribution, never a contribution the
person confirmed, and never a contribution on a row of money IN — that
is the record of an owner transfer, as the button writes it, and a cost
is money out. The same line is drawn by
`equity.release_withdrawn_fronted` for a charge the bank withdrew. For
each record it leaves on a row already off the ledger, the release
writes one activity line ("kept …, not counted: its transfer is no
longer on the ledger"), so a record never stops silently.

**A pair nobody answered, on a live row.** A transfer's record and a
hand record that repeats it count once while the question waits: one of
the two is left out (the transfer's record, or the hand record when the
transfer's record is a confirmed answer). If the row is then deleted,
both would be unlinked and both would count, with no transfer left to
ask about. So the release stops the half already left out (unlinked,
`stopped_at` set) before the row goes: the other goes on counting, and
when the transfer returns the record that counts is asked about first.
One case needs no stop: when the hand record is itself stopped it
counts nothing, the transfer's record is the one that counts, and it
keeps counting, unlinked, as the one record of money that did move. In
every case capital reads the same before and after the delete. A
stopped record beside a live transfer nobody recorded is only a
question, so a delete of that transfer has nothing to preserve.
Known limit: this is the release's doing, so a live row deleted by a
writer that runs no release (a bare cascade) leaves both records
counting; the trigger acts only on rows already off the ledger.

**A hand record whose open transfer is deleted:
`equity_movement.cover_lost_at`.** A hand record taken to be an open
transfer (nothing recorded on it) counts on its own. When the release
sees that transfer among the rows about to go, it stamps the record
`cover_lost_at`: its transfer was deleted. The record goes on counting,
and while the stamp is set it pairs only with an OPEN transfer — the
deleted one coming back, when its account is linked again or its import
is made again — and is asked about there; it is never read as a repeat
of another transfer already recorded, which would leave that transfer's
record out of capital until answered. So capital reads the same before
and after the delete. The link clears the stamp (the same trigger that
binds the answer to the link); "No, other money" leaves the record
standing alone, where it never pairs. An archive from before the column
lands every record unstamped, pairing as it did.

**When the transfer comes back.** A stopped record is an ordinary
candidate for the pairing above, in the later rounds. Paired, the
person is asked and it still counts nothing: the transfer may be other
money, and a figure that rose on a match alone would rise on a delete
or an arrival nobody chose. "Same money" links it (and clears the
stop), and it counts from then; "No, other money" leaves it standing
alone and still stopped, while the transfer is recorded as the button
records it — the amount is in capital once after either answer. Beside
a transfer already recorded, the transfer's own record goes on counting
while the question waits. There is no "count it anyway": a person who
knows the money moved some other way deletes the record and types it
again.

**The clients.** Each movement carries `not_counted`: the sentence
above, written by the server from the same rule the figure uses
(`equity.list_movements`), or null. Only a linked row the feed itself
took back is called the bank's doing. The page and the phone show it as
one muted line under the kind and grey the row; an older client shows
the row plainly and the figures are right regardless, because they come
from the server.

**A record the bank's withdrawal left with nothing to ask.** A
contribution, draw or distribution linked to a transfer the bank feed
withdrew (not the record of a cost paid personally) is kept and not
counted; a re-numbered twin carries the link and it counts again. When
no twin comes, nothing asks about it: a linked record never pairs. So
`capital.withdrawn` counts them (`equity.withdrawn_records`) and
`capital.withdrawn_note` is the sentence the page and the phone print
beside the questions, and the balance sheet adds to its `reconcile`
lines: "1 record's transfer was withdrawn by the bank — delete it, or
record the money again when it arrives." The record stays uncounted
either way. A row a person retired is not called the bank's doing and
is not counted here. An older client reads neither field and shows the
record's own `not_counted` line, as before.

**Restore.** `stopped_at` travels with `equity_movement`. It lands only
on a record that lands unlinked: a link that lands is never stopped (the
linked row says whether it counts). An archive written before the column
lands every record not stopped, as it read there. A linked record whose
transaction does not land is unlinked by the restore; it lands stopped
when the archive itself held that row as removed, and counting when the
row was live or is not in the archive at all.

**An older server during an upgrade** (new schema, older code) reads no
`stopped_at` and counts a stopped record until the new code serves; the
trigger already keeps the fact for it.

**Locks.** The stop runs inside the deleting statement, under the
household's pairing lock every row-deleting writer already holds, so a
stop and its delete are one act and an answer either lands before it or
finds the record as it now stands. `entities.delete_forever` takes the
pairing lock first as well: it removes the same records from the
business's side.

## Social Security after the owner's W-2 wages: `selfemploy.owner_w2_wages`

Schedule SE charges Social Security (12.4%) on net self-employment
earnings only up to what is left of the year's wage base after the
owner's own W-2 Social Security wages for the same tax year. Medicare
(2.9%) has no base and is unchanged. The ONE function that decides which
wages count is `selfemploy.owner_w2_wages(conn, entity_id, year)`;
`_se_tax` takes its figure, and `estimated_tax` (the Tax tab, the
set-aside card and the quarterly installment, on web and phone) is its
only caller.

### Whose business it is: `business_entity.owner`

Each business says whose it is (migration 239): `owner` is `primary`
(the primary earner), `spouse` or `unknown`, default `unknown`. It is
the only fact that says whose W-2 wages may close the business's wage
base, because a W-2 says whose it is and a business does not otherwise.

- `primary` nets the primary earner's W-2 Social Security wages; `spouse`
  the spouse's. `unknown` nets NOTHING: the figure may be high, never low,
  and the note says so and where to set it.
- A sole proprietorship or single-member LLC: the setting is the owner. A
  multi-member LLC: the setting names the person who is the member marked
  as this household, and only that member's share is netted; with no
  member marked, or the shares incomplete (`_household_unavailable`),
  nothing is netted and the note says which of the two it is. The other
  members' wages are never known and never netted. An S corporation owes
  no SE tax here.
- Every business that existed before migration 239 is `unknown`, so its
  figure is the un-netted one until the owner sets it. The demo's
  business is seeded as the primary earner's (the demo cannot save it),
  with a confirmed W-2 for each finished year: a past year nets it, the
  running year says its W-2 is not in yet.
- The door: `POST` and `PATCH /api/business/entities` take `owner`
  (optional). A body that does not name it leaves the stored value as it
  is, so an older client never resets it. The reply carries `owner` and
  `owner_options` (`[{value, label}]`: Primary earner, Spouse, Not set),
  which the web and phone pickers print in order. An older server sends
  neither, and the clients draw no picker.
- Export and restore carry the column; an archive written before 239 has
  none and its businesses land `unknown`; a value outside the three lands
  `unknown` and the summary says so.

### Which wages

- The W-2s marked as the setting's person (`income_documents.owner`).
  **Box 3** is the Social Security wage, and only box 3: a box 3 read as
  0 is a real 0 (a job outside Social Security — some public employers,
  clergy, some students — has a real box 1 and no Social Security wages).
  A W-2 whose box 3 was not read counts as 0 Social Security wages, and
  the note says the box was not read, so the estimate may be high. Box 1
  never stands in, and neither does `income_annual.primary_wages` /
  `spouse_wages` (a return's box-1 wages).
- **Which year: the estimate's own tax year, only.** A year's W-2
  arrives the next January, so the year in progress — the year the
  clients ask about — has none: it nets the paychecks already received
  from payers marked as the person's (below), and nothing when there are
  none; the note says no W-2 of that year is on file yet, that the
  estimate may be high, and that wages count once the year's W-2 is
  added. No earlier year stands in: an owner
  who left the W-2 job would have last year's wages netted against a year
  with none (the estimate low), and a box 3 capped at an earlier year's
  lower base would reopen room in this year's (Social Security charged
  that a capped earner does not owe). A figure that can read a tax
  estimate low is not guessed. A later year's W-2 never counts either.
- **Only a W-2 a person said is theirs**, for either person: one marked
  `income_documents.owner_chosen` (`specs/w2-wages.md`, "Confirmed
  whose": the upload's whose-is-it answer, the stored list's owner change
  or **Confirm whose**, an archive of either). An app older than the
  question, and a restore of an older archive, file a W-2 under the
  primary earner when the year has none yet (`taxdocs.unsaid_owner`), a
  spouse's included, and leave it unmarked, so netting it could read the
  estimate low. An unmarked W-2 of the year — under either person —
  counts for nobody, and the note says how many there are, that the
  estimate may be high, and where to confirm them.
- **One form, once.** A second upload of the same W-2 is its own row
  (migration 225). The tax documents' own "looks like the same W-2"
  (`taxdocs.w2_matches`: the same read box 1, no EIN last four telling
  them apart, a missing EIN matching) groups them, and a group counts
  once, at its smallest box 3 (an unread box 3 in it counts the group as
  none), and the note says so: counting a form twice would read the
  estimate low. Nothing stored records a person's "a second W-2" answer,
  so two real identical forms count once too — the estimate may read
  high, never low.
- **One employer, once a year.** Two confirmed W-2s of one person and
  one year from one employer (the same EIN last four, or the same name)
  are taken as an original and its correction: only the smaller counts,
  and the note says "2 W-2s from <employer> are stored for 2026; the
  smaller is counted — remove the one that was replaced." Different
  employers still add up.
- **A box 3 out of bounds** (beyond what the tax-document doors accept,
  or negative) is a box 3 not read.
- A W-2 not yet marked whose counts for nobody.
- A business set as a person shares that person's ONE wage base with
  their other businesses (below).

### This year's pay with Social Security withheld: `paychecks.received`

For the year in progress, while the person has no confirmed W-2 of that
year, `owner_w2_wages` counts the job pay with Social Security withheld
already deposited this year, and says `source: "paychecks"`; once the
year's W-2 is stored and confirmed it replaces that figure (`source:
"w2"`). A finished year never counts paychecks: its W-2 is the figure.

- **The unit is one paycheck series** (`paychecks.series_key`): a
  payer's deposits into one account under one normalised bank
  description (`series_words`: month names out, then only the words the
  bills match on, `budget._match_words` — so a trace number, a date or a
  month does not split it). A payer and account with more than three
  one-off descriptions is ONE series (its description keeps changing;
  an answer covers the deposits it was given for, by their own
  description, and never more, `specs/w2-wages.md`, "Before the W-2"),
  so no question ever lists more than one row per payer, account and
  normalised description. Two employers paid through one payroll
  processor are two series; two people paid by one employer into one
  account are one series, which no answer can split (below).
- **The proof is the household's answer, per series:
  `paycheck_ss_withheld`** in the household's settings, beside the
  paycheck words: `{series key: "primary" | "spouse" | "no"}`. "primary"
  / "spouse" say the series is that person's JOB PAY WITH SOCIAL SECURITY
  WITHHELD; "no" says it is not (a pension, benefits, pay outside Social
  Security). A series not in it has not been asked. Only a person's
  "yes" ever counts: the paycheck rules (pay words, a cadence) also pass
  a pension or a public-sector payroll outside Social Security, so the
  rules alone are never the proof. A series the bank tags as a pension,
  unemployment, a refund, interest or dividends
  (`paychecks.NOT_WAGES_TAGS`) is offered with "No" shown and is not
  asked about in the note.
- **What counts of a "yes" series** (`paychecks._one_series`, read over
  the last 365 days): nothing when two deposits land on one day, or the
  checks fall into two sizes that alternate (two people's pay), or no
  single cadence holds over at least four checks, or (paid more often
  than every 12 days) its regular checks alternate between two tight
  sizes, each within 2% of its own median, over six or more
  (`_two_alternating`: two people a week apart, however small the gap
  between their checks) (`problem`, said in the note, the estimate reads
  high). Two people's EQUAL checks a week apart read exactly as one
  weekly payroll; that shape is why a weekly series is asked a different
  question (below). Otherwise only its regular checks:
  posted (never pending), within the usual check size's band, no closer
  to the check before than the usual gap allows (an off-cycle or
  outsized deposit — a bonus or a reimbursement run through payroll — is
  left out), dated January 1 to `today` (never projected forward), less
  money paid back to the same payer into the same account this year (a
  reversed paycheck: a transfer or payment back, never a purchase at the
  employer — `reporting.payer_flows_between`), floored at 0. What is guaranteed is that pay still
  to come, an unanswered series, a "no" series and a series that reads
  as two people's never count; a regular check is take-home pay, which
  is box 3 less withholding for an ordinary payroll, but the app cannot
  check that for any one employer, and the note says the figure rests
  on the household's answer.
- **The question**, web and phone, beside the estimate, for every series
  of the year (`paycheck_series: [{key, question, answers: [{value,
  label}], name, employer, description, account, cadence, typical,
  answer, suggested, problem, uncovered}]`, only while paychecks are what would
  count). The server words it (`paychecks.ANSWER_WORDS`) and the clients
  print it as sent, under the payer the bank's description (card numbers
  cut to the last four, at most 80 characters), the account, the cadence
  and the usual check.
- **Rows name the employers** (`employer`, `paychecks.employer_words`):
  when one payer — a payroll processor — has two or more series of the
  year, each row carries the words of the description it prints (the
  same 80 characters) that every deposit of the series carries and NONE
  of the payer's other series does, leaving out the payer's own name,
  payroll words, and any word equal (in any case) to a first or last
  name of a member the household entered on a business
  (`paychecks.member_words`, compared as a bank line spells it: accents
  dropped, and a name with an apostrophe or hyphen also matched joined,
  "O'Brien" as OBRIEN), in the bank's spelling and order, at most
  60 characters. A series of one deposit names nothing (its words may be
  that check's own reference). The function cannot tell a person's name
  from an employer's, so it names only words that are stable and
  distinguishing, and stays `null` otherwise: "GUSTO PAY INVENTED MILLS" beside
  "GUSTO PAY INVENTED FOUNDRY" names "MILLS" and "FOUNDRY". A bank line's
  field labels and their values are never read: everything from "IND
  NAME", "IND ID" or "INDN" on (the person the payment is for), and any
  "LABEL:" field with the word after it. Both clients print it after
  the payer: "<payer> for <employer> into <account>, …". Nothing new is
  stored. `null` for a payer with one series, and where the printed
  descriptions carry nothing to tell the series apart (the same
  description into two accounts: the account tells them apart; a name
  past the 80th character; a fold whose descriptions share no word
  beyond the payer's): the row stays as it was. **Older client**:
  ignores it. **Older server**: sends none, and the row reads as before. A series paid every two weeks or less often: "Is Social
  Security withheld from this pay? Pensions, benefits and some
  public-sector pay are not." — "Yes — the primary earner's job pay" /
  "Yes — the spouse's job pay" / "No — not wages with Social Security
  withheld". A series paid more often (every week): "This pay arrives
  every week. Is all of it one person's job pay with Social Security
  withheld?" — "Yes — all of it is the primary earner's" / "Yes — all of
  it is the spouse's" / "No — it is two people's pay, or not wages with
  Social Security withheld". A household of two or more people is also
  offered "two people's pay" as an answer of its own, listed last
  (`joint`; `specs/person-attribution.md`, "Income by person"), which
  counts for nobody here. The stored value is primary | spouse | no |
  joint either way. It sends `POST /api/business/paycheck-series {key,
  answer}` ("none" forgets).
- **Older client** draws no question and counts nothing new; **older
  server** sends no `paycheck_series` and no door. **Restore and
  mirrors** carry the key as they carry the household's settings; a
  restore keeps only valid keys answered `primary`, `spouse` or `no`
  (`restore._paycheck_ss_answers`). An archive without it has nothing
  answered: nothing counts until the household answers.
- **Said beside the figure:** "This business is set as the primary
  earner's: the estimate counts $X of 2026 pay you said is their job pay
  with Social Security withheld, received so far, as their W-2 Social
  Security wages, leaving $Y of the $B Social Security wage base. Pay
  still to come is not counted, so the estimate may be high." (with a
  weekly series counted: "…withheld — including weekly pay you said is
  all theirs — received so far…"); for a
  series that reads as two people's: "The pay from <payer> is not
  counted: it arrives as two sets of checks in the same pay periods, and
  the app cannot tell two people's pay apart from one payer. The
  estimate may be high."; one without a cadence yet: "…it does not yet
  arrive as one regular paycheck…"; for unanswered series: "1 paycheck
  this year has not been said to be job pay with Social Security
  withheld, so it is not counted and the estimate may be high. Answer
  beside this estimate."

### One wage base per person: `selfemploy.person_se_room`

Schedule SE adds one person's net self-employment earnings across all
their businesses before the wage base applies once. The ONE place the
base is split is `selfemploy.person_se_room(conn, person, year,
w2_ss_wages)`; `estimated_tax` is its only caller, and `_se_tax` takes
the room it gives.

- **Who shares.** The person's active businesses set as theirs, S
  corporations aside, whose household earnings can be measured: a sole
  proprietorship or single-member LLC (its whole profit), a multi-member
  LLC with complete shares and a member marked as this household (that
  member's share only — the other members' bases are their own). A
  business not set, a partnership with nothing marked or shares
  incomplete, and an archived business are left out: each is charged as
  if alone, the full room, which can read high, never low.
- **Earnings.** Each business's taxable profit as its own estimate
  figures it (`selfemploy._profit`, the part of the estimate before any
  tax), times 92.35%, the household member's share for a partnership. A
  loss is floored at 0: it never lowers another business's estimate
  (Schedule SE would net it, so the estimate can read high, never low).
- **The split.** The room is the year's base less the person's W-2
  Social Security wages (`owner_w2_wages`), applied once. Each business
  gets room in proportion to its earnings, in whole cents, the leftover
  cents to the largest remainders, ties by business id — so the rooms add
  up to the room exactly and no order of creation or reading changes
  them. A business whose share is at least its earnings is charged
  Social Security on all of it; the shares together charge exactly what
  one base would on the combined earnings when no business has a loss.
  Profit so far is split by profit so far; the year-in-progress
  projection by each business's own projection.
- **$400.** No SE tax is due when the person's combined earnings are
  under $400 (IRC §1402(b)(2)), so the test reads the combined figure,
  not the one business's.
- **Said beside the figure:** "1 other business is set as the primary
  earner's, and together they share one wage base: this business's share
  of the $X left after W-2 wages is $Y, in proportion to each one's
  profit." ("of the $X wage base" when no W-2 wages are counted). A
  business of the same person that is left out is still said: "1 other
  business set as the spouse's is figured separately, so together they
  may be charged Social Security past the wage base: the estimate may be
  high."
- **Clients** print the note as sent; the reply's shape does not change,
  so an older client, a stale tab and a restore need nothing: the split
  is worked out on every read from what is stored, and no figure of it
  is kept. Changing one business's books, owner or shares moves its
  siblings' estimates on their next read.

### Said beside the figure

`ss_wages_note` is the server's sentence, which both clients print as
sent under the SE tax line (below the loss note; an older server sends
none and nothing is printed). It is null when there is no profit to
tax — the taxable profit so far is 0 and so is the projection's (a loss,
or no revenue yet): W-2 wages only move the Social Security part of a
profit, so no wage or paycheck sentence may say the estimate is high
under a $0 estimate. `profit_before_floor` is the line's sum before the
floor at 0 (net less the deductions it prints); both clients print a
negative one as "a loss of $X, so $0 taxable", and a line whose taxes
are all $0 as "no tax" rather than "SE tax $0 → $0". It names the
person from the setting:

- wages counted (a business set as the spouse's): "This business is set
  as the spouse's" (a multi-member LLC: "The member marked as this
  household is set as the spouse"), then "their 2026 W-2 Social Security
  wages of $X", and either the part of the wage base they leave or that
  they already reach it (Medicare only);
- set, with W-2s of that person for the year but none confirmed: "This
  business is set as the primary earner's, but their 2026 W-2 wages are
  not counted until a W-2 is confirmed as theirs.";
- any W-2 of the year under a person and not confirmed (either person),
  a line: "1 W-2 for 2026 is not confirmed whose, so it is not counted
  and the estimate may be high. Confirm whose it is under Stored tax &
  income documents on the Import page." (plural: "2 W-2s … are …, so
  they are … Confirm whose each is …");
- set, with no W-2 of that person for the year: "This business is set as
  the primary earner's, but no 2026 W-2 of theirs is on file yet, so no
  W-2 wages are counted and the estimate may be high. Wages count once
  the year's W-2 is added.";
- `unknown` while the household has W-2 wages on file: that they are not
  counted because the business does not say whose it is, the estimate may
  be high, and the setting is on the business's details;
- a multi-member LLC with no member marked, or with the shares
  incomplete: that the wages are not counted and why, the estimate may be
  high;
- a W-2 counted once for a duplicate, a box 3 not read, a W-2 not marked
  whose, the shared wage base or other businesses figured separately: a
  line each;
- not set and no W-2 wages on file: null.

- **Not modelled:** the 0.9% Additional Medicare Tax (it is not charged at
  all, so it needs no Medicare wages yet).

## Deadlines: `compliance.obligations`

Beside the state's annual report and the owner's own entries, the
calendar derives the federal dates for the entity's structure and year:

- the quarterly estimated-tax payments (owners of a pass-through:
  sole proprietor, single-member LLC, partnership, multi-member LLC,
  S corporation; a C corporation's own estimates for a C corporation);
- the 1099-NEC/1096 filing, January 31, when the business paid any
  vendor the 1099-NEC amount for the year before;
- the annual return: Schedule C with the owner's Form 1040 (April 15)
  for a sole proprietor or single-member LLC, Form 1065 (March 15) for a
  partnership or multi-member LLC, Form 1120-S (March 15) for an S
  corporation, Form 1120 (April 15) for a C corporation.

Every federal date that falls on a weekend or a federal legal holiday
(Washington, D.C.'s Emancipation Day included, observed on the nearest
weekday) moves to the next business day — `compliance.business_day`, the
one rule `selfemploy.quarterly_deadlines` reads too, so the estimate's
`next_deadline` and the calendar name the same day.
