-- Who used a card (specs/person-attribution.md, "Card users").
--
-- A bank can say which cardholder made a charge on a shared card. The
-- name it sends is never stored: the sync keeps only a token, an HMAC of
-- the folded name under the household's own secret (txn_id_keys, which
-- never travels), and a person names each token once per card.
--
-- transactions.card_user: the token of the cardholder who made the charge,
-- NULL when the feed said nobody (every feed but Plaid, and every row
-- stored before this).
--
-- card_users: one row per (account, token) the feed has shown. member_id
-- and named_at are one answer, as an account's person is: a person (both
-- set), Shared on purpose (named_at alone) or not named yet (neither).
-- A card user's letter (A, B, ...) is never stored: every reader letters
-- a card's users in the order first seen, so two syncs seeing one token at
-- once have nothing to race over.
--
-- Restore: both travel; an archive older than this carries neither, and
-- its rows have no card user, as here. Mirrored in schema.sql.

ALTER TABLE transactions ADD COLUMN IF NOT EXISTS card_user TEXT;

CREATE TABLE IF NOT EXISTS card_users (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    account_id TEXT NOT NULL,
    token      TEXT NOT NULL
        CONSTRAINT card_users_token_is_bounded
            CHECK (char_length(token) BETWEEN 1 AND 64),
    member_id  UUID,
    named_at   TIMESTAMPTZ,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, account_id, token),
    CONSTRAINT card_users_a_person_is_an_answer
        CHECK (member_id IS NULL OR named_at IS NOT NULL),
    CONSTRAINT card_users_account_fk FOREIGN KEY (tenant_id, account_id)
        REFERENCES accounts (tenant_id, id) ON DELETE CASCADE,
    CONSTRAINT card_users_member_fk FOREIGN KEY (tenant_id, member_id)
        REFERENCES household_members (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS card_users_by_member
    ON card_users (tenant_id, member_id) WHERE member_id IS NOT NULL;

ALTER TABLE card_users ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON card_users;
CREATE POLICY tenant_isolation ON card_users
    USING (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid))
    WITH CHECK (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid));
GRANT SELECT, INSERT, UPDATE, DELETE ON card_users
    TO oikonome_app, oikonome_admin;
