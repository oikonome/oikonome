# A person's W-2 wages (spec)

A W-2 does not print which member of the household it belongs to. The
person says whose each W-2 is, and a person's wages for a year are the sum
of their W-2s **whenever W-2s are what set that figure**. This note is the
contract; `engine/taxdocs.py` is the one place that decides it.

## The figure

`income_annual.primary_wages` and `income_annual.spouse_wages` are the two
per-person wage figures. Each has a companion that records the value the
W-2s last wrote into it: `primary_wages_w2` and `spouse_wages_w2`
(migration 226).

**A figure belongs to the W-2s when it is empty, or when it still equals
the value the W-2s last wrote** (`figure IS NULL OR figure IS NOT DISTINCT
FROM figure_w2`). Only then may a W-2 change it. Anything else wrote it
— a return, a transcript, an earnings record, an older build — and it is
left alone.

The ONE function that sets it is `taxdocs._resum(conn, year)`, a single
statement per person:

```
figure    := sum of box 1 over that person's W-2s of the year whose box 1 was read
figure_w2 := the same sum
   WHERE the figure belongs to the W-2s
```

A sum over no W-2 is NULL: removing a person's last W-2 empties a figure
the W-2s set, and never touches one they did not.

Why a stored value and not a flag (migration 221's `*_from_w2` booleans,
now unread): a flag survives a writer that does not know it. An older build
after a rollback writes `primary_wages` from a return and leaves the flag
set, and the next W-2 would overwrite the return. A stored value cannot be
fooled that way — any other writer moves the figure away from it. Every
writer in this build that sets a wage figure also clears its companion, so
that holds even when the other writer happens to write the same number.

Readers: `primary_wages` is read where it always was (lifetime income
coverage, `COALESCE(medicare, ss, primary_wages, wages)`). `spouse_wages`
has no reader yet; it is kept correct for when one exists. No client
computes either figure.

## Whose a W-2 is

`income_documents.owner` is `primary`, `spouse` or `unassigned`. An
`unassigned` W-2 is listed and counted for nobody.

- The W-2 preview asks whose it is (web + mobile). A commit row from this
  build carries `owner` = `primary` | `spouse`.
- **An older app sends no `owner`.** Its W-2 is the primary earner's when
  the year holds no primary W-2 yet (what every W-2 was before the
  question existed), and `unassigned` otherwise — the second W-2 of a year
  is exactly the case where it may be the spouse's. Nothing is inferred
  beyond that; the stored list names it.
- An archive written before migration 221 (no `owner` column) lands by the
  same rule, per year, in archive order.

## Confirmed whose: `income_documents.owner_chosen`

A W-2 under a person may be a person's answer or an older app's default
(above), and the two read the same. `owner_chosen` (migration 240,
default false) records which: true only where a person said whose the
W-2 is. Its one reader is `selfemploy.owner_w2_wages`, which nets a
person's W-2 Social Security wages into a self-employment estimate only
from marked W-2s (`specs/business-books.md`, "Which wages"); the wage sum
above reads every W-2 as it always has.

- **Marked by**: an upload row that names `owner` (new or replacing);
  the owner door, `POST /api/import/taxdoc/w2s/{id}/owner` — which is
  also **Confirm whose**: the stored list (web and phone) shows a
  "Confirm whose" control beside the whose-picker of each W-2 under a
  person with `owner_chosen` false, and it sends the owner the W-2
  already has. Never true for an `unassigned` W-2 (`taxdocs._chosen`).
- **Said beside the picker** (`taxdocs.owner_note`): an unmarked W-2
  under a person reads "a guess — not counted in the business tax
  estimate until confirmed" only when a confirmed W-2 of that person
  would be netted in some business's estimate
  (`selfemploy.owner_wages_netted`: an active business set as theirs
  whose estimate nets its owner's wages — sole owner, or the member
  marked as the household with every share given; the same predicate
  `estimated_tax` applies), and "a guess until confirmed" otherwise.
- **Kept by** a replace whose row names nobody (the old row's owner and
  mark both stay), a removal's hold and its put-back (a put-back that
  lands the W-2 as nobody's drops it).
