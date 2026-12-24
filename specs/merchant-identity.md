# The identity key, and when a bank line outranks a name (spec)

Implemented by `server/oikonome/engine/merchant_identity.py`; the key
itself is spelled once, in `server/oikonome/engine/merchant_sql.py`.

## The invariant: identity key → merchant is a function

Every transaction is filed under a merchant ROW, and every transaction has
an **identity key** — the string the whole system reasons about it by:

    COALESCE(merchant_outlet, merchant_name, name)

The outlet first (a chain's fuel arm is a merchant of its own), then the
aggregator's merchant name, then the bank's own descriptor.

Four separate mechanisms assume that one key maps to exactly one merchant:

* `merchant_canonical` is an alias table keyed by it, and a rename writes
  an alias for every key a merchant displays under;
* `reconcile_raws` moves rows **by key** after a rename, merge or undo;
* the split repair reasons about the keys under a descriptor;
* a whole-ledger re-resolve regroups the ledger by key, and must reach the
  answer the incremental passes reached.

A row filed under one merchant while it still answered to a key pointing at
another breaks all four at once: the rename writes an alias for a name the
row was moved OFF, which drags the next real business of that name into the
wrong merchant, and a rename of that business drags the row back out.

## The exception: a line with a habit

An aggregator's merchant name with no entity id behind it is a guess, and
it can guess differently for the same terminal on different days. When a
charge comes back named something its bank line does not say, and that line
has already **agreed** with the aggregator — a row under exactly that line
(a settled hold counts) where the aggregator named the payee and the line
names that name too, all such rows resolved to one ordinary merchant — the
line wins and the charge joins that merchant. One agreeing row is enough:
the line is the bank's own word for the terminal, and a name it contains
outranks a name it does not, however confident the aggregator is. (A
higher threshold would only set how many charges become twin merchants
before the rule applies, and a line whose posted charges all carry a
wallet prefix might never reach it.) No alias is written for the name: it
is one charge's guess, and
a real business of that name under its own line must still get its own
merchant. The **line** is aliased instead, because that is the key the
charge carries from then on; where the line is already mapped, that
mapping is the answer and the charge is filed under it.

A name the string clean reduces to a word the line does contain ("Harbor
Kite" under a "HARBOR KITE SPRINGF…" line) is not doubted at all — it is the
line's payee wearing noise — and is read as the line's payee under that
same clean form, so it cannot fall between the two rules and mint a
merchant named after the noise-stripped word.

### A posted charge that repeats the hold's guess

The feed links a posted charge to the hold it settles, and often guesses
the same stray name for both. The hold's line has already answered for
the name (it is set aside on the hold); the posted charge carrying that
very name is the same purchase, so it is filed the way the hold was — its
name set aside, its own line (usually the hold's line behind a wallet
prefix) aliased to the merchant — rather than judged afresh under a line
that has no history of its own.

That is decided per ROW, and on the exact name the feed repeated (never
its clean form). One sync can carry the posted charge beside an unrelated
charge the feed gave the same stray name under a line of its own; the two
share a key, but the hold vouches only for its own charge. The unrelated
charge keeps its name and its own merchant, its line is never aliased to
the hold's merchant, and the answer does not depend on which of the two
arrives first.

A row whose aggregator name is the processor itself — the feed listing
that name as a payment-app or terminal counterparty — is never a line
agreeing with the aggregator about a payee: a processor's line reads as
the processor's name, and counting it would fold every payee the
processor carries into one merchant.

### Why AGREEMENT, and not merely rows under the line

Two failures rule out the weaker test of "the line names whatever merchant
it has carried so far":

* A bank's constant ("POS DEBIT PURCHASE") mints a merchant named after
  itself out of its own unnamed rows. The line names that merchant
  trivially — it names *itself* — so every payee the household ever charges
  under the constant could be folded into whichever came first.
* Rows the aggregator never named settle LATER in a pass than this question
  is asked (they adopt a merchant by descriptor, which has to see the
  settled rows). Counting them would make a whole-ledger pass answer
  differently from a row-at-a-time one, for the same ledger.

Rows that agree are never doubted themselves — their own line names their
own name — so they settle in the first phase, before any verdict is
reached. Both passes then see the same evidence.

### The evidence is the ledger, not the pass

Whether a line overrules a stray name is asked once per (name, line) pair,
of that line's own history — never of how many lines the name has been seen
under. That count is a fact about the rows still keyed on the name, and
which rows those are depends on how the syncs bundled them: a charge an
earlier sync moved is no longer keyed on the name, so the next charge of the
name saw one line alone, while the same two charges delivered together saw
two and both kept the name. Judged per line, each charge lands where its own
line puts it in every order. A name the aggregator uses under a line that has
never agreed with it is still a payee it knows there: those rows keep the
name, so a name under two lines neither of which overrules it stays one
merchant. For the same reason the resolver's own earlier filing of the name
(its layer-1 alias) does not shield a later row — only a person's rename or a
reviewed merge has answered for a name.

The other facts about a key — which line, and whether it is an outlet — are
asked of every live row carrying the key, never of the rows one pass happens
to be holding.

A charge already moved is absent from its old key, because it carries its
line now. So a second charge of that name turning up later under another
line does not re-open the first decision: it is judged on its own evidence,
and a re-resolve reading both keys reaches both answers again.

## Why the name MOVES off the row

`transactions.merchant_name_set_aside` (migration 137) holds it, and
`merchant_name` is left NULL. The alternative — inferring the exception
wherever it matters — does not survive contact with the four
mechanisms above: each would need its own copy of the rule, and a
whole-ledger re-resolve cannot express it at all, because by then the row
is simply a row whose name disagrees with its line.

Storing the decision *changes the row's key*, so every mechanism that
already reads the key is correct without knowing the rule exists. But it
only works if the key really changes for every reader. A boolean beside the
name would not: it would leave the name in `merchant_name` and ask every
reader to consult the flag through one SQL
fragment, while a couple of dozen of them spell
`COALESCE(merchant_name, name)` by hand and would go on answering to the name.
Moving the name leaves nothing to remember — the row *is* a row the
aggregator never named, which is a shape every reader already handles.

The price is paid in search: `transactions.search_text` is a generated
column over `merchant_name`, so a set-aside name is no longer searchable.
The row is still found by its bank line, which is what the statement shows,
and putting the column into that expression would rewrite the whole ledger
and its indexes on every install.

## What ends it

* **The feed resolves the charge to an entity.** The line outvoted a
  guess; an entity id is not a guess. The name is restored before
  grouping, so the row cannot lend that entity to the line's unnamed rows
  on its way out.
* **A re-sync restates the line or the name.** The judgement was about the
  strings the row then carried, so the feed re-sending exactly those two
  changes nothing, and a feed sending either of them differently puts the
  new name back in `merchant_name`, clears the set-aside one, and drops the
  merchant so the row is resolved afresh (and may be judged the same way).
* **Nothing else.** A restore carries the column, because a restore
  reproduces a household rather than re-opening its decisions.

* A row a person pinned to another payee (next section) is ended by the
  restated line or name and by the person changing the answer, and never
  by an entity id.

The column is internal: no API response carries it, and no client type
knows about it.

## A person's answer for one charge

A person may say a settled charge belongs to another payee than the feed
names (specs/payee-answers.md). The answer moves the feed's name to
`merchant_name_set_aside`, as an overruled name is moved, and writes the
chosen payee's key into `merchant_name`. The row then answers to that key
in every mechanism above. It is the one case where a set-aside row carries
a name (`merchant_sql.PINNED`). Such a row is never resolved from its own
raw record and is never evidence about its bank line or its key: it is one
charge's exception. It is filed wherever its key's alias points.

What ends it: the feed restating the line or the name, or the person
changing the answer. An entity id does NOT end it; the entity is the thing
the person overruled.

## When the string clean changes its mind

Layer 1 is recomputed every night, so an improvement to
`merchant_dedup.canonical_merchant` renames merchants already in the
ledger. One rule in it exists for identity's sake: an **apostrophe joins
the letters around it** — it is deleted, never turned into a word break —
because a feed resolves a payee as "Juniper's Market" while the card line
for the same purchase prints "JUNIPERS MARKET", and the two have to clean
to one string or one business is two merchants. It is the reading
`merchant_identity` already compares descriptors under.

A second rule of the same kind decides **which leading digits are name**.
It stays as narrow as the harm it answers. Most digits a bank prints in
front of a payee are references (an order, terminal, ticket or lane
number, a spaced date or time), and keeping one splits a business into a
merchant per order or per day, which costs a household more than a fused
pair does. So:

* An **ordinal** before the first word is name ("2ND STREET CAFE" and
  "4TH STREET CAFE" are two merchants, "1ST BANK" is not "Bank"): an order
  number is never written as an ordinal. Not before a bank word or a word
  that makes the ordinal a count ("2ND NOTICE", "1ST QTR", "3RD PARTY",
  "21ST NOV"); "1ST MORTGAGE" and "2ND MORTGAGE" stay two.
* A short **letter-and-digit code** before the first word ("A1", "3M",
  "B2B") is name only where dropping it would leave nothing, or one word
  that names a kind of business ("A1 STORAGE" is "A-1 Storage";
  "T1 BLUE KETTLE" and "K2 ACME" are Blue Kettle and Acme). It prints in
  its hyphen spelling, so "A1" and "A-1" are one merchant. A line whose
  other words are all a bank's ("1ST AUTO PMT", "A1 WEB") keeps its old
  reading, and so does a code beside only numbers ("W2 2025"), which would
otherwise fuse every payer printing it; only the bare sign ("3M", "A1
#0042") is its own name. A bank shorthand glued on by an asterisk ("DD
*2ND STREET CAFE") is read past like a wrapper. Known limit: two codes
  before one kind word ("T1 STORAGE", "T2 STORAGE") read as two
  businesses.
* A **processor wrapper** in front changes none of this: what follows it
  is the merchant's own name, so "SQ *2ND STREET CAFE" and "2ND STREET
  CAFE" are one merchant.
* **Plain numbers** keep their old reading: a one or two digit number
  before a distinctive word binds to it ("7 ELEVEN", "7-ELEVEN" and
  "SEVEN ELEVEN" are one merchant, and "76 - SPRINGFIELD" binds like
  "76 SPRINGFIELD"), a short one beside a lone generic word stays
  ("76 FUEL", "MOTEL 9"), and every other number, as well as every digit
  after the first word, is a reference.

The cleaned name is a fixed point: cleaning it again gives itself.

The merge proposer drops every digit from its normal form, so on its own it
would read "2nd Street Cafe" and "4th Street Cafe" as one name. A pair that
differs only by a leading ordinal or code the clean keeps is therefore
vetoed (`merchant_merge._told_apart_by_number_head`). A name with such a
head is never gathered onto a different head, or onto the headless name,
through a third member: pairs that share a head join first, a pair across
heads stands only as a family of its own two, and the families beside it
keep their offers.

A changed canonical moves its rows to the merchant the new string names
(`merchant_identity.re_resolve_recleaned`), and two things attached to the
merchant they left do not live in the merchant tables:

* **A bill's identity** is a merchant id in the bill's own JSON. The
  emptied merchant is therefore marked `merged_into` the one its rows went
  to — the shape a person's merge leaves — and the bill follows the
  pointer at once when matching. The nightly bill pass rewrites the id,
  and it runs BEFORE the merchant pass, so `prune_empty` holds a
  merged-away merchant a bill still names; it goes the night after the
  bill let go.
* **A category rule** is stored under a name. A rule under the old name
  that no alias row and no live merchant answers to any more is moved to
  the survivor's name (`merchant_dedup._rekey_rules`); where the survivor
  has a rule already, a person's outranks a machine's and otherwise the
  survivor's stays.

When a clean splits a merchant, every part gets a copy of its bills, offers,
category rules and person rule. **A 1099 mark is never copied**: it carries
one payee's tax number and nothing says which part that payee is. It goes
along only with the one part that took every charge of the payee it was made
for (a mark a merge folded in is judged on its own strings). Otherwise it
stays on the old merchant, held there with no charge left, and an alert
(`selfemploy.marks_to_place`) asks the household to mark the right payee. It
clears when one of the parts is marked, or the split is undone.

**Undoing merges in another order than they were made.** Bills and 1099 marks
come back right in any order, because both record which bank strings each payee
had when it was merged or renamed, and an undo moves one string: a bill pays,
and a mark stands with, whatever merchants those strings are filed under now.
Nothing is worked out from names, which another payee may have taken since. A
string that was already the target's when a merge was made is not one of them:
it is not journalled and not recorded, so it never keeps the merged payee's
mark or bill from going home. Two strings of one merchant are undone one at a
time, and until both are back a bill pays both merchants.

A bill's note that an older release wrote names every string of the merchant
renamed, not the payee's own. Such notes (they have no `own`) are read back from
the rename journal before an undo takes a change out of it: a string an earlier
merge had brought in was another payee's. Where the journal no longer has a
rename the notes speak of, nothing is guessed: the bill keeps its merchants and
the undo's answer names it (`note`). It also names every bill of a chain that
was undone in part before the update, for the older release could do that in an
order that lost a payee and left no trace (`bills._journal_whole` reads the
activity log, or the numbers of the journal rows, for that).

A 1099 mark an older release noted (its notes have no `own`) is undone the way
that release undid it, step for step (`selfemploy._undo_older`), and a rename
made since adds a note of the same old kind to it. A mark and its number are
never placed by working out afterwards whose they were. That is only used to
hold a number back:

* **A tax number never ends on a payee who did not have it.** At the first undo
  the mark notes whose each number is, from the rename journal (`numbers`). If
  an undo leaves a number with a payee none of whose strings were its owner's,
  it comes off, and the answer names the contractor to check. It is back when a
  string of his is.
* Where the journal had already lost a change, or a payee merged into the marked
  one left no note of its own mark, nobody can say whose the number is. It stays
  where the older undo puts it, and the answer names everybody it can be.

One order is refused: when a newer change of the same string stands, even one
that gave it the same name, the older is not undone, and the answer names the
change to undo first.

A rename that kept the merchant leaves its mark in place; when undoing it takes
the marked payee's last string away, the mark goes with that string, so none
stays on a merchant nothing is filed under.

## When a feed gives a merchant's charges to another

Nobody has to merge anything for a merchant to lose its charges: Plaid
Enrich names an imported line for the first time, a sync sends charges again
with an identity they never had, or the bank corrects a line. Rows that may
already have a merchant are resolved again only through
`merchant_identity.resolve_again` (Enrich and every sync and import) or
`re_resolve_recleaned` (the string clean); a bare `resolve` carries nothing.

What the household said about the old merchant follows only when the feed
put another name to the same payee, and then the old one is retired into the
new, exactly as above. All of this has to hold:

* the old merchant has no charge left, no identity from the feed and no
  string a person or a reviewer mapped to it;
* none of the charges changed its bank line, or a name the feed had already
  given it;
* every live charge under those lines, whichever pass moved it, is with one
  merchant (a history enriched in batches is judged whole, by the last one);
* that merchant is new: no charge under any other line, and nothing said
  about it.

Otherwise everything stays on the merchant it was said about, which is kept
even with no charge left, and nothing is copied or deleted. A tax number on
the wrong payee is worse than one that waits: the bank corrects a
contractor's line to a store and back, and he has his mark, his person and
his category as before.

The one exception is a bill's link, which may name several merchants. When
charges go to a new merchant under the same line, the bill that paid the old
one, and a pending offer to add it to a bill, name the new one too, so a
payment does not turn overdue because half its history was renamed.

A mark whose payments a feed took to a new merchant under the same line, and
which stayed behind because the heir is not clear (the feed had already named
the payee otherwise, or one line turned out to be two businesses), notes
where they went (`selfemploy.note_payments_moved`), and `marks_to_place` asks
about it as it does after a split. A corrected line asks nothing.

**A feed's write and a rename take turns.** A rename, a merge and an undo hold
the household's identity lock exclusively, from reading which strings a
merchant has to moving its rows. Every feed row is written under the same lock
in shared mode (`merchant_identity.SHARED_IDENTITY_LOCK`), so syncs write
beside each other and no charge changes its name while a rename runs. A sync
that commits row by row takes it inside the statement that writes the row and
holds nothing else while it waits; a settling page takes it after the pairing
lock and before the people lock; a transaction that will also resolve takes the
exclusive one before its first row (`before_feed`), since two that held the
shared one and then asked for the other would wait on each other. A person's
rename waits a few seconds for it and then answers busy, try again.

**A merchant's strings are a stored fact.** Resolving a charge maps its string
to the merchant. Between a sync's write and its resolve, and until the feed
sends the charge again when the resolver failed, a corrected charge still shows
its old merchant with another payee's string. What it reads decides nothing: a
rename takes the strings mapped to the merchant (`merchant_dedup.mapped_strings`),
also when no charge carries them any more, and never one mapped to another
merchant, or to none (`raw_strings_for`, `merchant_sql.key_is_its_own`). The
resolver places the charge. When nothing shows under the name any more, the
rename answers what became of it (`why_not`). A charge sent again after a failed
resolve no longer says what it read before (`before_feed` marks it stale): only
a merchant known by that bank line alone is taken for the same payee, and
otherwise a 1099 mark is asked about.

A feed that writes inside one transaction (a pushed account, a locked
import) locks those offers and bills before it writes a row
(`before_feed`): an approval holds them while it stamps the charges.

What hangs on a merchant, all of it moved by those steps and by a rename or
merge:

* by id: its charges and strings, its person rule (`person_rules`), its
  1099 marks (`vendor_1099`, with their undo journal), the bills that pay
  it (`merchant_refs`), the answered merge offers, an outlet's parent, the
  pointer a merged merchant leaves;
* by name: the category rules, and the pending offers to add it to a bill.

As a last guard `prune_empty` never deletes a merchant that a person rule or
a 1099 mark still names.

## A statement's lead-in is not the payee's name

A bank's statement export may write its own word for the kind of entry
in front of the payee — the transaction-type column glued onto the
description: "ACH Withdrawal FABRIKAM TUTORING", "Direct Deposit —
CONTOSO PAYROLL". The live feed carries the same payment without it, and
names the payee besides. The rule: a payment imported from a statement and
the same payment pulled from the feed are ONE merchant, so every figure by
merchant — a window's total, a bill's history — counts both.

Two rules, and both are the string clean's and the resolver's own; no
reader learns anything new.

**The lead-in is cut by the one function that cleans a bank line**,
`merchant_dedup.canonical_merchant`, through `merchant_dedup.strip_lead_in`.
The list is short on purpose: `ACH Withdrawal`, `ACH Deposit`, `ACH
Debit`, `ACH Credit` and `Direct Deposit`, with or without a dash after
them — the entry kinds that are followed by a payee. An ATM withdrawal, a
transfer between the household's own accounts and a deposit "from"
somewhere are followed by a terminal, an account or a place, and cutting
those would mint a merchant per location; they are left alone. A line
that is nothing but the lead-in keeps it: a bank's constant is not turned
into an empty name.

**An unnamed row adopts the merchant its CLEANED line already belongs
to.** A row the aggregator never named is filed by its bank line, and
adopts the merchant other rows under that exact line were given
(`_merchant_by_bank_descriptor`). The statement's line is never that exact
line — the lead-in on one, the amount inside the other — so the same
question is asked once more of the cleaned line
(`merchant_identity._cleaned_line_evidence`, in `resolve`, after the exact
line and the hold have had their say): the rows the aggregator NAMED whose
own line cleans to the same string. The tests are the exact line's,
unchanged: those rows carry one aggregator name, resolve to one surviving
merchant, and the line names that merchant or that name
(`_descriptor_names`). A cleaned line with no distinctive word (four
letters, not a word for a kind of business or a bank mechanic) is never
looked up: generic words name nobody. Only named rows are evidence, never
another unnamed row, and never a row the pass is itself deciding by its
line (that includes a row whose aggregator name is simply its line), so
no adopter can see an adopter, a whole-ledger pass answers as a
row-at-a-time one does, and a row being re-resolved cannot vouch for the
merchant it is being moved off.

What is deliberately NOT done: the cleaned line never mints or renames a
merchant by itself. With no named row under it, the row is filed as
before, under the name its line cleans to — now without the lead-in.

### A person's choice wins

- A string a person renamed or a reviewer merged has an alias that is
  theirs (`manual`, `llm`): such a group is not an adopter at all, and the
  nightly recompute never rewrites those aliases. A merchant a person
  named keeps its name and its rows.
- A new string of a spelling family a person named (the same clean as
  strings they mapped, all to one name) follows their merchant, as before:
  the cleaned-line question is not asked for it.
- A category override is a property of the row and is untouched by which
  merchant the row is filed under.

### How the ledger already there is brought along

`merchant_dedup.apply` recomputes every machine-written (`layer1`) alias
each night. A key whose clean changed — here, every unnamed line that
carried a lead-in — is re-resolved by `re_resolve_recleaned`, which runs
`resolve` over its rows: they adopt the feed's merchant where the cleaned
line answers, and otherwise join (or mint) the merchant the shorter name
names. The merchant they left is retired into the one they went to, or its
bill and rule are copied to each part when it split, exactly as for any
other change to the clean. A second run finds no clean that changed
and moves nothing: the pass is idempotent. An unnamed row whose clean did
NOT change keeps the merchant it has until something re-resolves it; rows
arriving from then on are decided by the rules above. No migration, no
new column, and nothing an older client reads changes shape.

## A line that has its merchant keeps it when the feed first sends an entity

A feed can go years naming a terminal's charges without an entity id, and
then start sending one. The id is new to the household, so no merchant
carries it, and taken alone it mints a merchant: the same bank line then
answers to two merchants from one day to the next, the new one holding
that week's charges and the old one the history. The merge offer that
follows asks the person to fix what the resolver did.

So before an entity seen for the FIRST time mints a merchant, the rows'
bank line is asked whose it already is. One function decides,
`merchant_identity._first_entity_answers`, read for every such group of a
pass before anything is written, and it answers with the line's merchant
only when all of these hold (each is a reason to refuse):

- no merchant carries the entity id yet, the feed calls it a merchant (not
  a marketplace, a payer or an institution), the group is not an outlet,
  and no person has renamed the key (their answer is taken first, as
  always);
- every live row keyed on the name sits under ONE bank line. A name the
  feed uses under several lines is a payee it knows across them, and it
  keeps its own merchant;
- the line names the entity's name (`_descriptor_names`): an entity the
  line does not spell is the feed saying the charge is somebody else's,
  and it still gets its own merchant;
- the line has already agreed with the feed about a payee (a row under
  exactly this line, a settled hold included, whose feed name the line
  names) — the test the stray-name rule above uses, so a bank's constant
  never qualifies;
- every other row under the line resolves to one surviving merchant, an
  ordinary one, that has no entity id of its own.

Then that merchant takes the entity id (and the logo and site, where it
has none) and the rows are filed under it. It keeps its name and who
named it. From then on the entity IS that merchant: a later charge of the
entity under any line goes to it by id, so the answer does not depend on
which pass sees the rows, and a whole-ledger re-resolve reaches it again.
The evidence is the ledger as the pass found it — rows the same pass has
yet to resolve carry no merchant and are not evidence — so two syncs
delivering the rows in either order agree.

What it deliberately does not do: an entity that already has a merchant is
never overruled by a line (that pair is two live merchants, and joining
them is a merge a person is offered); a line whose merchant has another
entity keeps both; nothing is renamed.

### The twins already minted

`merchant_split_repair` (nightly, bounded, journalled like a rename and
undone from the Merchants page) carries one more kind of candidate,
`first-entity-name`: a merchant the feed's entity minted, that nobody has
touched — named by the feed, no parent or child, nothing merged into it,
no alias a person or a review wrote — whose every live row sits under one
bank line that answers, by the rule above and on the evidence of the
line's OTHER rows only, to a single older merchant. It is merged into that
merchant through `merchant_dedup.rename`; the emptied row keeps the entity
id and points at the survivor, which is how the next charge of the entity
finds it. Never touched: a pair a person answered "not the same", a
merchant either side of which a person named, merchants a person taught
different categories. A merge the person undoes stays undone (the undo
leaves an alias of theirs on it, which takes it out of the candidates).

## Which side of a merge offer survives

`merchant_merge._rank` orders the two sides, and `propose` stores the
offer onto the higher: **the merchant with more rows survives; with equal
rows, the one whose first charge is older; then the name's quality as
before** (backed by an entity, not bank-prefixed, more than a kind of
business, the fuller name), and the id last so a run is reproducible. An
offer therefore never asks a person to rename a long history after a
merchant that appeared this week. One exception stands from the cut-name
rule (specs/settings-status-lines.md): a name that is another member's
name cut short never survives, whatever its rows, and the full name is
kept.

An offer's id is the pair, whichever way it points, so a pair a person
rejected stays rejected. A PENDING offer stored the other way round (the
ledger grew, or it predates this rule) is turned in place by the nightly
run, `merchant_merge.run`: same id, the two sides and the evidence
rewritten. Until that run a stored offer reads as it was stored; both
clients print the sides the server sends and decide nothing.

An approve names the survivor it was shown (`into_id`); one whose
survivor no longer names the merge the offer stands for is a 409 and
nothing merges (`merchant_merge._shown_is_this_merge`). An older app sends
no survivor, so its approve cannot be told from one listed before a turn.
The offer therefore keeps the fact that it was turned (`evidence.turned`),
written by the two things that turn one: the nightly, and an approve whose
fold leaves another offer's listed survivor no longer answering for it.
An approve without a survivor on a turned offer is a 409 too; on an offer
never turned it merges as stored, which is what every listing showed.

An offer is shown and counted (`merchant_merge.live_pair_sql`) only while
both merchants hold a counted row — not removed, not on a shadow account
(`links.shadow_ids`). That is a reading of today, never a stored verdict:
rows withdrawn and re-posted by a feed, an account hidden for a while or
a failover that swaps a card's primary feed all come back, so the offer
waits pending and reappears with its reasons worked out again. The
nightly retires an offer ('stale') only when a merchant was merged away
or deleted (`pair_merchants_sql`), which a pair never recovers from.

## The catalog is printed in the server's order

`GET /api/merchants/catalog` filters (`filter`: one-off, unnamed, seen
this month) and sorts (`order`/`sort`: count, name, spend, recency)
before it caps the page (`merchant_dedup.listing`), with "this month"
read as the household's month (`localtime.now_local`). Both clients print
`merchants` in the order it came and filter nothing again: a second pass
on the client, by the device's own clock and a client copy of the
"unnamed" test, would drop rows the server sent near midnight or in
another time zone. A filter switch shows the previous page until the new
one lands (the query keeps its last page as a placeholder), as a search
already did.

## The "After merge" box is the server's sum

Each pending offer carries `merged` (`merchant_merge.merged_facts`): both
sides' rows and total together, the first and last date they span, and
what the folded side adds as printed strings — `rows_delta` ("+12") and
`total_delta`, the change in the survivor's total as the difference of
the two totals AS PRINTED in whole dollars ("+$250", "−$50"), so the
three figures on the box agree to the dollar. It is null unless both
sides have facts. Both clients print these fields and add nothing: a
client typing its own "+" before the change would read "+-$50" below zero.
An older server sends no `merged`, and the box shows its words without
figures.
