-- A W-2 remembers whether a person said whose it is:
-- income_documents.owner_chosen. The self-employment estimate nets a
-- person's W-2 Social Security wages only from a W-2 marked so
-- (selfemploy.owner_w2_wages; specs/w2-wages.md, "Confirmed whose"). An
-- unmarked W-2 under the primary earner may be one an older app filed
-- there without asking, a spouse's included, and netting it could read the
-- estimate low.
--
-- 'spouse' has only ever been written as a person's answer (the upload's
-- whose-is-it question, the stored list's owner change, an archive of
-- either), so every W-2 already under the spouse is marked here. A W-2
-- under the primary earner stays unmarked until a person confirms it; an
-- unassigned one is nobody's yet and is never marked.
--
-- A constant default adds the column without rewriting the table. A build
-- older than this one never names it, so the forms it stores start
-- unmarked: counted for nobody's estimate until confirmed. Re-runnable.
-- Mirrored in schema.sql.

ALTER TABLE income_documents
    ADD COLUMN IF NOT EXISTS owner_chosen BOOLEAN NOT NULL DEFAULT false;

UPDATE income_documents SET owner_chosen = true
 WHERE form = 'W-2' AND owner = 'spouse' AND NOT owner_chosen;
