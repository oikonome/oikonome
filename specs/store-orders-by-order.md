# Store orders pushed by order (spec)

Implemented by `server/oikonome/sync/amazon_orders.py` (`import_by_order`,
`order_key`, `methods_contradict`), routed in
`server/oikonome/web/api_imports.py` (`amazon_import_api`), with the Origin
rule in `server/oikonome/web/security.py`
(`script_token_push_from_anywhere`) and the matcher rule in
`server/oikonome/engine/store_match.py` (`NOT_ON_A_CARD`). The public
contract for whoever writes a sender is in `docs/community-scripts.md`,
"Pushing store orders by order". Worked examples are in
`server/tests/fixtures/store_order_keys.json`: the server's tests read that
table, and a sender should be tested against it too.

This spec holds the server's side only: what the door takes, what it adds
and what it refuses. The mode is for any sender: a script on the host, or
one that runs in a person's own browser, whose requests carry an origin of
their own ("The Origin rule").

Examples here are invented: orders `900-0000001-0000001` and so on, labels
`main` and `partner`, a card ending `1234`.

## What it is for

The store-orders door (`POST /api/import/amazon`) takes rows of an order
history and stores them; the app then matches them to card charges. The
ordinary push trusts each row's key and heals one case by itself (the same
order re-dated within ten days is moved). That suits one sender that
always reads the store the same way.

It does not suit two senders that read the same orders differently. One
may hold an order as a single row at its shipment price, another as the
card's two charges for it; one dates a charge the day it shipped, another
the day it was ordered. Pushed through the ordinary path, the second
reading lands beside the first, or moves the first's date, and an order is
stored twice. A duplicate does its harm in the matcher: a charge shows the
wrong order's items, or a real charge stays unmatched.

So the door has a second mode, chosen by `"by_order": true` in the body.
In that mode the server **only adds**. It never changes or removes a
stored row, and it adds a row only where it can show the row is not money
already stored. What it cannot decide it refuses and lists.

Adding is preferred to replacing because a replace is only as good as the
newest reading, and a reading can be wrong in ways the server cannot see.
The cost is stated plainly below, under "What the rule gives up".

A push without the flag is the ordinary push, unchanged in what it reads,
writes and answers.

## The one function that decides

`import_by_order(conn, orders, dry_run, source, new_account)`. Nothing
else writes in this mode. It runs inside the door's transaction, under the
same per-household lock the ordinary push takes, so two pushes never
decide side by side.

It issues `INSERT` on the orders table and no other write to it. The
ordinary path's re-dating and its filling of an empty item list do not run
here.

## The key

A row's key is built from its own fields:

    account|order_number|YYYY-MM-DD|C or R|amount

- `account` is the label as it will be stored; a row that names none gets
  the default label `main`.
- the date is the day alone, however the row spelled it;
- `C` for a purchase, `R` for a refund;
- the amount is written from whole cents: an optional minus, the dollars,
  a point, two digits (`-18.75`, `1000.00`, `-0.01`).

The server builds the key itself (`order_key`) and refuses a row whose
`dedup_key` is anything else. Before this mode the key was whatever the
sender sent; two senders spelling one row two ways is the duplicate this
mode exists to prevent. One legacy spelling is tolerated when keys are
compared: `-0.00` is `0.00`.

The payment method is not in the key. Every row stored before this mode
lacks it there, and adding it would make each of them look new.

## The add rule

Amounts are whole cents throughout; every sum is over cents.

### Rows

A row is refused, and its whole order with it, when:

- it fails a check the ordinary push would skip it for (a date or amount
  that cannot be read, a text field that is not text), or its amount is
  zero, is a fraction of a cent, has the wrong sign for its side
  (purchases are negative, refunds positive), or its refund flag is not a
  plain yes or no: `bad_row`;
- it names no order: `no_order_number` (such a row belongs to no order and
  is refused by itself);
- its order number or account label is longer than 200 characters (or
  its `dedup_key` longer than the two could make it), or it holds a key no store can take (a NUL in a nested
  key): `bad_row`. A NUL in a value is dropped, as on the ordinary push;
