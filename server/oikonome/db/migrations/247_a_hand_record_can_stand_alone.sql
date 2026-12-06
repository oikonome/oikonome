-- A movement recorded by hand can stand alone (specs/business-books.md,
-- "A contribution recorded by hand and the transfer it may be").
--
-- equity_movement.stands_alone: the person answered the question about
-- this contribution, draw or distribution recorded by hand. With no
-- transaction linked: it is other money than any owner transfer, so it
-- is never taken to be one. Linked: it is the record of that transfer,
-- and nothing recorded later re-opens the pair. false on every row
-- stored before this: no one had answered.
--
-- A constant default: no table rewrite, and nothing reads the column
-- through an index (the pairing reads one business's unlinked movements,
-- which idx_equity_entity finds).
--
-- The answer is bound to what it was answered about. Linked, it is the
-- record of THAT transfer; when the link empties (the transfer deleted,
-- which the foreign key's SET NULL does, or any writer clearing it) the
-- answer goes with it, and the movement is asked about again like any
-- record typed by hand. A trigger rather than a clear in each writer:
-- the foreign key's own action is a writer no code of ours runs. A
-- movement never linked keeps its answer ("other money than any owner
-- transfer" is about no one transfer).
--
-- Restore: travels with equity_movement; an archive older than this
-- carries no column, and its movements land as false, as here. A linked
-- movement whose transaction the destination lacks lands unlinked and
-- unanswered (the lander's own rule: an INSERT, which this trigger never
-- sees). Mirrored in schema.sql.

ALTER TABLE equity_movement
    ADD COLUMN IF NOT EXISTS stands_alone BOOLEAN NOT NULL DEFAULT false;

CREATE OR REPLACE FUNCTION equity_movement_answer_follows_link()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.txn_id IS NOT NULL AND NEW.txn_id IS NULL THEN
        NEW.stands_alone := false;
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS equity_movement_answer_follows_link ON equity_movement;
CREATE TRIGGER equity_movement_answer_follows_link
    BEFORE UPDATE ON equity_movement
    FOR EACH ROW EXECUTE FUNCTION equity_movement_answer_follows_link();
