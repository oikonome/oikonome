# Money by person (spec)

A household is several people. Every counted charge and deposit belongs,
in shares, to the people of the household or to **Shared**, decided by the
household's own rules with a person's hand edit on top. This note is the
contract; `engine/people.py` owns the people themselves and
`engine/attribution.py` is the one place that decides whose a row is.

Who can sign in (`users`, owner / member / viewer) is a different list.
A child is a person money is spent on and has no login; a login is not a
person until someone links the two, and nothing depends on that link.

## The people

`household_members` (tenant-scoped, row-level security like every other
household table): `id` (uuid, kept for life), `name`, `colour`, `sort`,
`archived_at`, `created_at`.

- **Shared is not a row.** It is the absence of a person: wherever a person
  is named (an account's default, a rule's part, a hand edit) Shared is
  written as no person (`NULL`, or `"shared"` at a door). A household with
  no people at all is a household whose every figure is Shared.
- **Names are unique among the live people, ignoring case and runs of
  spaces** ("Sam" and " sam " are one name). An archived person's name may
  be taken again.
- **A person with history is archived, never deleted.** History is a tax
  role period, an account default, a rule part or a hand edit naming them.
  A refused removal says which: a person holding a role is told to give
  that role's periods to someone else first, or archive them instead;
  anyone else is told to archive them.
  An archived person keeps every figure already theirs and is offered for
  nothing new: a rule, an edit or a default naming an archived person is
  refused with words ("Sam is archived — unarchive them first"), so a stale
  tab cannot write to someone the household retired. A person with no
  history may be removed outright.
- A name is stored with zero-width spaces and byte-order marks taken off
  its ends and runs of spaces collapsed, before it is compared, so two
  names that print alike are one. A zero-width joiner inside an emoji
  sequence stays.
- Bounds, each refused with words at the door, never trimmed: a name is 1 to
  40 characters with no control characters; at most 24 live people (and 100
  in all, archived included); a colour is `#rrggbb`. A new person with no
  colour takes the first colour of the palette no live person uses.
- **Order** is `sort`, then name. The reorder door takes the live people's
  ids in their new order and must name each of them exactly once.

### The two tax roles

The tax pages speak of the **primary** earner and the **spouse** (a
business's owner, a W-2's owner, whose pay a paycheck series is). They stay
stored as they are; `member_roles` says which person each role is, as one
timeline per role. Each row starts a period: `since` empty is the period
from the start, a date the period from that day on; a period's person
empty is "no one" from that date (an opening "no one" is no row). One
period starts per role and day, and one opening period per role. A row
names a person of the household and goes only if that person is deleted,
which history prevents. Archiving a person leaves their periods theirs.
One person never holds both roles on any day. The spouse is optional.

**A stored timeline is in normal form**: no two neighbouring periods have
one holder, and none opens with "no one". So a role nobody holds on any day
is no rows; "never set" and "cleared" are one state, asked again.

**The one operation** (`people.change_roles`, steps built by
`people.assign` and `people.redate`): "from `from` until the role's next
period start, the holder is X" (X a person or no one). `from` left out is
the start of the period holding the household's today
(`localtime.household_day`, never the server's date), `"start"` the opening
period, or a date: an existing period starting there is rewritten,
otherwise the period holding the date is split there. Every change a
person needs is one of these, or the one other step, **re-dating a move**
(`{from: its date, to: a new date}`), which moves that one boundary and
leaves every holder as it was; the new date must fall strictly between the
moves either side.

| Change | Body |
|---|---|
| set, or correct the period holding today | `{role, member, seen}` |
| move from a date | `{role, member, from: date, seen}` |
| clear | `{role, member: null, seen}` |
| remove a move | `{role, from: the move's date, member: the holder before it, seen}` |
| change a move's date | `{role, from: the move's date, to: the new date, seen}` |
| pull a first dated period back to the start | `{role, from: "start", member: that period's holder, seen}` |
| swap the two roles | `{swap_from: "start" \| date, seen_primary, seen_spouse}` |

**One request, judged once.** Under the people lock (bounded: "busy, try
again" behind a restore), both timelines are read into a working copy, the
request's steps (a swap is two) are applied in order with no normalising
between them, then normal form once, then the rules once on what the
request leaves; one failing refuses the whole request and nothing is
written. Otherwise only the difference is written.

- One person never holds both roles on any day (409, the words name the
  role they hold, from which day, and the two ways out).
- An archived person may hold a period only where it overlaps one they held
  in the same role before the request: lengthening or shortening their
  period is allowed (removing or re-dating the move after it), a new period
  or the other role is not (409).
- No move starts after the household's today (400), except a date where a
  period already starts (only a restore brings one), which can still be
  changed or removed.
- `seen` is the role's `role_version` as shown; any other is refused 409
  "The primary earner changed meanwhile — reload". An empty role's version
  is `"none"`, which is what a client that asks only about an empty role
  sends. A step without `seen` is refused 400.
- A swap takes both holders on `swap_from`, which must be live people; from
  a date it is refused when either role has a move after that date.
- `dry_run` checks the change and saves nothing, and says how many pay
  deposits the change moves to another person (`would_move`, and
  `would_move_text` in words): every deposit answered as a role's pay,
  decided with the timelines as they are and as the change would leave
  them. It reads with no lock, and is charged to the counts' hourly budget,
never the writes'.

**The older body** `{primary?, spouse?}` (no `role`) still works: each role
whose value differs from today's holder is given to it from the period
holding today, in one request; a value posted back as it is (an archived
holder an older page cannot show included) writes nothing, and no version
is checked. An older page changes one role a tap and posts the other as it
last read it, so a body whose two roles both differ from today's holders
while either has a dated move was read before a change it cannot show: it
is refused 409 "The roles changed meanwhile — reload", as a stale version
is, and nothing is written. Without a dated move both are written, as
before.

`GET /api/people` answers `roles` (each role's holder on the household's
today, archived included), `role_timeline` (each role's periods in date
order, `{from: "start" | date, member, archived}`; a role first held from a
date opens with its never-set part as a line of its own), `role_version`
and `roles_set` (the roles with at least one period). A change's reply is
the same listing, so a second change sends the new version without a
reload. `people.timelines`, `holder_on` and `periods` are the read every
page that splits pay by role uses.

A restore decides each role whole, under the people lock, on the household
as it was before the role rows land: a role the destination holds stands
(the archive's rows count as already present); one naming a person the
restore did not land is left out; one that would make a person hold both
roles on some day, against the other role as it will stand, is left out;
otherwise every row lands, in normal form (a row normal form drops is
malformed).

### Doors (`web/api_people.py`)

| Door | Does |
|---|---|
| `GET /api/people` | the people (archived ones last, flagged), the roles with their timelines and versions, the palette, the bounds and `shown` |
| `POST /api/people` | add `{name, colour?}` |
| `POST /api/people/{id}` | rename and/or recolour `{name?, colour?}` |
| `POST /api/people/order` | `{ids: [...]}`, every live person once |
| `POST /api/people/{id}/archive`, `/unarchive` | archive / bring back (unarchiving refuses a name a live person now holds) |
| `DELETE /api/people/{id}` | only a person with no history; otherwise refused, saying to archive |
| `POST /api/people/roles` | one role change, a swap, or the older `{primary, spouse}` (above) |

Writes are for a person who may edit the household's data (owner or
member); a collector token and a viewer are refused, as everywhere.

### The old owner labels

Before this, an account could carry a free-text owner label
(`accounts.owner`) and a charge an override of it
(`transactions.owner_override`). The people migration turns each distinct
label, with case and runs of spaces folded, into a person — except a label
that means everyone (joint, shared, household, family, both, ours), which
means Shared and becomes no one. Each account's label becomes its
`default_member_id`, the person a charge on that account belongs to when
nothing more specific says otherwise.

An account's person and `default_member_set_at`, when it was answered, are
one pair: every writer writes both, and every copy, merge and restore moves
both or neither. Both empty is an account **never answered**; a stamp with
no person is **Shared on purpose**. A label naming a person, or meaning
everyone, is an answered account after the migration, and after a restore
of an archive written before it (the same conversion, which only fills an
account never answered). A relink carries the pair to the account's new
id; a restored account merged onto its live twin gives the pair only to a
live account never answered. The old columns stay in the table and nothing new
reads them; the old owner filter on Transactions answers by mapping its
label to the person it became (below, "Older clients").

## Shown only with two people

Nothing by person is shown until the household lists **two or more active
people** — people, not logins: a person keeping the books alone turns it on
by adding a second person, who needs no login. `people.shown` is the one
place the rule is written; `GET /api/people` answers it as `shown`, and no
client counts people itself (a reply without it, an older server, reads as
not shown).

Below two, every reply is what it was before there were people: no ledger
row carries `people`, the person filter of the month browse answers 409,
the old owner list answers the owner labels, the rules list is empty, a
split's preview names no lines' people, and the Doctor names no rule a
merge turned off. The member list, the
palette and the roles are always there: Settings is how a second person is
added.

**Stale tab.** Every door that writes a by-person choice — a charge's or a
line's people and their clear, a rule's set, enable, seen and delete, an
account's person — checks `shown` inside its own transaction, after the
people lock, and below two refuses 409 "By person needs two people in the
household — add a second person under Settings → Household." A dry run is
refused alike. The person filter is a read: it asks `shown` once, with no
lock.

The **old owner doors** (`POST /api/accounts/{id}/owner`,
`POST /api/transactions/{id}/owner`) keep answering older clients and are
not refused except as below; below two active people they save the label
only. With two or
more, a label naming a person or meaning everyone sets the account's person
(answered now) or the charge's hand edit; a label taken away from an
account leaves it never answered — an older client that removed a label
said "no owner", not "Shared on purpose" — and from a charge clears its
hand edit. A label on an **account** that names no one (and does not mean
everyone) is refused there, 409 "This household answers accounts by
person now — update the app to choose this account's person.", and
nothing is written: no current client shows or filters by an account's
label once people are shown (only an older client's owner filter still
would), so saving it would be a 200 for a word no figure uses. The charge
door is unchanged and keeps saving such a label.

Labels become people **only** in the people migration and in a restore of
an archive written before it (`people.from_owner_labels`). Adding the
second person later converts nothing: an account labelled while there
were fewer than two people is never answered until someone answers it.
So once people are shown, both clients take the Owner box off the
account's edit row (web Accounts page and Manage accounts, phone
Accounts sheet) and point to the accounts list under Settings →
Household; below two people the box is there as before.

**Nothing stored changes** when the views hide: rules, hand edits, account
persons, roles stay, and apply again the moment a second person is active.

## Locks

Every holder of more than one of these takes them in one order and never
asks for an earlier one while it holds a later one: **the file-storage
lock → the pairing lock → the merchant-identity lock → the people lock →
rows (accounts, member_roles, person_rules, transactions,
transaction_splits, household_members) → the settings row**.

A person's door takes the people lock through `people.lock_for_request`:
waited on at most the request bound (`reanchor.REQUEST_LOCK_WAIT_MS`), then
503 "busy, try again" with `Retry-After`. A restore holds the lock from
the moment its people land to its end — minutes on a large archive — and
a door queued behind it would otherwise pin a pooled connection that long.
The restore, the conversion of old labels and the workers wait as long as
it takes. A charge's door takes the pairing lock first (it finds the live
row under it), then the people lock. No door counts what a change would
move while it holds the people lock: the count runs before it, and what
the door writes is judged again under it (an account a relink moved since
the count answers "reload", never "saved").