- **Cleared by** anything that moves the W-2 to nobody
  (`reconcile_unmarked`).
- **Migration 240** marks every W-2 already under the spouse: that word
  was only ever a person's answer. W-2s under the primary earner start
  unmarked.
- Sent as `owner_chosen` on each W-2 of `GET /api/import/taxdoc/stored`
  (the older `GET /api/import/taxdoc/w2s` list is unchanged). **Older client**: ignores it; its
  owner changes still mark. **Older server**: sends none, and neither
  client draws the control. **Stale tab**: the confirm carries `seen`
  like any owner change (409 when the W-2 changed, 404 when it is gone).
- **Restore** lands the archived mark only when the W-2 lands under the
  person the archive named (a lookalike landed as nobody's, or an owner
  decided by the unsaid-owner rule, is unmarked). An archive older than
  240 carries none: a W-2 landing under the spouse is marked, as the
  migration marks it, and every other lands unmarked — its estimate may
  read high until confirmed, never low.
- **Rollback** to a build before 240: it never writes the column, so a
  W-2 it stores is unmarked (the safe side); its owner changes leave a
  mark as it was.

## Who a W-2 can belong to

- **The one function**: `taxdocs.w2_people(conn)` names the people a W-2
  can be filed under. It offers **both, always** — the primary earner and
  the spouse — whatever the household holds.
- Nothing stored is evidence of who is in the household: logins are not
  (a couple may share one), and no import writes a return's filing status
  or joint mark, so a rule on them would fire only on old or restored rows
  and could not be undone from the page. A narrower list would need real
  evidence of who is in the household.
