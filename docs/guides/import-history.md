# Import history and rollback

Every file import is **batch-tagged**: the Import page's **Recent
imports** list shows each batch — **When**, **File**, **Source**,
**Rows** — with an **undo** button. Undo asks you to confirm first,
naming the row count and anything else that would go with them.

## Rollback is safe by construction

Imported row ids are content-hashed, so re-importing the same or an
overlapping file converges on the same rows instead of duplicating
them; each batch that touched a row is remembered on it. Rolling back
a batch removes that batch's claim and deletes **only rows no other
batch still owns** — undoing a re-import can't destroy rows an earlier
import legitimately created.

An import reports two numbers: the rows it **added**, and the lines the
ledger **already held** (importing the same file twice says "nothing
new"). **Rows** in the list is what undoing that import alone would
remove today, so it reads 0 while another import still holds the same
lines, and goes up when that one is undone. A row no import added — one
a bank feed brought, or one from before imports were tracked — is never
removed by an undo, however many imports matched it since.

When a newer version reads a line differently from an earlier import —
its sign, or the year a December→January statement's January lines fall
in — importing the same file again corrects the rows that import made,
in place, with your notes, receipts and categories kept on them, rather
than adding a corrected twin beside each.

## Deduplication against live sources

A file that overlaps a connected account's window must not
double-count. The importer matches file rows against aggregator rows
one-to-one (exact amount, a few days of posting-date drift tolerated,
description-aware) and keeps the connected source's copy.

A row is met on its own day first, then on a day up to three away. Where
a file ends and the feed begins, only a charge that stands alone on both
sides is met on another day; a fare you pay every day stays in, because
past its last day the other side says nothing about it. The same holds
the other way round, when a newly connected bank brings charges a file
already holds. Right at such an edge a repeated charge the two sides date
differently can show twice. That is on purpose: a double can be seen, a
missing charge cannot.

## What a file must say

- A row with no description is imported, named by its merchant or "?".
- A row with no date or no amount cannot be stored. The result says how
  many were left out.
- When the amounts carry no minus signs and a column named for it
  (**Transaction Type**, **Debit/Credit**, **DR/CR**) says debit or credit
  on every row, that column decides which way each row went. Otherwise the
  sign option you picked decides. A Mint row that says neither is left
  out and counted.
- Every amount is shown with a dollar sign and nothing is converted. An
  OFX or QFX file in another currency is imported as it stands, and the
  result says which currency it is in: if your other accounts are in
  dollars, undo it. In a file that mixes currencies, the result says which rows
  are in the other one, so you can correct them.

## The usual fixes

- **Spending imported as income** (or vice versa): the file's amount
  sign didn't match. Roll the batch back and re-import with the other
  sign option — most bank CSVs use negative-for-spending, which is the
  default.
- **Wrong account**: roll back, re-import into the right one.
- **Bulk imports**: the whole-folder flow (analyze → editable plan →
  import) runs in the background — the page follows it file by file and
  you can leave it — and tags each file as its own batch, so one bad file
  rolls back alone.

## Describing imported rows with Plaid

Rows that came from files (or a provider other than Plaid) carry only
what the file said. If a Plaid connection is configured, Settings → Banks & data has **Describe imported history with Plaid**: it sends the
newest undescribed rows (100 at a time) and brings back the merchant,
logo, location and category the way live Plaid rows have them. Plaid
bills this per row, so it never runs on its own — a monthly cap
(default 2,000 rows; set it under the button, 0 turns Enrich off) bounds
it, and the card shows what is left. On an instance that asks you to
confirm your email address, the run waits until it is confirmed, as
connecting a bank does. Only one run at a time; a second
click while one is in progress says so. Nothing about
the rows' amounts, dates or accounts changes.

## Gotchas

- Rollback removes transactions, not the account they landed in.
- Rows a bank feed relies on stay. If a feed found one of this import's
  charges already here, it set its own copy aside and will not send it
  again, so undo keeps that row (the reply says how many). When the feed
  did not note which of its accounts did so (older imports), undo stops
  and asks first; only the owner can choose **Undo anyway** to remove
  those rows too. Until then the import stays listed with them.
- Category overrides you made on imported rows are lost with the rows
  if you roll their batch back — and so are receipts, notes and
  reimbursement pairings added to those rows since the import. The
  confirmation counts them before you agree.
- If a later import covered an overlapping date window on the same
  account, it may have skipped rows as duplicates of this batch. Undo
  cannot bring those back; it warns you, and re-importing the later
  file recovers them.
- Aggregator syncs aren't batches — rollback is for file imports.
  Connected data corrects itself on the next sync.
- Tax documents aren't batches either, so a stored tax document has no
  undo here: remove it from **Stored tax & income documents** on this
  page instead (put back within 30 days; see the Tax documents guide).
