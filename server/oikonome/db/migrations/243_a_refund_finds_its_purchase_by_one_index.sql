-- oikonome: no-transaction
-- A refund finds the purchase it gives back by one index lookup
-- (specs/person-attribution.md, "Whose a row is"): whose a credit is can
-- come from the one purchase on the same account, at the same merchant,
-- for the same amount, dated up to 90 days before it. Every column of
-- that question is in this index, in the order it is asked, so the
-- lookup reads the few rows it names instead of every row of the
-- merchant.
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
               WHERE c.relname = 'transactions_merchant_account_amount'
                 AND NOT i.indisvalid) THEN
        DROP INDEX transactions_merchant_account_amount;
    END IF;
END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS transactions_merchant_account_amount
    ON transactions (tenant_id, merchant_id, account_id, amount, date);
