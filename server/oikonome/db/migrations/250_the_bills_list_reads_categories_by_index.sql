-- oikonome: no-transaction
-- The Bills list reads the ledger's distinct stored categories by one
-- index (specs/person-attribution.md, "Money by person", "A bill with no
-- store"): a category-pool bill names the stored spellings of its category the
-- ledger carries, and a household has a few dozen of them over tens of
-- thousands of rows. The index holds the category a live row is filed
-- under (the person's override, else the feed's), after the household,
-- so the read steps from one category to the next instead of reading
-- every row (web/api_people.py, _STORED_CATEGORIES). It is spelled as a
-- CASE, not COALESCE, and the read spells it the same: under row-level
-- security the planner only uses a comparison as an index bound when it
-- can prove the expression leaks nothing, and it proves that for CASE
-- and IS NULL but not for COALESCE.
--
-- The build is CONCURRENT, and that is why the file is marked
-- no-transaction: an ordinary build holds ACCESS EXCLUSIVE on the ledger
-- for as long as it takes. A build that fails part-way leaves an invalid
-- index under the name, which IF NOT EXISTS would adopt forever, so an
-- invalid one is dropped first and the re-run builds it again.
-- NOT in schema.sql: schema.sql runs on every start, before the
-- migrations, and an index there would be built by it, ordinarily,
-- under that lock; a fresh install gets it here.

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_index i
               JOIN pg_class c ON c.oid = i.indexrelid
               WHERE c.relname = 'transactions_live_category'
                 AND NOT i.indisvalid) THEN
        DROP INDEX transactions_live_category;
    END IF;
END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS transactions_live_category
    ON transactions (tenant_id, (CASE WHEN category_override IS NOT NULL
                                      THEN category_override
                                      ELSE category_primary END))
    WHERE removed = 0;