Any operation that may move or write a person's id — a merchant rename,
merge, fold or re-resolve carrying the rules on those merchants, a
category rename, the stale-split sweep keeping lines' people on the
charge — takes the people lock first, right after the locks above it and
before it reads what it will act on, whether or not anything turns out to
need moving. A request takes it bounded (busy after the bound); a worker
or nightly pass waits as long as it takes. So a person's removal, which
reads every place a person is named, never sees the id in neither place,
no edit made meanwhile is overwritten with a value read before it, and a
charge's people door and a merge never wait on each other both ways.

The same rule, case by case:

- **Request doors bound every contended lock**, the first one included:
  the merchant rename, merge and undo doors take the identity lock through
  `merchant_identity.lock_identity_for_request`, then the people lock
  bounded. A door holds the bounded people lock before it calls an engine
  helper that takes it (`splits.set_split`, `merchant_dedup.rename` and
  `undo`), so the helper's own unbounded take is free and never waits on a
  request's behalf. A split's dry run writes nothing and takes no people
  lock.
- **A charge's line edit or clear** holds the charge's row (`FOR UPDATE`)
  after the people lock, as every writer of a split's lines does, and
  answers 404 when the line is gone rather than "saved" for nothing. A
  line from a store receipt is refused for a clear as for an edit.
- **A sync step that moves a charge or an account** — the re-anchor carry,
  a twin's retirement, a pending hold settling into its posted row, a
  re-id of a feed's rows, a relink and a restored account's merge — takes
  the people lock straight after the pairing lock
  (`reanchor.hold_pairing_and_people_locks`), before any row and before
  the settings row.
- **A sync page, a feed's removal, a vanished hold's retirement and a
  file import** take the people lock at the start of their own
  transaction, before the first row they write — not later, in the step
  that carries people — since a lock asked for after a row is a lock
  waited on while holding it. A file import takes it with the ledger
  locks (`bulk_import.hold_ledger_write_locks`), waited on as its caller
  chose: bounded at a person's upload, unbounded under the folder-import
  worker (`bulk_import.importer_waits_unbounded`).
- **A person filter** works on one month's list: beside a search, a
  bucket's, a spend view's or a counted category's rows it answers 400
  with words. The ledger download takes the same filter with the same
  refusals.
- **A delete of whole rows** (an account purge, an import undo, erasure,
  the demo wipe, clearing a split) takes no people lock: a delete only
  removes references. A delete whose lines' people are kept on the charge
  (the stale-split sweep, a category merge) is a writer and takes it.
- **A rule on a merchant** is checked again under the people lock: a
  merchant merged away since the count answers 409 "merged … reload",
  never a rule saved on a merchant nothing shows.
- **Every move of a bank string between merchants** goes through
  `merchant_identity.reconcile_raws` (a rename, a merge, an undo, a
  reviewed name map), which takes the people lock and carries the
  merchant's person rule with the string: moved to the survivor when the
  merchant was retired into it, copied to the string's new merchant while
  the old one keeps rows of its own.
  A feed that only renames a merchant goes through
  `merchant_identity.resolve_again`, which takes the same lock and moves
  the rule; a charge the feed gives to another payee leaves it where it is
  (specs/merchant-identity.md).
