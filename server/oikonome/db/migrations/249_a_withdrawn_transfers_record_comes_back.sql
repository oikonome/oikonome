-- The record of an owner transfer into the business that was deleted
-- when the bank withdrew the transfer is written back
-- (specs/business-books.md, "A record whose withdrawn transfer left the
-- ledger").
--
-- A contribution recorded with the button on an owner transfer sits on a
-- row of money in. When the bank feed withdraws that row the record is
-- kept: linked to a row off the ledger it counts nothing, and it counts
-- again when the row's re-numbered twin arrives. A contribution of this
-- kind may have been deleted, leaving an activity_log line (kind
-- business, action released, actor "the bank feed") that carries the
-- whole record. This writes back the records those lines hold, where
-- the rule puts them.
--
-- Which lines: a contribution only, and never one carrying the note of a
-- cost paid personally (that record leaves with its cost).
--   * The row it named is still here, in the same household, and is
--     money in: the record is written back LINKED to it when the row is
--     still off the ledger. Not stopped: the linked row says it does not
--     count, and a late twin carries it.
--   * The row is here but back on the ledger, or is gone: the record is
--     written back unlinked and stopped, as 248 writes the others — for a
--     row that is gone, only when it carries the button's own note, the
--     one thing left that says what it recorded.
-- Either way it is unanswered, and written in the household that logged
-- it, when its business is still there and still active: an archived
-- business's books take no new record. Its member is kept only while that
-- member is still one of the business's.
--
-- It moves no capital figure: a record linked to a row off the ledger
-- counts nothing, and a stopped one counts nothing until it is linked
-- again. A stopped one written back beside a matching transfer nobody
-- has recorded — the named row back on the ledger, or its re-numbered
-- twin — pairs with it and the person is asked; it counts once they
-- answer that it is the same money.
--
-- Left out, as in 248: a record whose id is here already (a second
-- run); one the person has recorded again — any
-- record of the same business, kind and amount dated within five days;
-- and here also a row that already carries a record of any business,
-- and all but the latest of the log's own lines for the same money (the
-- same business and amount, dated within five days of each other): the
-- guards above read only the rows already stored, and two such lines
-- would both pass them.
--
-- Every cell is read through pg_input_is_valid: a log line that does not
-- hold a record is skipped, never an error that stops the start.
--
-- No table, column, trigger or grant changes: schema.sql is unchanged.
-- Restore: an archive lands the records it holds and a restore writes
-- none from an archived log (archive_upgrades).
WITH logged AS (
    SELECT l.tenant_id, l.at, l.detail->'movement' AS j
      FROM activity_log l
     WHERE l.kind = 'business' AND l.action = 'released'
       AND l.actor = 'the bank feed'
       AND jsonb_typeof(l.detail->'movement') = 'object'
       AND l.detail->'movement'->>'kind' = 'contribution'
), told AS (
    SELECT tenant_id, at,
           CASE WHEN pg_input_is_valid(j->>'id', 'uuid')
                THEN (j->>'id')::uuid END AS id,
           CASE WHEN pg_input_is_valid(j->>'entity_id', 'uuid')
                THEN (j->>'entity_id')::uuid END AS entity_id,
           CASE WHEN pg_input_is_valid(j->>'amount', 'numeric(14,2)')
                THEN (j->>'amount')::numeric(14,2) END AS amount,
           CASE WHEN pg_input_is_valid(j->>'date', 'date')
                THEN (j->>'date')::date END AS date,
           CASE WHEN pg_input_is_valid(j->>'member_id', 'uuid')
                THEN (j->>'member_id')::uuid END AS member_id,
           NULLIF(j->>'txn_id', '') AS txn_id,
           j->>'form' AS form, j->>'note' AS note
      FROM logged
), placed AS (
    SELECT r.*, t.id AS row_id, t.removed AS row_removed,
           t.amount AS row_amount
      FROM told r
      LEFT JOIN transactions t
        ON t.tenant_id = r.tenant_id AND t.id = r.txn_id
), fit AS (
    SELECT r.*
      FROM placed r
     WHERE r.id IS NOT NULL AND r.entity_id IS NOT NULL
       AND r.date IS NOT NULL AND r.date <> 'infinity'
       AND r.date <> '-infinity'
       AND r.amount > 0 AND r.amount <> 'NaN'::numeric
       AND r.note IS DISTINCT FROM 'capitalized personally-paid expense'
       AND CASE WHEN r.row_id IS NULL
                THEN r.note = 'owner transfer into the business'
                ELSE r.row_amount < 0 END
       AND EXISTS (SELECT 1 FROM business_entity e
                    WHERE e.tenant_id = r.tenant_id AND e.id = r.entity_id
                      AND e.status = 'active')
       AND NOT EXISTS (SELECT 1 FROM equity_movement m
                        WHERE m.tenant_id = r.tenant_id AND m.id = r.id)
       AND NOT EXISTS (SELECT 1 FROM equity_movement m
                        WHERE m.tenant_id = r.tenant_id
                          AND m.entity_id = r.entity_id
                          AND m.kind = 'contribution' AND m.amount = r.amount
                          AND m.date BETWEEN r.date - 5 AND r.date + 5)
       AND NOT EXISTS (SELECT 1 FROM equity_movement m
                        WHERE m.tenant_id = r.tenant_id
                          AND r.row_id IS NOT NULL AND m.txn_id = r.row_id)
)
INSERT INTO equity_movement
    (tenant_id, id, entity_id, kind, amount, date, member_id, txn_id,
     form, note, created_at, stands_alone, stopped_at)
SELECT DISTINCT ON (r.tenant_id, r.id)
       r.tenant_id, r.id, r.entity_id, 'contribution', r.amount, r.date,
       (SELECT em.id FROM entity_membership em
         WHERE em.tenant_id = r.tenant_id AND em.id = r.member_id
           AND em.entity_id = r.entity_id),
       CASE WHEN r.row_removed <> 0 THEN r.row_id END,
       r.form, r.note, r.at, false,
       CASE WHEN r.row_removed <> 0 THEN NULL ELSE r.at END
  FROM fit r
 WHERE NOT EXISTS (SELECT 1 FROM fit o
                    WHERE o.tenant_id = r.tenant_id
                      AND o.entity_id = r.entity_id AND o.id <> r.id
                      AND o.amount = r.amount
                      AND o.date BETWEEN r.date - 5 AND r.date + 5
                      AND (o.at, o.id) > (r.at, r.id))
 ORDER BY r.tenant_id, r.id, r.at DESC
ON CONFLICT DO NOTHING;