- Sent as `w2_people: [{owner, label}]` on `GET /api/import/taxdoc/stored`
  (the stored W-2s' picker) and on `POST /api/import/taxdoc/analyze` (the
  preview's). Both clients' pickers print exactly that list, in order.
- **Older server** (the phone only): no `w2_people`, and both people are
  offered (one marked stand-in) — the same list.

## Is it the same form? — asked, never inferred

Two spouses with the same employer and the same box 1 hold two W-2s, so
year + employer + box 1 is not an identity. Nothing is ever merged on it.

- The preview lists, per row, the stored W-2s of the same year that look
  like it: the same read box 1, and no EIN saying it is another employer
  (the last fours agree, or either side's EIN was not read — a re-read
  that missed the EIN is still the form; asking about a stranger costs one
  question) (`matches: [{id, owner, employer, box1}]`). An unread box 1 is
  never comparable: it matches nothing and nothing matches it.
- When there are matches the client asks: **"The same form again —
  replace it"** or **"A second W-2 — keep both"**, and sends `replaces:
  <id>` or `replaces: null`.
- A row from this build (it carries `owner`) whose W-2 has matches at
  commit time and carries no `replaces` key is refused (409, "say whether
  this is the W-2 already stored", with `matches` per committed row);
  nothing is written, the preview token survives, and the client asks
  about those matches in place. That covers a lookalike the person's own
  edit of the preview created, which analyzing again would never show.
- `replaces: <id>` updates that stored W-2 in place (employer, EIN, boxes,
  owner). It must still be one of the row's matches at commit time: an id
  comes back after a removal, so a stale answer may name another form —
  asked again (409 with the current matches), or refused (400) when
  nothing looks like the row any more. Two rows of one commit never
  replace the same W-2. Re-uploading under the other person and answering
  "the same form" is a move.
- An older app is never asked: its W-2 is always stored as a new row, as
  it always was (and lands per the owner rule above).

## Writes

Every write that changes a year's W-2s — store, replace, remove, owner
change — runs in one transaction under a per-(household, year) advisory
lock, then calls `_resum` once for that year. Years are locked in sorted
order. A person's request waits a bounded few seconds behind a restore
(`bounded_lock_wait`) and answers busy rather than holding a pooled
connection.

Doors: `POST /api/import/taxdoc/commit` (rows may carry `owner`,
`replaces`); `GET /api/import/taxdoc/w2s` (the stored list, EIN masked to
the last four); `DELETE /api/import/taxdoc/w2s/{id}` `{seen}`; `POST
/api/import/taxdoc/w2s/{id}/owner` `{owner, seen}`. `seen` is what the
list showed — year, box 1, employer, EIN, whose — in the body, never the
URL (wages do not belong in an access log). When the id now holds another
form (a removal elsewhere freed it; two spouses' twins share year and box
1, so the rest is compared too) the answer is 409 "this W-2 changed —
reload". The owner door never refuses an identical
twin under the other person — that is two spouses' W-2s.

An annual commit (SSA, transcript, 1040) that writes a wage figure clears
that figure's companion in the same statement — it now goes through
`taxdocs.resolve_year`, which also hands a wage figure back to the W-2s
when the document that wrote it is removed (`specs/tax-documents.md`,
"Stored documents and what each one wrote"). A W-2 commit is an upload
too, and removing it from the stored list holds its forms for 30 days.

## Old clients, stale tabs, rollback, restore

- **Older client**: no `owner`, no `replaces` → stored as a new row under
  the owner rule; the sum runs as for any write. Its response gains
  nothing it must read. It has no stored list either: a second W-2 of a
  year it uploads lands `unassigned` and counts for nobody until the
  person names it in a current app or on the web.
- **Stale tab**: a preview committed after another device stored a
  matching W-2 is refused by the commit-time check and the person
  re-answers; an owner change or removal of a W-2 already gone is a 404.
- **Rollback** to a build before this one: it ignores the companions;
  any wage figure it writes moves away from its companion and stops
  belonging to the W-2s. A W-2 it stores into an empty figure fills it
  without a companion — that figure then belongs to nobody's sum, the
  safe direction.
- **Document ids** are MAX+1 across the household, allocated under one
  household lock (after the year locks) that the live store and the
  restore share, so a store of another year never takes the id a restore
  is landing. A person's store waits a bounded time behind a restore.
- **Restore** reads the archive's income years ahead (parsed as the rows
  are, so "2021.0" is 2021) and takes those year locks (a W-2 year is 1900–2100; a W-2 outside it is refused) before its
  first income write, so it cannot deadlock with a live store and holds a
  handful of locks, not two hundred. It lands each figure and its
  companion as archived. Presence is COUNTED per identity (year, form,
  employer, EIN last four, box 1, boxes, notes — not the owner): each copy
  the household held before the restore accounts for one archive copy,
  the same person's first, then any — so identical twins round-trip, two
  spouses' twins never both land under one of them, and a copy named
  since is not landed again. An archived W-2 the household does not hold
  but that LOOKS like more stored W-2s than its own exact copies (the same
  form replaced or re-read since the export, even beside its twin) lands
  `unassigned`: the restore cannot ask, and
  summing it would double the wages. Each year that received a W-2 is
  summed once at the end.
- **Archives older than 226** (`archive_upgrades.archive_schema`): the
  restore seeds a figure on a row whose source is exactly `w2` as the
  migration does. In a year whose row the restore landed, the W-2s land
  as archived and the year is reconciled (below); in a year the household
  already had, they land by the unsaid-owner rule.

## Before the W-2: an answer covers the deposits it was given for

During the year no W-2 exists, and the pay received so far from paycheck
series the household said are a person's job pay with Social Security
withheld stands in (`specs/business-books.md`, "This year's pay with
Social Security withheld"). The answers are stored per key
(`paycheck_ss_withheld`). A series key is a payer, an account and a
normalised bank description — the deposit's **own key**. A payer and
account with more than three one-off descriptions are ONE series under a
key of their own (the fold, `paychecks.received`), and the fold joins
EVERY description of that payer and account: the steady pay that was
answered, its one-off variants, and also another person's pay through
the same processor into the same account — a second employer's steady
checks, or one-off checks on the free slots of the first stream (a
leave, before its first check, after its last), which the cadence rules
keep as regular. Any rule that lends an answer to pay nobody answered
can count the other person's pay and read the estimate LOW. So:

**An answer covers deposits, by their own key. A deposit counts only
when its own key is covered by an answer for that person; a fold never
lends an answer to a deposit.**

- **A key answered directly** (`{key: answer}`, what every row of a
  series that did not fold stores) covers the deposits whose own key it
  is, inside a fold or not. When a new description variant folds the
  pay, the earlier answer is not dropped: the old checks keep counting,
  and only the new variant's check waits to be confirmed.
- **A fold answered on its row** was stored by earlier builds with every
  member key it had when answered: `{fold key: {"answer": primary |
  spouse | no, "covers": [member keys]}}` (at most 100; an answer
  written with `"steady"` by the build before that reads as covering
  exactly those keys). It covers those keys only, and over a member's
  own direct answer. Current builds store every answer with the facts
  it was given for instead ("Before the W-2: an answer records what it
  was given for", below). A member that
  joins later is not covered. A plain answer on a fold key covers no
  deposit (no deposit's own key is a fold key).
- **The one function**: `paychecks.deposit_answers(answers, covers, key,
  members)` — each member key with the answer that covers it.
  `series_answer` is the row's answer: the one answer every covered
  member carries; members that carry different answers make the row
  unanswered and nothing in it counts.
- **What counts** of a row answered as a person's: the checks
  `_one_series` keeps as regular on the FOLDED deposits — every shape
  check (two people, no cadence, alternating sizes, the weekly
  question) runs on the whole fold, and if one trips nothing counts —
  AND whose own key is covered. The rest is never counted.
- **Said beside the figure**: deposits of the year in a row answered as
  the owner's that no answer covers join the existing sentence: "N
  paychecks this year have not been said to be job pay with Social
  Security withheld, so they are not counted and the estimate may be
  high. Answer beside this estimate." The row sends `uncovered` (that
  count) with the server's words for it: `uncovered_note` ("2 more
  checks under this pay are not counted yet") and `uncovered_action`
  ("Count them too"), both null when nothing waits or the row is not
  answered. Both clients show the picker with the answer the covered
  checks carry — they still count — and the note with one button. The
  checks that wait are, by construction, under lines the view did not
  list (past the first 12) or one-offs that joined since, so the row
  also sends `uncovered_descriptions` (each waiting line, up to the
  100 "show all" lists, with how many of the year's checks wait under
  it) and `uncovered_members` (their member keys). The button first
  lists those lines under the note, and pressed again posts the same
  answer for the members the row shows plus `uncovered_members`: the
  person covers only what they were shown. A line past the 100 can
  never be listed, so its checks stay waiting. **Older server**: no
  `uncovered_note`, and the clients show the picker as not answered
  while `uncovered` is above 0, so choosing the answer again posts it.
- **A grouped row shows everything it holds.** A fold's row sends
  `descriptions`: one line per member key — every distinct description
  the normalising tells apart; a member's own deposits differ at most in
  digits, months and short words such as a trace number — in the
  printed form most of its deposits carry (a card number cut to its last
  four, the first 80 characters) with how many deposits it holds, the
  largest first, at most 12; `descriptions_more` says how many further
  descriptions and deposits there are ("and 3 more descriptions, 4
  checks") when the list was cut, and `descriptions_rest` holds them (up
  to 100 descriptions in all; `descriptions_hidden` counts any past
  that). Both clients print the list under the payer in place of the
  single `description`, with a "show all" that lists the rest, so a
  person answering "all of it is mine" sees each check they are
  answering for. **An answer covers only the checks whose descriptions
  were listed on screen**: `members` holds the member keys of the first
  12 lines, `members_all` those of every line listed once all are shown
  (sorted, at most 100 each);
  a client posts the list of the view it shows, for the picker and for
  "Count them too" alike, and the checks under descriptions it did not
  list stay uncovered until they are shown and answered. A row that did
  not fold sends none of these (empty lists).
- **The door**, `POST /api/business/paycheck-series {key, answer,
  members?}`, places `key` against this year's series
  (`paychecks.series_members`) and writes one series per post:
  - a current series' key is written there — a fold's as its answer on
    each member key the tab showed (`members`, the row's list as
    loaded) that is still a member now: a member that joined after the
    tab loaded is not covered by that tab's answer and waits, as any
    uncovered member does. **The same answer posted again adds**: the
    members already answered keep their answer, so a shorter view — a
    reload back to the first 12 lines — never takes back checks the
    household confirmed. A different answer replaces: the members that
    carried the row's previous answer and that this view did not show
    are forgotten. A post whose `members` holds no current
    member is refused, 409 "this pay changed since the list was shown
    — reload it". **An older client** sends no `members`: the fold's
    answer covers every member it has now, as before this field. On a
    key that is not a fold's, `members` is ignored;
  - a key that is the **sole steady member** (two or more deposits in
    the window) of a current fold — a tab opened before the one-offs
    folded it — is written on that key itself, which covers exactly the
    pay the tab showed; the reply's `key` names the fold and its
    `answer` is the fold row's;
  - a key that is any other member of a current fold is refused, 409
    "this pay now arrives with other pay as one series — reload and
    answer it there"; both clients then reload the list;
  - a key in no current series is refused, 409 "this list changed —
    reload it": an answer is stored with the facts of the deposits the
    row showed, and a row that is gone has none; a forget of such a key
    changes nothing and answers 200;
  - `"none"` forgets the posted key; on a fold's row it forgets the
    fold's answer and its members' own answers (what the row shows).
- **Older client**: posts the key it was shown, placed as above.
  **Older server** (rollback): its reader keeps only plain values, so a
  fold answer reads as unanswered and is dropped on its next write; the
  members' own answers read as before — the estimate reads high, never
  low.
- **Restore and mirrors** carry the setting as the household's settings
  are carried; `restore._paycheck_ss_answers` keeps valid keys answered
  primary, spouse or no, in any of the shapes above (a list of valid
  keys) and the current one below, at most `SERIES_ANSWERS_MAX` of
  them. Which deposit has which own key is read from the ledger the
  instance holds when the estimate is read.

## Before the W-2: an answer records what it was given for

The first keying (keys starting `s`, `paychecks.series_key`) hashed the
**display** payer, the account id and the description's words, so every
reconnect, restore or merchant rename orphaned the household's answer and
the question came back. A key built from inputs that move less is not the
answer either: an institution and last four, or a display name, are not
UNIQUE over time — the account they named is removed and another one
with the same last four is left; the stream an outlet name was given for
stops and someone else's pay under the same feed name is all that is
left. A key alone cannot say "the same pay". So an answer records the
facts it was given for, and covers a deposit only when the tree's own
records prove the deposit is of that stream.

**The stored shape** (`paycheck_ss_withheld`, keys starting `t`):
`{key: [{"answer": primary | spouse | no, "acct": <account id>, "who":
<payer>}, …]}`.

- **The key** (`paychecks.deposit_key`) is the aggregator's own merchant
  name for the deposit (`merchant_name`, or `merchant_name_set_aside`
  once the resolver set it aside), folded like `payer_key`, and the
  description's words (`series_words`, read with word lists frozen inside
  `paychecks.py`; a change to them is a new keying with a new prefix,
  never an edit — `tests/test_a_paycheck_key_keeps_its_own_words.py`
  pins each released one). It holds no account and no display name: it
  only finds the answers that might apply.
- **`acct`** is the account id the shown deposits were in.
- **`who`** is the payer the shown deposits came from: `f:` and the
  feed's own identity (the identified outlet, else the aggregator's
  merchant name) when the feed names one, `d:`
  and the display payer when it names none (a hand-made or file
  account's bank line).
- A row's own key and its members' keys are handles for one stream at
  one moment (key, account and payer together); the door turns a posted
  handle back into the facts of the deposits it holds now.

**A deposit is covered by an answer stored under its key only when both
hold** (`paychecks.resolve_ss`):

1. **Account lineage**: its account is `acct`, or the household's record
   of account moves (`account_adoptions`, which adoption onto a new link,
   a restore merging onto the live account and a manual re-key all
   write) leads from `acct` to it, one move after another. A moved id
   recorded with several different targets (a forked lineage, a cut
   lineage key naming two cards) is not followed. Sharing an institution
   and last four is no evidence and is never read.
2. **Payer lineage**: its payer is `who`, or — for a `d:` payer — the
   household's merchant rename journal (`merchant_renames`, written by a
   rename and by a re-clean's split) moved that deposit's own bank line
   from the answered name to its name now, through renames of which none
   sent the answered name to two different names. A feed payer (`f:`) is
   not touched by renames at all, and is proven only by itself: a row
   whose feed name the resolver set aside shows as its bank line (`d:`),
   and nothing stored says that row was on screen when the feed-named
   answer was given — later deposits may arrive already set aside,
   judged another payer's.

Anything not proven is uncovered: it waits, and the row says so as it
does for any uncovered check. Answers under one key with different facts
are different streams and coexist; a deposit two of them cover with
different answers is uncovered.

**What survives and what is asked again**:

- survives: the household renaming the payer and the automatic merchant
  clean-up renaming it (feed-named pay); a household rename, and a re-clean's journalled
  move of the bank line to one name (pay whose feed names no merchant; a
  journal row with no earlier name means the line showed as itself); a reconnect adopting the
  account, a restore merging onto the live account, a restore filing
  rows under an account the household already moved, a manual re-key.
- asked again: the resolver setting the feed's name aside (the rows
  wait until answered as they now show); the automatic merchant
  clean-up renaming pay whose feed names no merchant (no journal row); a re-clean splitting one name into
  several; an outlet the resolver identifies
  later, or a feed re-sync that rewrites the merchant name or the words;
  a restore whose account id is changed only by the comma-free rename;
  an account that is removed and replaced by another without a recorded
  move; a restore onto another instance (account ids differ per instance).
- known limit: an answer follows a recorded account move wherever it
  leads. If an adoption or a restore merge ever welded two different
  real accounts into one, the answer would follow onto the other
  account's pay too; that needs a wrong merge upstream, which the
  merge's own mask-and-type uniqueness checks exist to prevent.

**First-keying answers** are read at read time only: each deposit's
first-keying key is computed from today's inputs, the old answer is
spread by the old rule (a fold's answer only inside that fold, over its
members' own), and a stream with no current answer takes it only when
every one of its in-window deposits had that same old answer. A write
never stores a carried answer for another row; a forget on a row also
drops the first-keying entries its deposits answered to, so the old
answer does not come back under it.

**The door** writes only what the post showed: each posted member (or
the row itself) gets `{answer, acct, who}` from the deposits it holds
now, replacing the answers that covered those deposits. The same answer
again adds; a different answer on a grouped row also forgets the members
that carried the row's previous answer and that this view did not show.
A forget removes the answers covering the row's deposits. An answer is
never dropped to make room: a key already holding
`paychecks.ANSWERS_PER_KEY` (20) answers for other streams refuses a new
one, 409 "too many answers are kept for this pay — forget one first",
and nothing changes — dropping an old "no" could leave a "primary" that
then covers the deposit alone. The bound,
`SERIES_ANSWERS_MAX` (2000), counts stored answers; only a post that
would add answers past it is refused. Keys and members are checked for
shape (`s` or `t` and forty hex digits; anything else is 400).

**Stale tabs, older servers, restore**:

- a tab loaded before this build posts first-keying keys or members, or
  a handle whose stream has since changed: 409 "this list changed —
  reload it", nothing stored changes, and both clients reload the list
  on any refusal;
- an older client posts back the `key` and `members` it was served and
  is not otherwise affected;
- rollback: an older server does not read the list shape, so these
  answers read as unanswered there (the estimate reads high, never low);
- restore keeps both shapes and at most `SERIES_ANSWERS_MAX` answers:
  current-shape answers first, then first-keying ones, each in the
  archive's order (the archive carries no dates and the cleaner has no
  ledger to rank them by); the rest are dropped and asked again. An
  archive key holding more than `ANSWERS_PER_KEY` answers lands its
  first ones only when all of its answers agree; when they differ, none
  of them lands.

## A W-2 stored before it named whose it is (migration 227)

A W-2 stored before a W-2 named whose it is carries the column default
`primary`, whoever's form it was. Where a W-2-owned primary figure disagrees with
what its primary W-2s add up to, only the W-2 the figure stands for (box 1
= the figure; failing that the first stored) stays primary and the rest
become `unassigned`; a figure that still disagrees stops belonging to the
W-2s. A consistent year is untouched and no figure moves.
`taxdocs.reconcile_unmarked` is the same rule for one year (restore).
