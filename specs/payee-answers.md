# Which payee a charge belongs to, when the bank's name is doubted (spec)

Implemented by `server/oikonome/engine/payee_check.py`. The stored shape of
an answer on the row is spelled once, in
`server/oikonome/engine/merchant_sql.py` (`PINNED`, `NOT_PINNED`,
`FEED_NAME`). How an answer joins the identity key is in
specs/merchant-identity.md, "A person's answer for one charge".

## What it is for

A settled charge can arrive filed under a payee it was not paid to: the
bank's own line already says the wrong name, and the feed resolves an
entity for that line. An entity outranks every reading of a bank line, so
the resolver files the charge under the entity's merchant, and nothing the
ledger holds can prove which side is right. The app therefore asks a
person "Which payee is this?", offers exactly two answers, and keeps the
answer through every later sync, restore and release.

Fixtures and examples here are invented: a bank line
`FABRIKAM MARKETPLACE` (the feed's entity "Fabrikam"), a hold line
`CARD HOLD 7Q2 NORTHWIND MAILER` (the merchant "Northwind Mailer"), an
account called "Shop checking".

## The one function that decides

`payee_check.asks(conn, today, *, txn_ids=None)` decides, at read time,
which settled charges are asked about. Nothing it decides is stored. Every
surface reads it, or `payee_check.state`, which adds the stored answer; no
client and no other module judges the rule.

A charge is asked about only when ALL of these hold:

- it is settled, live and a charge (money out); a refund is never asked;
- it is dated in the last 180 days;
- its account is not a shadow account (`links.shadow_ids`), not an
  investment or crypto account, and its category is not a transfer or a
  loan payment;
- it has no outlet, and the feed named it;
- the merchant it is filed under exists, carries a feed entity, and is a
  merchant or a marketplace;
- no answer holds for it, and the pair is not silenced (below);
- the household setting `payee_questions` is not `"off"`.

and one of the rules below offers another payee.

### Rule "hold": the hold disagrees

The feed links the charge to the hold it settled. The rule asks when:

- the hold is on the same account, has no outlet, and its amount is the
  charge's amount (a tip or a partial capture is out of scope);
- the hold's key, `COALESCE(merchant_name, name)`, has an alias that names
  a live merchant H (merge chains followed), H is not the charge's
  merchant T, and H is an ordinary merchant;
- the hold's LINE names H (`merchant_identity._descriptor_names`). The
  hold's own `merchant_id` is never read: a hold is a removed row and may
  have lost it;
- the two payees are unrelated: neither name is a reading of the other,
  the charge's line does not read as H, and the hold's line does not read
  as T;
- the two lines share no alphabetic word of three or more letters.

The offered payee is H. The offered key must be the same string month
after month, and a hold line is not (it carries a per-authorization
code). So the key is, in order: the key most of H's own live, feed-named,
unpinned rows carry (most rows, then the lowest string), among the keys
whose alias names H; else the hold's feed name; else the hold's line. A
key that has come to name another merchant is not offered: the answer is
filed by the key's alias, and would land there.

### Rule "repeat": the household already corrected this line on this account

When the hold rule did not ask, and an answer `other` exists on a charge
still on the ledger (not a removed row), on the SAME
account with the same bank line and the same feed name as this charge, the
charge is asked about, offering that answer's key (the latest answer, then
the lowest transaction id). No amount and no date is compared. The rule
does not fire when the charge has a linked hold on the same account, of
the same amount, whose payee is the charge's own merchant: the hold agrees
with the bank.

A charge whose OWN stored `other` answer no longer holds is asked again,
offering that answer's key, unless it is now filed under the merchant that
key's alias names. For this arm the entity condition and the 180-day
window are dropped; every other condition stays. Without it a lapsed
answer would be lost, because there is no manual door.

### Silence