- its `dedup_key` is not the key its fields give: `key_mismatch`.

A row is stored at the cents its key states, whatever float or text
spelled the amount.

### Orders

Rows are grouped by order number. An order is refused whole, with nothing
written, when:

- any of its rows was refused (the order takes that reason);
- its rows disagree on the account (`mixed_account`), on `order_total`
  (`mixed_total`) or on `reading` (`mixed_reading`);
- `order_total` is missing, is not an amount of whole cents, or is
  negative (`no_total`);
- `reading` is missing or not one of `list`, `order_view`, `shipments`,
  `total_only` (`unknown_reading`);
- two of its rows have the same key (`identical_charges`): the key cannot
  hold two charges of one order on one day for the same cents, and keeping
  one would lose a real charge. This holds whatever methods the two rows
  name;
- its reading is `total_only` and it has more than one row, or a refund
  (`total_only_shape`).

The checks run in that order, so the reason never depends on the order of
the rows.

### The account

- An order number already stored under another label is listed in
  `other_account`. The label is part of the key, so the same order under a
  second label would be a second copy.
- A label the household has never used (no stored order carries it, no
  person rule names it) is listed in `unknown_account`, unless the push's
  `new_account` is exactly that label. A slip of spelling must not quietly
  start a second account.

### Each side

Purchases and refunds of an order are decided separately. A side with no
pushed row is not decided at all. For a side, S is the rows stored for
(account, order, side) and P the rows pushed.

1. **Pairing**, one to one, in a fixed order:
   1. each pushed row pairs with the stored row of the same key;
   2. the pushed rows left, sorted by date, then cents, then method, each
      take the nearest unpaired stored row of the same cents, dated within
      ten days, whose method does not contradict. A tie goes to the
      earlier stored date, then the smaller key.
2. **Freeze.** If any stored row is left unpaired, nothing is added to the
   side. The stored rows hold the order in a shape this reading cannot be
   mapped onto, so any addition could be the same money twice.
3. **Bound.** Otherwise the unpaired pushed rows are added when the stored
   rows plus the added rows stay within `order_total`; if not, the order
   is refused (`sum`).

**Methods contradict** when they cannot be one payment. A method "carries
four digits" when its last four characters are digits and the character
before them is not (`Visa - 1234`, `Visa ****1234`; not `12345`). Two
methods contradict when both carry four digits and the digits differ, or
when one carries four digits and the other is a store balance (the value
`Gift card`, or one of the store's own names for a balance, points or
rewards payment that an earlier import may have stored). A method that
names no card contradicts nothing: empty, `unknown`, a card type alone, or
a value that only says the money was not on a card. Stored rows often name
only the card type.

So a card charge and a balance payment of the same cents a few days apart
are never taken for one another: the stored one stays unpaired and the
side freezes.

**The readings.** `list`, `order_view` and `shipments` are treated alike:
each is the order's real rows. `total_only` is one row at the order's
total, sent when no charge rows could be read, and is the weaker claim:

- its near-date pairing has no ten-day limit, because the row is dated the
  day of the order and the stored charge may be weeks later;
- it is stored only into an empty purchases side. Against anything stored
  it is `same` when it pairs and `already_stored` when it does not.

It follows that an order stored at its total is never replaced by charge
rows that arrive later: one charge of the same cents is that row, anything
else is another shape.

**One side past the total refuses the order whole.** When either side
would exceed `order_total`, neither side is written: a reading that is
wrong about one side is not trusted for the other.

| Stored for the side | Pushed | Done | Side ends |
|---|---|---|---|
| nothing | rows within the total | added | added |
| nothing | rows above the total | nothing | `sum` |
| rows | all pair, every stored row paired | nothing | same |
| rows, all paired | further rows within the total | further rows added | added |
| rows, all paired | further rows above the total | nothing | `sum` |
| rows, some unpaired | anything | nothing | frozen |