- **Undoing a merge** gives the store a string goes back to a copy of the
  person rule the store it left has today, following `merged_into` to
  wherever that store lives now (a later merge or a nightly fold
  included). The store it left keeps its rule; an undo never deletes or
  re-points a rule, and a store with a rule of its own keeps it; a paused
  rule is copied paused. When the
  store it left has no rule in force, the restored store gets none. No
  journal of which rules a merge moved is kept: a rule a merge moved onto
  the survivor stays there after the undo until the person changes it.
- **A person filter on the month list** decides each row of at most one
  month (`attribution.FILTER_DAYS`) and matches nothing below two people.
- **The old owner doors** judge whether a label names a person once,
  under the bounded people lock, whatever the household's size.
- **The conversions of old labels** (`people.from_owner_labels`,
  `people.overrides_as_edits`) take the lock before they read a label.
- **Every column that can hold a person's id** is read by a removal
  (`people._HISTORY`), and every writer of it takes the lock.

## Older clients

New fields are additive. The old `owner` filter keeps answering by mapping
a label to the person of that name (folded as above) once by person is
shown, and the old owner list door then answers the live people's names;
below two active people both answer as they always did.

Every other reader that takes an owner or prints one follows the same
rule, so no reply offers a person's name that its own filter then reads
as a label. Once by person is shown: the assistant read tools
(specs/mcp-endpoint.md) filter by whose a charge is and print the person
on each row and account (their owner list is every name a row may print
and Shared; their totals count a divided charge whole and say how many); `GET /api/reports/networth?owner=` sums the
accounts answered as that person's, or the ones Shared on purpose for a
word meaning everyone (`data.accounts_of_owner`; an account never
answered is in no owner's view); and the continuity packet tags each
account with its person. A name that is no live person keeps the label
reading, and below two active people all of them read the labels.

## Whose a row is

`engine/attribution.py` holds the one decision, `shares_for(conn, ids)`
(or `shares_for(conn, where=…, params=…)` over a page's own WHERE, a
fragment over `transactions t` alone with positional parameters): for
every row, and for every split line of a split row (line 0 is an unsplit
row), the people it belongs to as fractions of one, and the source that
decided it. It reads stored inputs only — one read of the rows, one of
their split lines — and the request's context (`attribution.context`: the
rules in force and each account's person, read once per request; a dry run
hands its own). The steps run in this order and **the first that answers
wins; answers are never blended**:

1. a person's hand edit of the line, else of the whole charge (`user`)
1a. a paycheck's pay answer (a deposit only; below, "Income by person")
2. the tag of the bill the charge was matched to — not read
3. the Amazon account of the order matched to the charge, once a person
   has named it (`amazon_account`; below, "Amazon accounts and refunds")
4. the card user the bank reports, once a person has named them for the
   card (`card_user`; below, "Card users")
5. a refund (a credit): the charge it is linked to, else the one purchase
   it gives back (`refund_link`, `refund`; below)
