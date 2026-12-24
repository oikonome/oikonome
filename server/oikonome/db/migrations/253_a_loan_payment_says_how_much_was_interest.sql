-- How much of a business's loan payment was interest
-- (specs/business-books.md, "A loan payment: only the interest is a
-- cost").
--
-- Only the interest of a loan payment is a business cost, and nothing the
-- app is sent says how a payment splits. The owner reads it off the
-- lender's statement and enters it for the payment. NULL is "not said":
-- the whole payment then counts, and every figure that holds it says so.
-- 0 is an answer: the payment was all principal.
--
-- Nullable, no default: the catalog only, no table rewrite (the check
-- reads the few classified rows once). NULL on every row stored before
-- this, which count as they did. Re-runnable.
--
-- Restore: an archive from before this carries no column and its rows
-- land NULL. Mirrored in schema.sql.

ALTER TABLE business_txn_class
    ADD COLUMN IF NOT EXISTS interest_amount NUMERIC(14,2)
        CONSTRAINT business_txn_class_interest_not_negative
        CHECK (interest_amount >= 0);
