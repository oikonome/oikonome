-- An Amazon account's answer can start on a day (specs/person-attribution.md,
-- "Amazon accounts and refunds").
--
-- An Amazon account can be named to a person from a start day.
-- person_rules.starts_on:
-- the first day an amazon_account answer holds — a charge matched to an
-- order dated before it is decided as if the account were not named.
-- NULL: every order (every row stored before this). Only an Amazon
-- account's answer has a start day; a store or category rule never does.
--
-- Restore: travels with person_rules; an archive older than this carries
-- no column, and its answers hold for every order, as here. Mirrored in
-- schema.sql.

ALTER TABLE person_rules ADD COLUMN IF NOT EXISTS starts_on DATE;

ALTER TABLE person_rules DROP CONSTRAINT IF EXISTS
    person_rules_only_an_amazon_answer_starts;
ALTER TABLE person_rules ADD CONSTRAINT
    person_rules_only_an_amazon_answer_starts
    CHECK (starts_on IS NULL OR kind = 'amazon_account');
