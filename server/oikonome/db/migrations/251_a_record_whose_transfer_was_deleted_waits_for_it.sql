-- A hand record whose transfer was deleted waits for that transfer
-- (specs/business-books.md, "A contribution recorded by hand and the
-- transfer it may be").
--
-- A contribution, draw or distribution typed by hand is taken to be the
-- open owner transfer of its amount nearest its date, and the person is
-- asked. When that transfer is deleted (its account deleted, an import
-- undone, a wallet or a plan unlinked) the record was free to pair again,
-- and could read as a repeat of another transfer of the same amount
-- already recorded with the button: that transfer's record was then left
-- out of capital until the person answered, so a delete moved the figure.
--
-- equity_movement.cover_lost_at keeps the one fact that has to survive:
-- the moment the transfer this record was taken to be was deleted. While
-- it is set the record pairs only with an open transfer (the deleted one
-- coming back, which is asked about), never as a repeat of a recorded
-- one (books.cover_owner_transfers is the one reader). It never changes
-- what counts: the record counts as it did.
--
-- Nullable, no default: the catalog only, no table rewrite. NULL on
-- every row stored before this, which pair as they did.
--
-- Who writes it: the release every hard-deleting writer runs before its
-- delete, under the pairing lock (sync/base.release_fronted_movements).
-- Who clears it: the link being made, in the trigger that already binds
-- the person's answer and the stop to the link. A movement answered
-- "other money" never pairs, so it needs no clearing.
--
-- Grants: no new table; the app role already updates equity_movement.
--
-- Restore: an archive from before this carries no column and its records
-- land NULL, pairing as they did there.
--
-- Mirrored in schema.sql, which also adds the column ahead of the
-- migrations: the trigger below writes it from the first start.

ALTER TABLE equity_movement ADD COLUMN IF NOT EXISTS cover_lost_at TIMESTAMPTZ;

CREATE OR REPLACE FUNCTION equity_movement_answer_follows_link()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.txn_id IS NOT NULL AND NEW.txn_id IS NULL THEN
        NEW.stands_alone := false;
    END IF;
    IF NEW.txn_id IS NOT NULL THEN
        NEW.stopped_at := NULL;
        NEW.cover_lost_at := NULL;
    END IF;
    RETURN NEW;
END $$;