6. the tag of the envelope the charge drew on — not read
7. a merchant rule (the row's merchant id)
8. a category rule (the line's stored category, the underscore and spaced
   forms of a standard key being one key, as the reports fold them)
9. the account's person — its linked group's, decided once from every
   member's answer (below, "An account's person")
10. Shared

Steps 2 and 6 are present and answer nothing yet: a later step gives one
its body without moving any other. A bill or an envelope pool says nothing of
whose its charges are. A charge is matched to a bill when a page reads it
(the bill's merchants and amount bands, a month's occurrence pass); no link
is stored for a step to read, which is why the bill slot is still empty.
"Whose bill is this?" on a bill (below, "Bills") is a shortcut onto the
store rules of step 7 — for a bill with no store that counts its whole
category, the category rule of step 8 — not a step of its own.

A credit (a refund, a deposit) is decided by the same steps as a charge,
plus step 1a for a paycheck the household answered. The Spending figures
count no deposit; the Income figures count only deposits ("Income by
person").

### Where each answer comes from

- **Rules**: `person_rules` (kind, key, shares, enabled). Kinds built now:
  `merchant` (keyed by merchant id), `category` (stored category key) and
  `amazon_account` (the Amazon account's label; its own list and door).
  `shares` is a list of `{member, pct}`; the pcts are positive, have at
  most two decimals and add to exactly 100, each person at most once,
  Shared written as a null member. A split that does not add to 100 is
  refused, never normalised. One rule per kind and key.
- **The account default** is `accounts.default_member_id` (one person, or
  Shared); it is the only place the default lives.
- **A hand edit** is `transactions.people_override` (the whole charge) or
  `transaction_splits.people` (one line), in the shape of a rule's shares.
  A line's own edit wins over the charge's. A hand edit follows its charge
  wherever a person's work on a charge follows it (a settlement, a
  re-anchored row, an export).
- **A line edit exists only on a split the person made** (`source =
  user`). A store receipt's lines are the receipt's reading, rewritten by
  every match run, so on such a charge the editors offer the whole charge
  only and the door refuses a line edit with words. A person re-splitting
  their own charge keeps the people of each line that survives unchanged
  (same category and amount); before it is saved, the split door's dry
  run names the lines whose people the new split would drop — the same
  function the save uses — and the editors print that. The dry run also
  hands out `check`, a fingerprint of the stored lines it read; the save
  ("Save anyway") sends it back and is refused (409, "this charge's split
  changed since it was checked — check it again") when the lines changed
  in between, so it saves only the split its dry run checked; the editors
  say so and run the dry run again. A client from before `check` sends
  none and saves as before. A match run never changes a hand edit.
- **A machine never drops a line's people.** When a split the person made
  is removed by anything but the person — the stale sweep after the bank
  changed the amount, a category merge leaving one line — the lines'
  people become ONE edit of the whole charge first: each line as it stands
  on its own — its edit, else the charge's, else **a share that follows
  the rules** — weighted by amount, percents to two decimals forced to add
  to exactly 100; the common answer when they agree. Its words say so:
  "62.5 % Sam, 37.5 % Kid — your split by line, kept when its lines were
  removed".
- **A category rename never moves a share between people.** When a rename
  makes two of a charge's own lines one, the line that stays takes both
  lines' people the same way (amount-weighted, each line's own edit, else
  the charge's, else the rules' share), before the other line goes; two
  lines that say nothing of their own stay saying nothing.
- **A share that follows the rules.** A kept edit may leave part of a
  charge to the rules: a part whose member is the reserved `"rules"`. The
  steps below the hand edit decide that share when the row is answered,
  and it is combined with the edit's fixed parts into one answer adding to
  the row to the cent ("40 % Kid — your choice; the rest follows the
  rules"). Only the server writes it, when a machine keeps a person's word
  (above); the doors refuse it as input and the editors never offer it. A
  rule change re-answers that share like any ruled row, and "moved"
  counts it the same way.
- The old owner door (older clients) writes a one-person edit only where
  the charge has no edit or a one-person one; over a % split it refuses
  with words.
- The migration turns each old per-charge owner label into a hand edit:
  that person at 100 %, or Shared for a label meaning everyone — except a
  label naming the account's own default person, or meaning everyone on an
  account whose default is Shared, whose charge keeps following the rules. A restore of
  an archive written before it does the same over what it lands.
- An archived person keeps every answer that names them. A new rule, edit
  or default naming one is refused with words.

### Decided when read

Nothing is stored: every reader asks `shares_for` (the Transactions rows,
the person filter, every by-person figure), so an answer is never stale and
no read writes. A change to a rule or an account's person reaches all
history the moment it is saved; a rule's door says how many charges it
moves, and with `dry_run` saves nothing.

**What "moved" means** (`attribution.moved`, used by every count): a
charge moved when its people or their shares changed on any line; a change
of source alone (a rule now gives what the default gave) is not a move.

### Rules follow their merchant and their category

A merchant rule is keyed by merchant id, a category rule by stored
category. They follow in the same place every other merchant- and
category-keyed thing follows (`selfemploy.follow_merchant` /
`follow_merchant_split`, `data.rename_category`):

- a fold or merge moves the loser's rule to the survivor; where the
  survivor has its own and the two differ, the survivor's stands and the
  other is turned off; the rules list shows why and how many charges
  changed person (the charges that carried the loser's key, answered under
  its rule and under the survivor's, counted by `moved`) ("merged into X, which has its own rule — 4 charges moved
  from Alex to Sam"), and the Doctor names such rules until the person
  marks each seen. Switching such a rule back on, or editing it, while
  its merchant or category is merged away is refused 409 with words
  naming where it went ("Corner Gym was merged into Northwind Fitness —
  change Northwind Fitness's person instead"), checked under the people
  lock;
- a PAUSED rule counts as no rule (`attribution._move_rule`): when the
  survivor has no rule in force, the loser's rule in force moves onto it
  and a paused survivor rule it replaces is set aside on the loser's key,
  turned off with a note; two paused rules leave the survivor's paused and
  turn the loser's off. Every note says where the store or category went
  and whose its charges read now against before; the Doctor names it only
  when a charge changed person. A note names where a merged category
  lives today: a later merge of that category rewrites it;
- a split copies the rule to every part that has none, and drops it once
  the old merchant is empty; a part whose own rule is paused keeps it and
  is noted as not having taken the split's rule;
- a category rename or merge moves it the same way.

There is no door that deletes a category. A rule whose merchant or
category no live charge carries is shown as **matches nothing** (computed
in one query), never left silently dead.

### Money by person

A line's money is its exact amount on the page (on Spending, its
reimbursement-netted part, the tab's own figure for it) times each part's
fraction. A by-person figure reads the same counted rows as the household
figure it divides and **rounds where that figure rounds**: each PRINTED
figure is cut between the people by largest remainder of their exact
shares (`attribution.cut_figures`) — each part's floor, then the cents
left over one each to the largest remainders, the earlier part on a tie.
The people and Shared therefore add up to each printed figure exactly,
amounts with fractions of a cent (a file import keeps them) included.

- `by_person_cut(conn, where, params, *, amount_sql, printed, group)` cuts
  figures a page sums in SQL over its own scope; `group` is the SQL that
  puts a line in one figure (a category on the Spending tab, a year or a
  month on the yearly and monthly tables).
- `by_person_rows(conn, {figure: (printed, rows)})` cuts figures a page
  computed from rows of its own (Budget's run of the month), over exactly
  those rows, weighted by their amounts. A row standing for a whole split
  charge takes its lines' answers weighted by their amounts.
- **A total the page computes as the sum of its parts** (Spending's total
  is the sum of its categories) is not cut on its own: each person's total
  is the sum of their cuts of the parts, so a person's total equals the
  sum of their printed categories and the people's totals add to the
  household's.
- **A zero figure** is $0 for each person present. **A non-zero figure
  no counted row weighs** (its rows net to nothing) goes wholly to Shared,
  marked `unplaced` with the words "not placed — no counted charge carries
  it" — never an even split. Nothing is stored.

A suite test holds the adds-up rule over households with splits, refunds,
transfers, card payments, removed rows, linked copies and business rows,
for every Spending range and for Budget.

**Spending** (`GET /api/reports/spending/window?range=&by=person`): with
two or more people the reply gains `by_person`, read in the same request as
the figures it cuts: each person's (and Shared's) part of the total and of
every category, in the order of `categories`. On ranges up to a year
only (`1y` and shorter): a longer range answers `by_person_note`, "By person
covers up to a year — pick 1Y or shorter.", and no parts.

**Budget** (`GET /api/today/full?by=person`): with two or more people the
reply gains `by_person`: each person's part of the variable spending
(`total`) and of each plan row's actual (`rows`, in the order of
`plan_rows`), each cut over the rows the month's own run counted in it
(`budget.bucket_rows` — the rows a row's drill-down lists, an envelope's
overflow slice as the slice). Savings and the plan's excess are no one's
(null). Plans, caps and pools stay the household's: a person's part is
only what was spent. Each printed figure is cut on its own, so each adds up
exactly; a person's Food, carve-outs and Everything else may then differ
by a cent from their own part of the variable spending, as the household's
rows may from its total. Today never asks with `by=person`. The Budget page
does, while the people list it holds says by person is shown, under a key
of its own that its plan and goals cards share, so the page makes one
live-day request; shown is read from the people list as cached and never
waited for (a first visit asks plainly, then once with `by=person` when
the list says shown), and a part is drawn only while shown. A write that
moves whose a charge is (a charge's people, an account's person, the
people list — added, archived, brought back or removed) reads the people
list again, then the reports and the live day. A pay-back between two people moves nothing: a
transfer is not spending.

Nothing else carries a by-person figure: Today, the mails, the Month and
Year views, net worth, the assistant and the exports print the household's
figures only, and a page asked without `by=person` answers exactly as
before. Every login of the household reads every person's figures.

**Cost**, timed on an invented 50,000-row ledger over 17 years
(`shares_for` of 100 ids; Spending by person over a range; Budget by
person on a month already computed), warm 95th percentile of 20 runs:
`shares_for` of 100 ids 1.8 ms (limit 30); the Transactions month filter
costs one listing query plus two `by_person_cut` passes over the month; Spending by person on 1y +207 ms (limit 300), on 3y +690 ms and on
all +1,350 ms (limit 1,000 — hence the one-year bound); Budget by person on
a computed month +9.6 ms (limit 50).

**Bills** (`GET /api/bills?person=<id>|shared`, a month with `month=`):
each payment's person is the steps' answer — a bill names no one. The
figure cut is each spending bill's `paid_amount`, over exactly the rows it
sums (`_month_bill_stats(…, paid_rows=)`): an occurrence's payment and the
fees dated in the month that rode with it, the **settled fees** — fees
dated in this month that rode with a payment homed in another month
(`budget.month_occurrence_pass` returns them as `settled_fee_rows` beside
`settled_fees`), so a month whose only money is a fee prints that fee's
person — and an envelope's pool rows and overflow slices. Cut by
`by_person_rows`, so every bill's people and Shared add up to its paid
figure to the cent; a figure no row carries goes wholly to Shared,
`person_unplaced` and its words. The reply lists the bills whose part for
that person is not zero, each with `person_part` and `person_text`
("Sam's part $35.00 of $70.00"), and `person` with `total`, the sum of
the parts, and `total_text`. With `income=1` — which both clients send;
one built before income by person does not, and gets bills only, with no
income figure, as it always did — an income row is cut the same way: its
received figure over the deposits it sums, each deposit decided as any
deposit is ("Income by person"), with "Sam's part $2,000.00 of $2,000.00
received"; the income parts are summed apart, as `income_total` and
`income_text` (null when none of the month's income is theirs), never
into `total`. Offers and archived bills are left out of a filtered list.
Without `person` the reply is unchanged; the bill's history page lists
its payments with their `people` like any ledger row.

**Merchants** (`GET /api/merchants/catalog?person=<id>|shared`): the list
keeps only the stores that person spent at over the **last 13 months** —
from the 1st of the month twelve months back through today
(`attribution.store_window`) — on the Spending tab's rows (`_spend_scope`:
one sign, reimbursements netted, no deposits, transfers or card payments),
grouped by the name the list shows (`DISPLAY_MERCHANT`) in one
`by_person_cut` over that scope (`attribution.store_spend_by_person`).
The names with a part above zero enter the list's own WHERE before its
sort, limit and offset, so every page lists only that person's stores.
Each row gains `person_spend`; `person` names the person, the window's
first day (`since`) and the words "Sam's spending, last 13 months". Each
store's people and Shared add up to its 13-month figure. The all-time
`total` and the merchant's own page stay the household's.

The Bills and Merchants pages offer the picker (each person, Shared) only
while `shown`, on the web and the phone, and print the server's parts.

**Whose bill is this?** While `shown`, each spending row of `GET
/api/bills` carries `person_stores`: the stores the bill pays (its
merchant identity, `budget.bill_merchant_ids`, in name order), each as
`{merchant_id, name, answer, rule}` — `answer` its store rule's (a
person's id, `"shared"`, or null for no rule in force or a split), `rule`
the rule as the rules list shows it, whose `version` a change sends back.
`person_state` says what the stores say together: `person` or `shared`
(`person` names it) when every store's rule is on and says it, `unset`
when no store has a rule, `mixed` otherwise — stores that differ, a split
or a paused rule — so "mixed" never reads as "not set"
(`api_people.bill_stores`, a fixed number of statements however many
bills). While every rule is on and says the same split (the same people
and percents, in any order), the row also carries `person_split`, that
split's parts; the state stays `mixed`, which is all a client older than
splits knows to do with one. Below two people, and on income rows, none
of these is there: whose a paycheck is comes from its pay answer, given
on the Income page.

**A bill with no store.** A bill that pays no store and is a category
pool — an envelope with `match_category`, counting every charge of its
category — names its category instead: the row carries
`person_categories`, each `{category, answer, rule}` read the same way
from the category rule, and `person_state` / `person` / `person_split`
speak for those. A pool compares categories loosely (`budget._cat_norm`:
case, underscores and punctuation fold) while a category rule is keyed by
the stored spelling, so the categories listed are the stored spellings,
as a rule keys them, that read as the pool's category on a live charge
(a split charge's own category included) or split line — usually one;
the bill's own spelling where no charge carries one yet
(`api_people._pool_categories`: one statement however many bills, none
for a household without such a bill; it reads the ledger's distinct
categories and spells out only those). A bill
with a store never names its category, pool or not: its
stores speak. A bill matched by its words alone that is no pool has
neither: `person_stores` is empty, `person_categories` absent, and the
form says "This bill has no store to name — set it from one of its
payments."

A category rule is step 8 and nothing about it changes here: it answers
every charge and split line stored in that category — the pool's
payments and any other, a charge another bill claimed included — unless
an earlier step answers first: a hand edit, an Amazon account, a card
user, a refund's purchase, or the store rule of the charge's merchant.
The form says so under the picker: "Every charge in Lessons follows — the
bill's payments and anything else in that category. A store with its own
rule keeps it."

The bill's edit form (web ✎ expander, phone bill screen) offers "not
set", each live person, an archived person the rules still name (as
themselves), Shared, "Split…", and "mixed — stores differ" (for a
category, "mixed — a category rule is paused or differs") only while the
bill reads mixed, never as a choice to save. It starts at what the bill
reads and follows a re-read until the person picks; nothing is sent until
the pick differs from it. Then the pick is counted — one call per store
(or category) whose rule does not already say it (`version` for an edit,
`new` for an add); for "not set" a delete of each rule, counted as a dry
run with `enabled: false` (a paused rule or one matching nothing counts
none) — with the rules door's dry run ("Saving this moves N past
charges.") and the form's one Save sends exactly those calls, versions
included, so a rule changed in between (another tab, a merge) is refused
409 rather than saved over; a new pick clears them. It says first what
that reaches: "Every charge at Phone Co follows — the bill's payments and
anything else bought there." The calls are separate saves: one refused
after others saved leaves those saved, and the refusal names them ("…
(already saved: Phone Co)").

**Split…** opens the rules' own split editor under the picker (one
component, used by a rule's form and here): a person and a percent per
row, starting from the split the bill reads, else from the first two
people with no percent typed. The client evens nothing out and sends the
parts as typed; until they add to exactly 100 (the rule form's own check
and words) nothing is counted and the Save waits, the bill's own changes
with it. Each store (or category) whose rule in force does not already
say exactly that split gets a set call with those shares, counted and
saved like any pick; the server's rule checks are the only ones that
decide. A bill that reads a split shows it as the picked choice in its
own words ("60 % Alex, 40 % Sam") with its rows open, never as "mixed";
left untouched it sends nothing.

The pick is held at the bill as read, with words, while an unsaved
change in the form moves what it would name — decided by one comparison
(`billPersonHeld`): what a pick names for the bill as saved against what
it would name with the form's fields (`billNames`: the merchants, and for
a bill whose pick names no store the category it counts as a pool — an
envelope cadence, counting its category, with a category). The bill's
own fields go first in the one Save, so without the hold a store-less
pool switched to a monthly bill in the same form would save a category
rule for a bill that no longer counts that category. Changed merchants
say "Save the merchant change first; then say whose this bill is."; any
other such change — the category, whether it is counted whole, the
cadence leaving or becoming an envelope — "Save this bill's changes
first; then say whose this bill is.". The demo refuses every people door, so there the picker is
not shown; a viewer is not offered the pick, and the door refuses them. A phone
or tab older than this reads a split as "mixed" and a category pool as a
bill with no store, and offers nothing it cannot save; a newer client on
an older server reads the same two ways.

**Cost** (on the invented ledger above, the 13-month window, warm 95th
percentile of 20 runs): Merchants by person 201 ms (limit 300); Bills by
person +10 ms over the plain list (limit 50). The split lines of a scope
are read by the scope itself, never by an array of every id in it.

A refund follows the same steps as any row, its own refund step included
(below, "Amazon accounts and refunds").

### What clients read

With by person shown, every ledger row carries `people`: the whole charge's `parts` (member id
or null, name, colour, pct), its `source`, and `words` the client prints
as they are — "Sam — account default", "60 % Alex, 40 % Sam — your split",
"Shared — no rule matched". A split charge whose lines differ says "Split
lines go to different people" and lists each line's own under `lines`. No
client computes a share or a total.

`GET /api/transactions?person=<id>|shared` lists the rows any of whose
lines are that person's (or Shared), over the month browse's one month,
decided by one `shares_for` call over that month. A search, a bucket's,
a spend view's or a counted category's rows given a person are refused 400
"Filter by person works on one month's list — clear the search to use
it.", never answered unfiltered. The old `owner` filter answers by
mapping its label to the person of that name, a label meaning everyone to
Shared; a label naming no one keeps the old reading.

The Spending and Budget pages, on the web and the phone, offer a person
picker (everyone, each person, Shared) only while `GET /api/people` says
`shown`; it picks between the server's cuts and computes none.

### Doors

| Door | Does |
|---|---|
| `POST /api/transactions/{id}/people` | `{people: [{member, pct}], line?}` or `{member, line?}`: a hand edit of the charge or one split line |
| `DELETE /api/transactions/{id}/people?line=` | clear it; the rules decide again |
| `GET /api/people/rules` | the rules, each with its words, whether it matches nothing, why the app turned it off, whether that reason was marked seen, and its `version` |
| `POST /api/people/rules` | `{kind, key, people, enabled?, dry_run?, version? \| new?}`: set one; answers `would_move` (and with `dry_run` saves nothing). `version` (an edit) is the listed rule's: a rule changed or deleted since is refused 409, never recreated; `new` (an add) is refused 409 where a rule already is |
| `POST /api/people/rules/{id}/enabled` | `{enabled, version?}`; a changed version is refused 409 |
| `POST /api/people/rules/{id}/seen` | the person has seen why a merge turned the rule off; the Doctor stops naming it |
| `PUT /api/transactions/{id}/split` with `dry_run` | saves nothing; `drops` names the lines whose people the re-split would lose |
| `DELETE /api/people/rules/{id}?version=` | remove it; a changed version is refused 409 |
| `GET /api/people/accounts` | every account that can have a person, with its state (below, "An account's person") |
| `POST /api/accounts/{id}/person` | `{member, dry_run?, count?}`: the account's person, for its whole linked group |
| `GET /api/people/amazon-accounts` | every Amazon account, named or not (below, "Amazon accounts and refunds") |
| `POST /api/people/amazon-accounts` | `{account, member, starts?, version?, dry_run?}`: whose an Amazon account is; answers `would_move` |

A household with fewer than two active people reads exactly as before:
every payload is unchanged, and no row gains `people`.

## Income by person

A deposit is a ledger row like a charge, so `shares_for` decides it by
the same steps — with one step of its own, 1a, for a paycheck.

### Whose pay a deposit is

The household already says, per paycheck series, whether it is a
person's job pay with Social Security withheld
(`paycheck_ss_withheld`; `specs/w2-wages.md`, "Before the W-2").
`paychecks.deposit_people(conn, years, today)` reads those answers per
deposit: `{deposit id: answer}` for the posted deposits a stored answer
covers, by the same series, lineage and covering rule the wage figure
counts by (`deposit_answers`). A deposit is answered by the reading of
the year of its own date, so a December deposit has one answer however
many years a page shows. A household with no stored answer reads nothing,
and only a request that holds a credit into a bank account reads at all
(a page of charges and card refunds never does).

Step 1a turns the answer into people:

| Answer | Whose the deposit is |
|---|---|
| `primary`, `spouse` | whoever held that role **on the deposit's date** (`people.period_on` over the dated role timelines): a move from a date leaves earlier pay with the earlier holder |
| … the role was never set, or the date is before its first dated period | Shared, source `pay_unset_primary` / `pay_unset_spouse` ("the spouse's pay — nobody is set as the spouse") |
| … the date is in a period someone set to **no one** | the step passes: the steps below decide it like any deposit, and the words add "the primary earner is no one on this date — follows the rules" |
| `joint` | Shared (`pay_joint`, "two people's pay"), above any rule |
| `no` | the payer's merchant rule, else Shared (`pay_no`) — never a category rule or the account's person: "not one person's job pay" must not become one person's by where it landed |

A hand edit (step 1) outranks the pay answer, and a hand edit that leaves
a share to the rules has that share decided from step 1a down. A deposit
with no pay answer — interest, a transfer from a friend, an unanswered
paycheck — takes the steps a charge takes.

**`joint`** is a fourth value of the pay answer: two people's pay in one
deposit. It counts for nobody's wage figure, like `no`
(`paychecks.received`). The question's words come in two tables:
`ANSWER_WORDS`, unchanged, for a household of one; and
`ANSWER_WORDS_PEOPLE` for a household read by person, where each
question lists `joint` last ("Yes — but it is two people's pay in one
deposit"; on the weekly question "No — it is two people's pay", whose
"No" then means only "not wages with Social Security withheld"). A stored
answer's own word is always listed, so a household that went back to one
person still sees what it answered. The estimate's arithmetic is the
same under either table.

### The Income page's by-person view

`GET /api/reports/cashflow/people?year=` (`reporting.cashflow_people`)
answers one year, `{shown: false}` below two people:

- `printed`: the household income Cash Flow prints for the year and for
  each of its months with income (`_income_year_month`, the same read,
  bounded to the year) — the page prints **these** above the parts, so
  the parts always add up to the figure beside them even if the ledger
  moved since the page's other requests.
- `by_person`: every active person and Shared, each with `total` (their
  part of the year's figure) and `months` (their part of each month's),
  cut by `by_person_cut` over the same scope with each deposit's counted
  income (`INCOME_NET`; a split deposit's lines by their share of it). The
  year's figure is cut on its own, so a person's year may differ by a
  cent from the sum of their months, exactly as the household's year may
  from the sum of its months.
- `pay_series`: the year's paycheck series as `paychecks.received` lists
  them, in the people words, each with `holders` — who holds each role
  over that series' own deposit dates, in the server's words ("Sam",
  "Alex until 06/30/2026, Sam from 07/01/2026", "no one from 08/01/2026 —
  follows the rules", "not set — Shared").
- `role_unset`: the roles a listed series is answered for that have no
  period at all. The page asks who, and posts the role door with
  `seen: "none"`, so a role set meanwhile is never overwritten.

Answers go through the existing `POST /api/business/paycheck-series`,
which takes an optional `year`: the year whose list showed the series
(a series that paid only in a past year is placed among that year's).
Answers stay keyed by stream, so one answer covers the stream in every
year it is read.

### Wages by person

`people.wages_by_person(conn, year, today)` cuts a tax year's household
wages — the figure Reported income prints (`REPORTED_WAGES_SQL`) — and
returns `{total, parts, text, note}`, the parts adding up to `total`:

- each role's W-2 wages (`primary_wages`, `spouse_wages`) go to whoever
  held the role;
- a year in which a role changed hands is split by the dollars of that
  role's answered pay dated either side of the change, or by days when
  the ledger holds none; the note says "split at the role move (07/01)";
- the stretch before a role was first set is Shared; a stretch set to no
  one goes to the people the steps gave that stretch's pay, Shared when
  it has none;
- what the two roles' wages leave of the printed figure is Shared; when
  they exceed it, the parts are scaled to it and the note says "W-2 wages
  differ from the return's".

A household with no active business reads it on the Income page:
`GET /api/reports/cashflow` carries `reported_wages_by_person`, `{year:
…}` for each Reported income year that has wages. One with a business
reads `wages_by_person` on its tax estimate, where the year in progress
(no W-2 wages yet) is cut from the pay each role has received so far
(`paychecks.received`). Below two people neither is sent.

### Older clients, stale tabs, restore

- An older client never asks for the by-person view. On its tax estimate
  it prints `joint` with the server's label and posts the value back as
  it is; an older Android build shows only the first three answers of a
  question, so it cannot give `joint` as a first answer.
- A phone newer than its server reads a 404 from the by-person view as
  "not there" and hides it; no `reported_wages_by_person` prints no line.
- A pay answer for a series that changed is refused "this list changed —
  reload it", as before; a role change carries the version it was made on.
- Nothing is stored per deposit. A restore lands the role timelines per
  role and the pay answers as before (`joint` included); an older server
  restoring a newer archive drops a `joint` answer, and the series is
  asked again.

## An account's person

Every account has one state, read from its pair (`default_member_id`,
`default_member_set_at`): **a person**, **Shared on purpose** (no person,
a stamp), or **never answered** (neither). Charges on a never-answered
account are Shared, as on a Shared one; only the never-answered ones are
asked about.

**One list.** `GET /api/people/accounts` answers `{shown, accounts}`:
every account that can have a person, never answered first, then by name,
each as `{id, name, mask, state, member}` (`member` only for a person, who
may be archived). An account can have a person when it is not a
business's, not hidden and not left out of the budget
(`people.account_eligible`, the one test the list, its count and the door
all read). Below two active people it is `{shown: false}` alone.

**A linked group is one account.** Accounts linked as one real account
have one person, decided by `people.group_person` from **every** member's
stored answer — never from which member ranks first, is hidden, or has
the live feed:

- no member answered → the group is never answered (one row, asked once);
- every answered member agrees (Shared on purpose is an answer) → that;
- answered members disagree → the answer of the member answered most
  recently, and the Doctor names the group until it is answered once.

Every reader goes through that one function: a charge's account step
(`attribution.shares_for`), the door's count, the list, its count, the
Doctor and the conversion of old per-charge labels. So linking,
unlinking, a reorder, a hide, an unhide, a failover and a restore change
no stored answer and need nothing copied: an answered statement file
linked with a never-answered feed of the same card keeps its person in
either order, and an unlinked member keeps its own stored answer (or, if
it had none, is never answered). A group can have a person while **any** member is
one the household counts (not a business's, not hidden, not left out of
the budget — judged per account). The list shows each such group once,
under its **face** (the first-ranked counted member, which only names the
row); the door accepts any member's id and writes the pair on **every**
member, counted or not, in id order — a member left with an older answer
would make the group disagree, or outrank this answer once counted again
— so answering the group makes its members agree. Links are made and
undone under the people lock, so the group the door reads is the group
it writes. The old owner
door writes, and its clear empties, the whole group the same way.

**One door.** `POST /api/accounts/{id}/person` takes any state to a person
or Shared, as often as wanted, and stamps `default_member_set_at` on every
save. It counts how many charges move (`would_move`) before it takes the
people lock; `count: false` saves at once and answers `would_move: null`;
`dry_run` is a count, so `dry_run` with `count: false` is refused 400. It
refuses 409 with words for a business's account, a hidden one and one left
out of the budget, and answers 404 "this account was relinked or removed —
reload" when the account is gone by the time the lock is taken. No client
path returns an account to never answered.

**The setup.** `GET /api/people` carries `open: {accounts}`, the count of
never-answered accounts, while by person is shown; `POST /api/people`
and the unarchive door answer `setup: true` when they made the second
active person. The
Household card then shows a short, skippable setup in place: its first
step, "Whose is each account?", is the list's never-answered rows as they
were when it opened — a row answered there stays on screen with its new
state, so a wrong pick is picked again at once — and saves with
`count: false`. The setup stores nothing of its own; while `open` is above
zero the card offers it again ("3 accounts have no person yet — answer
them").

**Restore.** A restored account that lands new carries its pair; one the
household already holds keeps its row, and takes the archive's pair whole
only when its linked group holds no answer here on any member (the
`account_answers` step, after the links land). Only that account is
written — the group then reads its person from its members — noted as
"N accounts took their person from the backup". An archive written
before the household had people brings owner labels instead; after the
links and the archive's answers have landed, they fill the same way, read
only from the accounts and charges this restore landed (a label left on a
row the household already held is never read again, and a label naming an
archived person adds no one) —
only a group with no answer here on any member, only when its labels
agree (labels naming different people leave it to be asked), and stamped
older than any answer a person gives, so a label never outranks one.

## Card users

A bank can name the cardholder who made each charge on a shared card
(Plaid's `account_owner`). The name is never stored, logged or sent: the
Plaid sync reads the household's secret (`txn_id_keys`, the key keyed
file rows use, which never travels) once per run, and keeps on each
charge only a token, `u:<key mark>:<HMAC-SHA256 of the folded name>`
(`sync/plaid.card_user_token`; the folded name is a local value).
`transactions.card_user` holds it; a re-sent row that names no one keeps
the token it had, a posted copy takes its hold's, and a twin's survivor
takes the loser's when it has none. Other feeds send no cardholder.

**One row per card and token.** The sync inserts `card_users (account_id,
token)` the first time a card shows a token (`first_seen` now, nothing
named); two syncs seeing one token at once meet on the key and neither
needs anything else. `member_id` and `named_at` are one answer, as an
account's person is: a person, Shared on purpose (`named_at` alone), or
not named yet. A card user's letter (A, B, …) is never stored: every
reader letters a card's users in the order first seen, the token breaking
a tie. A cardholder is named once per card (a second card, not linked,
asks again).

**A linked card is one card.** The token carries no account, so two copies
of one card give a cardholder the same token. Every reader decides a
token's person from every member's stored answer for it, the rule an
account's person follows (`people.card_user_people`): none named → not
named; all agree → that; they disagree → the most recently named. The list
shows each token once, under the group's face; the door accepts any
member's id and writes every row of that token in the group.

**Rank.** Named, a card user decides the charge above store, category and
account rules, below a hand edit. Not named yet, the lower steps decide,
and the charge's words end "card user not named yet" — only where the card
user would have decided (not under a hand edit) and only for a token the
list shows. A charge on a copy of a linked card whose feed names no
cardholder (a file, another aggregator) while another copy's does ends
"card user not known on this copy". The open count reads `card_users`
and the links only, never the ledger.

**The list and the door.** `GET /api/people/card-users` answers `{shown,
card_users, known_from}`: every card user of every card the household
counts (`account_eligible`), by card then letter, each as `{account_id,
token, letter, card, mask, label, charges, latest, state, member}` —
`label` is "Card user A on Blue card", `state` person | shared | unnamed.
`known_from` is the first charge that carries a card user (charges stored
before carry none). `POST /api/people/card-users` `{account_id, token,
member}` (a person's id, or null / "shared") names the card user under the
people lock, bounded; it refuses 409 below two people, for an archived
person and for a card that cannot have a person, and 404 "…reload" for a
token no longer on the card. Both are declared before the
`/people/{person_id}` doors. `GET /api/people`'s `open` carries
`card_users`, the count not named yet; the setup's second step, "Who uses
each card?", is the list's unnamed rows as they were when it opened, and
the card's line reads "3 accounts and 1 card user have no person yet".

**History read again.** A charge stored before the sync kept the card
user has none, and the stored row cannot say who made it, so the bank is
asked again (`sync/card_user_history.run`, the one function). For every
credit card on a live Plaid connection that still holds a charge with no
card user and no hand edit, it reads the feed's history by date range,
from ten days before the earliest such charge to today (`/transactions/get`,
500 rows a read: a read out of the aggregator's copy that moves no sync
cursor and forces no pull from the bank), and writes ONE column,
`transactions.card_user`, where the feed names a cardholder on a row the
household holds under the feed's own transaction id on that card. It adds
no row, removes none and changes no other column; a row that has a card
user keeps it; a row a person gave people to by hand (`people_override`,
or `people` on any line of its split) is left without one; a feed row the
household does not hold under that id (a file's row, a row kept under a
restore's id) is counted and nothing else. Each token it writes gets its
`card_users` row as the sync's would. Running it again tags nothing more.
Nothing is recomputed: `shares_for` reads the row's `card_user` on every
request and the update marks the ledger written, so a row tagged here
reads as one the sync tagged — "card user not named yet" until its token
is named, then that person. A row that is removed is not tagged, so no
token asks to be named with no charge to show. The read ends on a short
page or when the offset reaches the feed's latest total, and a total that
moved during the read is answered with one more whole read. It answers
`{accounts, accounts_skipped, rows_read, rows_tagged, rows_unmatched,
rows_already, rows_edited, rows_removed, errors, dry_run}`; a card whose
feed names no one, or with nothing left to tag, is skipped, and one
card's failed read fails no other.

Two doors. `oikonome card-user-history --tenant <id> [--dry-run]` reads
every card whatever its marker says; the dry run reads and counts and
writes nothing, and a run that writes takes the household's sync lock
(exit 2, nothing done, while a sync holds it). The sync itself, once per
card: after a pass, for connections that synced cleanly, at most two
cards not yet finished, never tried first, then least recently tried —
unless `OIKONOME_CARD_USER_HISTORY` is `off` (unset or empty is on), and
never for the demo household. Every try is written on the card's marker,
`job_runs` key `card-user-history:<account id>`, its note `{state, …}`:
`done` with what was read and tagged; `retry` with `tries` and the error
code when the read failed for a reason that passes
(`plaid.TRANSIENT_CODES`), tried again on a later pass and given up on
at the third; `failed` with the code at once for any other reason (a
card the bank no longer shares, a read that never ends), so a card that
cannot be read never holds the others up. The markers are not worker
liveness (the Doctor leaves them out, as it does the export's). No
client shows a door for it.

**Moves and restore.** `card_users.account_id` moves with its account
(`adopt.ACCOUNT_REFS`); a token both accounts hold is folded onto the
staying row first — its answer unless never given, then the moving row's,
and the earlier `first_seen`. A restore lands `card_users` after the
accounts: one whose card did not land is left out and counted; one naming
a person who did not land lands not named, noted "N card users to name
again"; one the household already holds keeps its answer unless never
named, then takes the archive's. A token keyed under another copy's
secret (a restore from another instance) stays listed, its label saying
"(from another copy — name them again when they reappear)", and the notes
count "N card users came from another copy". A restore or a merge whose
earlier `first_seen` moves a card's letters notes "card user letters on
<card> were renumbered". A person a card user names is archived, never
deleted.

## Amazon accounts and refunds

**An Amazon account is named once.** The order import keeps each order's
Amazon account (`amazon_orders.account`, a label such as `amz-one`) and the
matcher pairs an order with the charge that paid it (`amazon_matches`,
one order per charge). A person names each account once — a person, or
Shared on purpose — and every charge matched to one of its orders is
theirs: the whole charge, every line of a store receipt's split included
(a line's own category rule never runs under it). It ranks above the card
user and every store, category and account rule, below a hand edit, so two
people's accounts paid with one card split the card's charges between
them. An account nobody has named leaves its charges to the lower steps.
The answer is kept as a rule of kind `amazon_account` keyed by the label
(`person_rules`), so it travels in the export and a restore keeps the
answer the household already gave; the rules list and its doors keep to
stores and categories and never show or write it.

**An Amazon account's answer can start on a day** (`person_rules.starts_on`,
only for kind `amazon_account`, a CHECK says so). An account can be
named to a person from a start day. The Amazon step then answers only for a charge whose matched
order is dated on or after that day (`amazon_orders.date`); an earlier
order, or a match with no order date, is decided as if the account were
not named — the card user, the refund step, the store and category rules,
the account's person, else Shared. A saved answer is replaced whole:
saving without a day clears one. A dry run counts with the day. The step
reads the matched order's own date, so a refund order dated on or after
the day goes to the person even when the purchase it gives back was
placed before it.

`GET /api/people/amazon-accounts` answers `{shown, amazon_accounts}`:
each account the orders name, and each one named, once, as `{account,
orders, charges, latest, state, member, starts, version}` — `state` person |
shared | unnamed, the unnamed first; `starts` the day the answer starts
(Y-M-D) or null. The Household card lists them under "Amazon
accounts (N)" and, while any account with orders is not named yet, says
"N Amazon accounts have no person yet — answer them". It is not a step of
the short setup. `POST /api/people/amazon-accounts` `{account, member,
starts?, version?, dry_run?}` (a malformed `starts` is refused 400 "the start day
must be a date (YYYY-MM-DD)") counts the charges it moves before the people lock (the matched
charges and the credits that may give one back), then takes the people
lock, bounded, and the rule's row; it refuses 409 below two people and
for an archived person, and 404 "…reload" for an account no order or rule
names. A `version` other than the account's rule row now is refused 409
"changed in another tab — reload" (checked before the count and again under
the lock); the save answers the new `version`. Both are declared before the
`/people/{person_id}` doors.

**A refund follows what it gives back.** A credit (`amount < 0`) still
undecided at the refund step takes, in order:

1. the charges it is linked to as a reimbursement (`reimbursements`,
   `reimburse_id` = the credit), their answers combined by link amount —
   only when none of its links is partial. A partly linked credit counts
   as income only for what its links leave, which is by definition not the
   refund, so it skips its links, and its words end "partly linked — the
   rest follows the rules";
2. else exactly ONE purchase on the same account, at the same merchant
   (a known merchant id), for the same amount, dated 0–90 days before it:
   that purchase's answer ("Sam — follows its purchase"). A purchase split
   into lines gives the amount-weighted combination of its lines' answers,
   adding to exactly one;
3. else nothing, and the store and category rules decide, then the
   account's person, then Shared. Two purchases of the amount are not one.

The purchase's (or the linked charge's) answer is decided with no refund
step of its own (depth one). The lookup runs only for the credits a step
above it left undecided, in two statements per call — the links, then the
purchases through index `(tenant, merchant, account, amount, date)` —
and a request's context remembers each credit's answer, so a page asking
twice reads once. A credit counts in no Spending or Budget figure, so a
refund moves no by-person spending; it only says whose it is, on the
Transactions row and wherever a credit is shown by person. A credit into a
bank account is decided the same way.

**Cost** on the invented 50,000-row ledger: 100 credits at the busiest
merchant through the refund step, warm 95th percentile of 20 runs, are
held to a limit of 100 ms.