A pair is (account, bank line, the surviving merchant the offered key's
alias names), so two keys of one payee are one pair. Two answers `bank`
for a pair silence it, per rule: `bank` answers given to "repeat" asks
silence only "repeat", and the same for "hold". Counted over the stored
answers as they stand, holding or not, on charges still on the ledger: an
answer left on a removed row counts for nothing.

### The alert cap

At most three payee alerts are shown per household, newest first. The cap
is on alerts only: `asks`, `state` and the answer door judge the rule
uncapped, so every asked charge shows its question when opened.

## The stored form of an answer

Table `payee_answers`, one row per charge, keyed by transaction with a
foreign key that cascades on delete:

| column | meaning |
|---|---|
| `verdict` | `other` (it is the offered payee) or `bank` (the bank is right) |
| `payee_key` | the offered identity key, a string of at most 600 characters, never a merchant id |
| `bank_line` | the charge's bank line when answered |
| `feed_name` | the feed's merchant name when answered |
| `rule` | `hold` or `repeat` |
| `answered_at` | when |

An answer **holds** while `bank_line` is still the row's line and
`feed_name` is still the feed's name on the row. An answer that no longer
holds is inert: it pins nothing, the charge may be asked about again, and
a new answer replaces it. The app never deletes one.

A **pinned** row is one whose `merchant_name_set_aside` and
`merchant_name` are both set: the feed's name moved aside, the chosen
payee's key in its place. No other writer produces that shape.

`payee_check.apply(conn, txn_ids=None)` makes rows agree with the table,
both ways, under the household's identity lock:

- a holding `other` answer whose row is not pinned: the row is pinned and
  filed under the merchant the key's alias names. Where the key has no
  alias with a live merchant, the row is NOT pinned; it is counted and
  tried again on the next run. A merchant is never minted for an answer.
  A store's category stamp on the row is cleared; nothing else of the
  store's is touched;
- a pinned row with no holding `other` answer: the feed's name goes back
  and the row is resolved afresh. A category a merchant rule wrote on the
  row leaves with the payee: the feed's own category goes back (for an MX
  charge, read again from the names MX sent, as its sync reads them) and the
  rules of the payee the row returns to decide from there. A category a
  person set on the charge, and one no merchant rule wrote, are not
  touched; nor is the category of a row the feed gave none, which keeps
  the rule's category and its source.

It runs at the answer door (also for a repeated answer that writes
nothing), on every sync for the synced rows that have an answer, at the
start of the pass that follows every sync, over every charge with an
answer and before any store is matched (`payee_check.apply_answered`), in
the nightly merchant pass, after a re-anchor and at the end of a restore.

## Answering

`POST /api/transactions/{txn_id}/payee-answer` with
`{verdict: "other" | "bank", fp}`. The client can accept or refuse the
server's offer; it cannot name a payee, so no free text reaches the key.

`fp` is sixteen hex characters over the transaction id, the bank line, the
feed name, the offered key and the stored verdict. The door takes the
identity lock (bounded), then the row, judges that one row again and
compares:

- same `fp`: the answer is written and applied, and the new state and the
  row's payee come back;
- the stored answer already this verdict for the same strings, whatever
  the `fp`: 200 with `changed: false`, nothing written;
- different `fp` otherwise: 409 with the current `payee_check` in the
  body, nothing written. A row with neither a question nor an answer (its
  pair was silenced, or its payees merged, since the client read it) is
  the same 409 with `payee_check: null`: the clients take the question off
  the row;
- a removed or unknown row: 404; a pending row: 400.

Changing an answer is the same request with the other verdict and the
current `fp`. With `payee_questions` off the door refuses a new answer
(409), and an answered charge carries `fp: null`: the answer shows and
there is nothing to change it with. Each answer that changes something
writes one line to the household's activity log; who answered is recorded
there and not with the answer.

