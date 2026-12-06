-- The people of a household, whom its money is for: household_members
-- (specs/person-attribution.md). Shared is not a row: it is the absence of
-- a person.
--
-- member_roles: which person the tax pages' primary earner and spouse are,
-- as one timeline per role. Each row starts a period: `since` NULL is the
-- period from the start, a date the period from that day on; `member_id`
-- NULL is "no one" from that date (an opening "no one" is no row). A row
-- goes with its person (a person named anywhere is archived, never
-- deleted, so only a person with no history reaches the cascade).
--
-- accounts.default_member_id is the person a charge on the account belongs
-- to when nothing more specific says otherwise (NULL: Shared), and
-- default_member_set_at when that was last answered: NULL on both is an
-- account never answered, a NULL person with a stamp is Shared on purpose.
-- Every writer of the one writes the other.
--
-- The free-text owner labels that came before (accounts.owner and
-- transactions.owner_override, migration 037) become people here: each
-- distinct label, case and runs of spaces folded, is one person, except a
-- label meaning everyone (joint, shared, household, family, both, ours),
-- which means Shared. Each account takes its label's person as its
-- default, and an account whose label means everyone is Shared on
-- purpose: either way it is answered. The old columns stay; nothing new
-- reads them.
--
-- Restore: household_members travels in the export and lands before the
-- accounts that name its people; an archive from before this migration has
-- no people and its accounts' labels are turned into people the same way
-- after the rows land (archive_upgrades). Re-runnable: a label already a
-- person is not added twice. Mirrored in schema.sql.

CREATE TABLE IF NOT EXISTS household_members (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id          UUID NOT NULL DEFAULT gen_random_uuid(),
    name        TEXT NOT NULL
        CONSTRAINT household_members_name_is_bounded
            CHECK (char_length(name) BETWEEN 1 AND 40),
    colour      TEXT NOT NULL DEFAULT '#5b8def'
        CONSTRAINT household_members_colour_is_hex
            CHECK (colour ~ '^#[0-9a-f]{6}$'),
    sort        INTEGER NOT NULL DEFAULT 0,
    archived_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

-- one live person per folded name
CREATE UNIQUE INDEX IF NOT EXISTS household_members_live_name
    ON household_members (tenant_id, lower(regexp_replace(btrim(name), '\s+', ' ', 'g')))
    WHERE archived_at IS NULL;

ALTER TABLE household_members ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON household_members;
CREATE POLICY tenant_isolation ON household_members
    USING (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid))
    WITH CHECK (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid));

GRANT SELECT, INSERT, UPDATE, DELETE ON household_members
    TO oikonome_app, oikonome_admin;

CREATE TABLE IF NOT EXISTS member_roles (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    role       TEXT NOT NULL
        CONSTRAINT member_roles_role_is_known
            CHECK (role IN ('primary', 'spouse')),
    member_id  UUID,
    since      DATE,
    set_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT member_roles_opening_names_someone
        CHECK (since IS NOT NULL OR member_id IS NOT NULL),
    CONSTRAINT member_roles_member_fk FOREIGN KEY (tenant_id, member_id)
        REFERENCES household_members (tenant_id, id) ON DELETE CASCADE,
    CONSTRAINT member_roles_one_start_per_day UNIQUE (tenant_id, role, since)
);
-- one opening period per role (a NULL `since` is never equal to another
-- in the unique constraint above)
CREATE UNIQUE INDEX IF NOT EXISTS member_roles_one_opening
    ON member_roles (tenant_id, role) WHERE since IS NULL;
CREATE INDEX IF NOT EXISTS member_roles_by_member
    ON member_roles (tenant_id, member_id);

ALTER TABLE member_roles ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON member_roles;
CREATE POLICY tenant_isolation ON member_roles
    USING (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid))
    WITH CHECK (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid));

GRANT SELECT, INSERT, UPDATE, DELETE ON member_roles
    TO oikonome_app, oikonome_admin;

ALTER TABLE accounts ADD COLUMN IF NOT EXISTS default_member_id UUID;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS default_member_set_at TIMESTAMPTZ;

-- the labels as people: one per folded label, named by its first spelling
-- in a stable order (one not all in capitals first), coloured round the
-- palette in name order
WITH labels AS (
    SELECT tenant_id, btrim(left(btrim(regexp_replace(owner, '\s+', ' ', 'g')), 40)) AS name
      FROM accounts WHERE owner IS NOT NULL
    UNION ALL
    SELECT tenant_id, btrim(left(btrim(regexp_replace(owner_override, '\s+', ' ', 'g')), 40))
      FROM transactions WHERE owner_override IS NOT NULL
), folded AS (
    -- a spelling in capitals only when no other spelling was used
    SELECT tenant_id, lower(name) AS k,
           (array_agg(name ORDER BY (name = upper(name) AND name <> lower(name)),
                      name))[1] AS name
      FROM labels
     WHERE name <> ''
       AND lower(name) NOT IN ('joint', 'shared', 'household', 'family',
                               'both', 'ours')
     GROUP BY tenant_id, lower(name)
), numbered AS (
    SELECT f.*, row_number() OVER (PARTITION BY f.tenant_id ORDER BY f.k) AS n
      FROM folded f
     WHERE NOT EXISTS (
            SELECT 1 FROM household_members m
             WHERE m.tenant_id = f.tenant_id AND m.archived_at IS NULL
               AND lower(regexp_replace(btrim(m.name), '\s+', ' ', 'g')) = f.k)
)
INSERT INTO household_members (tenant_id, name, colour, sort)
SELECT tenant_id, name,
       (ARRAY['#5b8def', '#e0794a', '#4caf7d', '#b36bd6', '#d6a93a',
              '#3fb6c4', '#d65b7a', '#7a8a99'])[1 + ((n - 1) % 8)::int],
       n::int
  FROM numbered;

-- only an account never answered takes its label (re-runnable: an answer
-- given since, Shared on purpose included, stands)
UPDATE accounts a SET default_member_id = m.id, default_member_set_at = now()
  FROM household_members m
 WHERE a.default_member_id IS NULL AND a.default_member_set_at IS NULL
   AND a.owner IS NOT NULL
   AND m.tenant_id = a.tenant_id AND m.archived_at IS NULL
   AND lower(regexp_replace(btrim(m.name), '\s+', ' ', 'g'))
       = lower(btrim(left(btrim(regexp_replace(a.owner, '\s+', ' ', 'g')), 40)));
-- a label meaning everyone names no person: the account is Shared on
-- purpose
UPDATE accounts SET default_member_set_at = now()
 WHERE default_member_set_at IS NULL AND default_member_id IS NULL
   AND owner IS NOT NULL
   AND lower(btrim(left(btrim(regexp_replace(owner, '\s+', ' ', 'g')), 40)))
       IN ('joint', 'shared', 'household', 'family', 'both', 'ours');