Why the bound stays although freezing does most of the work: with nothing
stored, a stray extra row (one read twice, one that is not this order's)
would still be stored, and the order's own total stops it. The server
keeps no order total; each push is judged by the total it brings.

### A key held by another order

A stored row may hold a pushed key under other fields (a row written
before keys were checked). The key is taken, so the order cannot be stored
as read: it is listed in `already_stored` and nothing is written. The same
happens if a key is taken between the decision and the insert.

### A stored row without an order number

The ordinary push takes rows that name no order, and such a row cannot be
found by the order it belongs to. So before an order's sides are decided:
if a stored row with an empty or all-blank order number, on the same
account, has the
same cents as any pushed row of the order and is dated within ten days of
it, the order is listed in `already_stored` and nothing is written.
Nothing can show the stored row is not that charge, and adding would
store it twice. The freeze errs toward not adding, and it is not told
apart in the answer: an order held back by it reads `already_stored`,
exactly as a fully stored order does.

### What is written

An added row is written with every column the ordinary push writes, items
included, by the same cleaning.

## The answer

    {"ok": true, "by_order": true, "dry_run": false,
     "pushed": 4, "groups": 3,
     "account_known": true, "known_accounts": ["main", "partner"],
     "new": 1, "grew": 1, "same": 0,
     "added": ["<the key of each row added>"],
     "already_stored": [], "other_account": [], "unknown_account": [],
     "refused": [{"order": "900-0000003-0000003", "why": "sum"}],
     "amazon_match": {"…": 0}}

- `pushed` is the rows received; `groups` the orders received, a row that
  names no order counting as one.
- The three counts are of orders, each counted as it is decided, never
  "rows after minus rows before":
  - `new`: rows were added and nothing was stored for the order before;
  - `grew`: rows were added and something was stored for it;
  - `same`: nothing was added and no side was frozen.
- `added` lists the keys of the rows added.
- `already_stored` lists the orders with a frozen side (or a taken key).
- An order can be in two places when its sides end differently. Purchases
  the same and a refund added: it counts under `grew`. Purchases frozen
  and a refund added: it is in `already_stored`, its refund's key is in
  `added`, and it counts under `grew`. An order with a frozen side and
  nothing added is in `already_stored` and in none of the three counts.
- Every order received is in at least one of: the three counts,
  `already_stored`, `other_account`, `unknown_account`, `refused`.
- `known_accounts` is the labels the household's stored orders carry plus
  those its person rules name (in use or switched off), sorted.
  `account_known` says whether every label in this push that reached the
  account check is among them; a push that names none answers true.
- The lists are sorted, so the answer does not depend on the order of the
  rows.
- A refused order is never an error status. A malformed body is a 400 as
  on the ordinary push. So is a `by_order` or a `dry_run` that is not
  true, false or null (the text "true" and the number 1 included), and,
  once the body says `"by_order": true`, a `source` that is not `plugin`
  or `export` and a `new_account` that is not text.
- **A dry run can never write.** `"dry_run": true` without
  `"by_order": true` is a 400, because the ordinary push has no dry run
  and would store the rows. A body with neither key, or with both false
  or null, is the ordinary push exactly as it always was; `source` and
  `new_account` are not read there.

The answer tells the holder of a push token, for each order it names,
whether the instance already holds it, and the household's account labels.
That is a narrow read through a write door, accepted for what it buys: a
sender that can show what it would add before it adds anything.

### Dry run

`"dry_run": true` decides everything and returns the same answer, with
`added` listing what would be added. It writes nothing, stamps no
heartbeat, does not run the matcher, and answers `"amazon_match": null`. A
dry run may carry no orders at all (a real push of none is refused): that
is a connection check, it waits on no lock, and it answers the labels.

### Heartbeat and matcher

A real push that had at least one order read whole stamps a heartbeat
named for its sender: `"source": "plugin"` stamps one of its own;
`"export"`, or no source, stamps the store-orders one the ordinary push
uses. Neither is put on watch by this mode, whatever credential carried
the push: sittings on following days are not a schedule whose silence
should raise an alarm. A push whose every order was unreadable stamps
nothing, so a broken sender does not look healthy.

After a real push that added a row, the matcher runs as after an ordinary
push: only if its chain lock is free at that moment, and otherwise the
answer says the next sweep will match.

## Older clients, stale tabs, restore

No client of the app reads or sends any of this; the mode is for senders.

- A sender that does not know the flag keeps the ordinary path.
- A restore puts back the rows an export held. A by-order push after it
  adds what is missing by the same rule; nothing about the rule depends on
  when a row was stored.
- Rows the ordinary path wrote and rows this mode wrote are the same rows
  in the same table. **An ordinary push beside by-order rows can still
  re-date or duplicate them**: its ten-day re-dating will move a by-order
  row to the date it brings, and a row of other cents is stored beside the
  by-order rows. A sender that shares an instance with by-order pushes
  should push by order too. `docs/community-scripts.md` says so.

## What the rule gives up

Each of these is listed in the answer, never dropped silently:

- An order stored in another shape stays as stored. Its card charges, read
  later, are not added, and stay unmatched as before.
- An order whose charges exceed the total it states (a tip, an item priced
  by weight) is refused on the sum.
- An order with two identical charges on one day is refused.
- Stored rows are never improved: no item names on rows that have none,
  no better date, no last four on a row that names only the card type.
- Adding rows can change which order a stored charge is matched to. The
  matcher pairs one record with one charge by exact cents, and prefers a
  record that names the card. A new row can take a charge an older row
  held, and the older row then takes another. Nothing stored is changed;
  what a charge shows can be.

## The Origin rule

Every write whose `Origin` (or `Referer`) names another host is refused
before any credential is read; that is the app's defence against a
foreign page riding a signed-in browser's cookie. A browser extension's
request carries the extension's own origin, so it was refused too.

One request is exempt: a `POST` to exactly this door that carries a script
token in its `Authorization` header.

Why that is safe:

- The Origin check protects the cookie, which a browser attaches by
  itself. A bearer token is never attached by the browser.
- A request that claims a script token is judged by the token alone. A bad
  token is refused; the cookie beside it is never read. So there is no way
  to pass the Origin check on this rule and then be signed in by a cookie.
- "Carries a script token" is one predicate
  (`auth/api_tokens.carries_script_token`), read by the Origin check and
  by the token check: the scheme and prefix, spelled exactly. A header the
  token check would not take as a script token is not exempt.
- Both read the path through one helper (`security.route_path`), so on an
  instance mounted under a path prefix the request the one exempts is the
  request the other authorizes.
- The instance sends no CORS header, here or anywhere. An ordinary web
  page that was handed a token still cannot use the door: its preflight
  fails. Only an extension the person granted this host can send the
  request.
- The exemption skips the Origin check and nothing else. The token's
  validity and scope, the rate limit and the automatic ban are as before.
  A read-scoped token is refused at the door as it always was.
- Only this door. The other doors a script token may open have no browser
  caller and keep the refusal.

A thief with a push token gains nothing from the exemption: a token could
always be used from a script that sends no Origin at all.

## Records not paid by a card

A store record paid from a store balance, with points or with rewards is
money no bank feed carries. Matched by its cents alone it would take an
unrelated card charge of the same amount and show another purchase's items
on it. So the shared store matcher leaves such records out of both of its
passes (the exact pass and the split pass), for every store.

- "Not paid by a card" is `payment_method` equal, exactly, to one of a
  small named set (`store_match.NOT_ON_A_CARD`): `Gift card`, which is the
  value this contract writes for a balance payment, the store's own names
  for a balance, points or rewards payment, and the value an import may
  have stored for the part of an order that was not charged to a card.
- A method that names a balance and a card in one value stays matchable:
  part of it is on the card. So does a method that is merely unknown.
- The matcher rebuilds its matches on every run. A match such a record
  held is gone after the next run; the charge is then stamped as any
  charge without a record is, and the category parts the old match gave it
  go with the match. A charge a person pinned or split by hand is left
  alone, as on every run.
- Records paid by a card, and records that do not say how they were paid,
  match exactly as before.
