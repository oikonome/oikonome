-- A stopped record is kept, stopped (specs/business-books.md, "A record
-- whose withdrawn transfer left the ledger").
--
-- A contribution, draw or distribution linked to a transfer the bank
-- withdrew does not count in capital: the linked row says so, live. When
-- that row is then deleted for good (its account deleted, an import
-- undone, a wallet unlinked) the foreign key empties the link, and with it
-- went the only evidence that the money never moved: the record counted
-- again. Deleting the record instead destroys what the person typed.
--
-- equity_movement.stopped_at keeps the one fact that has to survive: this
-- record lost its link while its row was off the ledger. NULL on every
-- other row, and on every row stored before this. A stopped record counts
-- nothing until it is paired with an owner transfer and the person is
-- asked (equity.counted_movements is the one reader that decides).
--
-- Nullable, no default: the catalog only, no table rewrite.
--
-- Who writes it: one trigger on transactions, BEFORE DELETE, for a row
-- that is off the ledger. It empties the link and stamps the record in one
-- UPDATE, before the foreign key's own action runs (inside that action the
-- deleted row is already invisible, so nothing there could read whether it
-- had been removed). A trigger and not a line in each caller, because the
-- foreign key and every cascade from an account or a connection are
-- writers no code of ours runs. It names the household as well as the
-- transaction: a transaction id is unique only inside a household, and a
-- cascade runs as the table's owner, where row security does not narrow
-- the UPDATE. The WHEN clause keeps it off the live rows that make up
-- nearly all of any delete.
--
-- Who clears it: the link being made again, in the trigger that already
-- binds the person's answer to the link. A CHECK holds the shape (stopped
-- means unlinked) against any writer.
--
-- Grants: no new table. The app role already updates equity_movement, and
-- a trigger function is run by whoever runs the statement.
--
-- Restore: travels with equity_movement; an archive from before this
-- carries no column and its records land NULL, as they read there. A
-- record whose link lands is never stopped.
--
-- Mirrored in schema.sql, which also adds the column ahead of the
-- migrations: its triggers fire from the first start.

ALTER TABLE equity_movement ADD COLUMN IF NOT EXISTS stopped_at TIMESTAMPTZ;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'equity_movement_stopped_is_unlinked'
                      AND conrelid = 'equity_movement'::regclass) THEN
        -- added unchecked, then checked: the check reads a small table
        -- under a lock that lets readers and writers through
        ALTER TABLE equity_movement
            ADD CONSTRAINT equity_movement_stopped_is_unlinked
            CHECK (stopped_at IS NULL OR txn_id IS NULL) NOT VALID;
        ALTER TABLE equity_movement
            VALIDATE CONSTRAINT equity_movement_stopped_is_unlinked;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION equity_movement_answer_follows_link()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.txn_id IS NOT NULL AND NEW.txn_id IS NULL THEN
        NEW.stands_alone := false;
    END IF;
    IF NEW.txn_id IS NOT NULL THEN
        NEW.stopped_at := NULL;
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION transactions_stop_their_records()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE equity_movement
       SET txn_id = NULL, stopped_at = now()
     WHERE tenant_id = OLD.tenant_id AND txn_id = OLD.id;
    RETURN OLD;
END $$;

CREATE OR REPLACE TRIGGER transactions_stop_their_records
    BEFORE DELETE ON transactions
    FOR EACH ROW WHEN (OLD.removed <> 0)
    EXECUTE FUNCTION transactions_stop_their_records();

-- An owner's record that the activity log holds as released with a
-- deleted row is written back, stopped. A "released" line by one of the
-- four writers that hard-delete rows carries the whole record; under the
-- rule above such a record is kept, so the ones the log holds are put
-- where the rule puts them. Written back: a draw or a distribution, a
-- contribution the person had confirmed as its transfer's record, and a
-- contribution recorded with the button on an owner transfer. The record
-- of a cost paid personally is not: it leaves with its cost.
--
-- Each is written unlinked, unanswered and stopped at the moment the log
-- line was written, in the household that logged it, when its business is still
-- there. The log cannot say whether the deleted row was live or
-- withdrawn, so none is counted on its word: a stopped record counts
-- nothing until its transfer returns and the person answers, which is why
-- this can never move a capital figure by itself. Left out: a record whose
-- id is here already (a second run), and one the person has typed
-- again — any record of the same business, kind and amount dated within
-- five days.
--
-- Every cell is read through pg_input_is_valid: a log line that does not
-- hold a record is skipped, never an error that stops the start.
WITH logged AS (
    SELECT l.tenant_id, l.at, l.detail->'movement' AS j
      FROM activity_log l
     WHERE l.kind = 'business' AND l.action = 'released'
       AND l.actor IN ('a deleted account', 'an undone import',
                       'an unlinked wallet', 'an unlinked plan')
       AND jsonb_typeof(l.detail->'movement') = 'object'
), told AS (
    SELECT tenant_id, at,
           CASE WHEN pg_input_is_valid(j->>'id', 'uuid')
                THEN (j->>'id')::uuid END AS id,
           CASE WHEN pg_input_is_valid(j->>'entity_id', 'uuid')
                THEN (j->>'entity_id')::uuid END AS entity_id,
           j->>'kind' AS kind,
           CASE WHEN pg_input_is_valid(j->>'amount', 'numeric(14,2)')
                THEN (j->>'amount')::numeric(14,2) END AS amount,
           CASE WHEN pg_input_is_valid(j->>'date', 'date')
                THEN (j->>'date')::date END AS date,
           CASE WHEN pg_input_is_valid(j->>'member_id', 'uuid')
                THEN (j->>'member_id')::uuid END AS member_id,
           j->>'form' AS form, j->>'note' AS note,
           COALESCE(j->>'stands_alone', '') = 'true' AS answered
      FROM logged
)
INSERT INTO equity_movement
    (tenant_id, id, entity_id, kind, amount, date, member_id, txn_id,
     form, note, created_at, stands_alone, stopped_at)
SELECT DISTINCT ON (r.tenant_id, r.id)
       r.tenant_id, r.id, r.entity_id, r.kind, r.amount, r.date,
       r.member_id, NULL, r.form, r.note, r.at, false, r.at
  FROM told r
 WHERE r.id IS NOT NULL AND r.entity_id IS NOT NULL
   AND r.date IS NOT NULL AND r.date <> 'infinity' AND r.date <> '-infinity'
   AND r.amount > 0 AND r.amount <> 'NaN'::numeric
   AND (r.kind IN ('draw', 'distribution')
        OR (r.kind = 'contribution'
            AND (r.answered
                 OR r.note = 'owner transfer into the business')))
   AND EXISTS (SELECT 1 FROM business_entity e
                WHERE e.tenant_id = r.tenant_id AND e.id = r.entity_id)
   AND NOT EXISTS (SELECT 1 FROM equity_movement m
                    WHERE m.tenant_id = r.tenant_id AND m.id = r.id)
   AND NOT EXISTS (SELECT 1 FROM equity_movement m
                    WHERE m.tenant_id = r.tenant_id
                      AND m.entity_id = r.entity_id
                      AND m.kind = r.kind AND m.amount = r.amount
                      AND m.date BETWEEN r.date - 5 AND r.date + 5)
 ORDER BY r.tenant_id, r.id, r.at DESC
ON CONFLICT DO NOTHING;
