-- Whose each charge and deposit is (specs/person-attribution.md, "Whose a
-- row is").
--
-- person_rules: the household's rules naming people — a merchant's or a
-- category's people, and the kinds later steps add (an Amazon account, a
-- payer). `shares` is a list of {member, pct} whose pcts
-- add to exactly 100; a member of null is Shared.
--
-- transactions.people_override and transaction_splits.people: a person's
-- hand edit of a whole charge or of one split line, in the same shape.
--
-- Whose a row is, is never stored: it is decided from these each time it
-- is read (attribution.shares_for), so nothing can go stale.
--
-- The per-charge owner labels of migration 037 become hand edits here: a
-- charge labelled with a person's name is that person's at 100 %, one
-- labelled with a word meaning everyone is Shared (migration 241 made the
-- people). A label naming the account's own default person, or meaning
-- everyone on an account whose default is Shared, says nothing the rules
-- do not, and stays a label.
--
-- Restore: a restore lands the rules and the hand edits; an archive older
-- than this carries neither, and every row is Shared until the household
-- says otherwise, as here. Mirrored in schema.sql.

CREATE TABLE IF NOT EXISTS person_rules (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    kind       TEXT NOT NULL
        CONSTRAINT person_rules_kind_is_known
            CHECK (kind IN ('merchant', 'category', 'amazon_account',
                            'payer')),
    key        TEXT NOT NULL
        CONSTRAINT person_rules_key_is_bounded
            CHECK (char_length(key) BETWEEN 1 AND 200),
    shares     JSONB NOT NULL
        CONSTRAINT person_rules_shares_is_a_list
            CHECK (jsonb_typeof(shares) = 'array'),
    enabled    BOOLEAN NOT NULL DEFAULT true,
    -- why the app turned a rule off (a merchant folded into one that had a
    -- rule of its own); NULL for a rule a person turned off or never did
    disabled_reason TEXT,
    -- the person has seen why (the Doctor stops naming the rule)
    reason_seen     BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT person_rules_one_per_key UNIQUE (tenant_id, kind, key)
);

ALTER TABLE person_rules ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON person_rules;
CREATE POLICY tenant_isolation ON person_rules
    USING (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid))
    WITH CHECK (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid));
GRANT SELECT, INSERT, UPDATE, DELETE ON person_rules
    TO oikonome_app, oikonome_admin;

ALTER TABLE transactions ADD COLUMN IF NOT EXISTS people_override JSONB;
ALTER TABLE transaction_splits ADD COLUMN IF NOT EXISTS people JSONB;

-- the old per-charge labels as hand edits
UPDATE transactions t
   SET people_override = jsonb_build_array(jsonb_build_object(
           'member', m.id::text, 'pct', 100))
  FROM household_members m
 WHERE t.owner_override IS NOT NULL AND t.people_override IS NULL
   AND m.tenant_id = t.tenant_id AND m.archived_at IS NULL
   -- a label naming the account's own person keeps following the rules
   AND NOT EXISTS (SELECT 1 FROM accounts a
                    WHERE a.tenant_id = t.tenant_id AND a.id = t.account_id
                      AND a.default_member_id = m.id)
   AND lower(regexp_replace(btrim(m.name), '\s+', ' ', 'g'))
       = lower(btrim(left(btrim(regexp_replace(t.owner_override, '\s+', ' ',
                                               'g')), 40)));
UPDATE transactions t
   SET people_override = '[{"member": null, "pct": 100}]'::jsonb
 WHERE t.owner_override IS NOT NULL AND t.people_override IS NULL
   AND lower(btrim(regexp_replace(t.owner_override, '\s+', ' ', 'g')))
       IN ('joint', 'shared', 'household', 'family', 'both', 'ours')
   -- on an account whose default is already Shared it says nothing new
   AND EXISTS (SELECT 1 FROM accounts a
                WHERE a.tenant_id = t.tenant_id AND a.id = t.account_id
                  AND a.default_member_id IS NOT NULL);