Each row of `GET /transactions`, and `GET /transactions/one`, carries
`payee_check: null | {state, rule, bank_payee, offered_payee, fp}` with
`state` one of `ask`, `other`, `bank`. An older client ignores it and
prints the right payee anyway, because `payee` and `display_payee` are the
server's.

## What ends an answer

- the feed restating the charge's line or its name (the ingest upsert
  puts the new name back, clears the set-aside name and drops the
  merchant, in one statement);
- the person changing the answer.

An entity id does not end it: the entity is the thing the person
overruled. A feed that later restores the old strings finds the answer
holding again, and the same sync pins the row again.

## What an answer survives

- a feed re-sending the charge: the upsert keeps the key while the feed
  repeats the same two strings;
- a whole-ledger re-resolve: the resolver skips a pinned row and files it
  by its key;
- a rename, merge or undo of the chosen merchant: rows move by key;
- a charge the feed re-issues under a new id (`sync/reanchor.py`): the
  answer moves with the person's other work. The move holds the people
  lock, and the identity lock is never asked for after it, so the pin is
  written once that transaction has ended: at once when the sweep runs on
  its own, else by the pass that follows the same sync, which opens with
  it before any store is matched. A duplicate row retired onto its twin
  is the same case;
- a bank reconnect that re-ids restored rows (`sync/adopt.py`): the
  answer follows through its declared foreign key;
- an export and a restore: the archive carries `payee_answers.csv`, and
  the restore ends by making rows and answers agree (`apply`);
- a feed removal: the row stays, removed, with its answer.

A charge deleted outright (its account deleted, an import undone) takes
its answer with it.

## What follows the answer

- the store matcher leaves a pinned row alone (no stamp, no order record),
  also when the pin lands while a match is running: the matcher looks again,
  with the rows locked, before it writes;
- the chosen payee's category rule is applied by the usual trust guard;
- anomalies, person rules and bills matched by merchant identity read the
  charge as the chosen payee's. A bill with no merchant identity still
  matches by text, which includes the bank line, and this is not changed.

## Where it shows

The same words on the web and on the phone, from one file each client
carries byte for byte (`webapp/src/payeecheck.ts`,
`mobile/src/lib/payee-check.ts`); the clients word what `payee_check`
says and judge nothing.

- **The opened charge.** State `ask`: "Which payee is this?", a line
  saying where the bank filed the charge and what says otherwise (the
  hold, or an earlier answer), and two buttons, one per payee. States
  `other` and `bank`: what the person said, and "Change", which offers
  the two buttons again. A read-only member reads the lines and is
  offered no button. On a 409 the client shows "This charge changed since
  you opened it." and the state the server sent back.
- **Lists.** A chip, "Which payee?", beside the payee of an asked row.
  Nothing on an answered row.
- **Alerts.** One alert of kind `payee`, severity info, per open
  question, the newest three (`payee_check.ALERT_CAP`), built by
  `engine/alerts.build` from `status["payee_asks"]`, which
  `web/report.gather` fills from `asks`. Today, the Alerts page and the
  daily mail's closing section all read that one list. The link opens
  Transactions searched for the charge on its day. The cap is on alerts
  only: every asked charge shows its question when opened.

An answer that changes something clears that charge's alert in the same
request (`payee_check.settle_alert`, after the answer has committed): the
one logged line `alerts.payee_line` gives for the question as it stood,
by `alerts.retire_line`, under the alert log's lock and stamped like any
clearance. A Today build that read the ledger before the answer cannot
raise it back; a later build that asks about the charge again raises it
as new. Both clients read the alert list again after a successful answer.

An older client ignores `payee_check`, shows the alert with its link, and
prints the right payee after an answer made elsewhere.

## The household setting

`payee_questions` has no control in Settings; absent means on. An operator
can set it to `"off"` for a household: then nothing is asked, no alert is
built, and the door refuses a new answer, while answers already stored
still apply and still show. The key is an instance's policy, not a
household's data: an export and a restore drop it.
