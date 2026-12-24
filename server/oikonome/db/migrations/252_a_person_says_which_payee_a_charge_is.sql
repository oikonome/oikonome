-- A person's answer about which payee a charge belongs to
-- (specs/payee-answers.md).
--
-- A settled charge can be filed under a payee it was not paid to, with
-- nothing in the ledger able to prove which side is right. The app asks,
-- and the answer is one row here, keyed by the charge.
--
-- verdict: 'other' (it is the offered payee) or 'bank' (the bank is
-- right). payee_key: the identity key that was offered, a string and
-- never a merchant id, kept for both verdicts. bank_line and feed_name:
-- the two strings the charge carried when it was answered; the answer
-- holds only while the row still carries both. rule: which rule asked.
-- Who answered is in the household's activity log, not here.
--
-- The foreign key is what carries an answer when a charge's id is
-- rewritten, and what removes it when the charge is deleted outright.
--
-- Additive: one new table, nothing rewritten, no index beyond the key.
-- Restore: an archive from before this carries no file and restores as it
-- did. Mirrored in schema.sql.

CREATE TABLE IF NOT EXISTS payee_answers (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    txn_id      TEXT NOT NULL,
    verdict     TEXT NOT NULL
        CONSTRAINT payee_answers_verdict_is_known
            CHECK (verdict IN ('other', 'bank')),
    payee_key   TEXT NOT NULL
        CONSTRAINT payee_answers_key_is_bounded
            CHECK (char_length(payee_key) BETWEEN 1 AND 600),
    bank_line   TEXT,
    feed_name   TEXT,
    rule        TEXT NOT NULL
        CONSTRAINT payee_answers_rule_is_known
            CHECK (rule IN ('hold', 'repeat')),
    answered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, txn_id),
    CONSTRAINT payee_answers_txn_fk FOREIGN KEY (tenant_id, txn_id)
        REFERENCES transactions (tenant_id, id) ON DELETE CASCADE
);

ALTER TABLE payee_answers ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON payee_answers;
CREATE POLICY tenant_isolation ON payee_answers
    USING (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid))
    WITH CHECK (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid));
GRANT SELECT, INSERT, UPDATE, DELETE ON payee_answers
    TO oikonome_app, oikonome_admin;
