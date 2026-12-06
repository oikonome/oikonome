-- The old owner labels are read by linked group, as a restore reads them
-- (specs/person-attribution.md, "Whose a row is").
--
-- Migrations 241 and 242 turned accounts.owner and
-- transactions.owner_override into people account by account. A restore
-- of an archive written before people does it by linked group
-- (people.from_owner_labels, people.overrides_as_edits): a group is
-- answered from its copies' labels only when they agree (labels that
-- disagree leave it to be asked), stamped as older than any answer a
-- person gives; and a charge's label is read against its group's person,
-- not its own copy's (a "Joint" charge on a copy without a label of its
-- own is Shared; the group person's own name follows the rules). So the
-- same old household read differently after an upgrade and after a
-- restore. This re-reads, the restore's way, what 241 and 242 decided for
-- the accounts of a linked group (account_links, as group_person groups
-- them) and their charges, and nothing else:
--
-- * A group is re-read only while every answer its copies hold is one 241
--   gave. 241 stamped its answers with its own transaction's time, which
--   is its ledger row's applied_at (migrate writes both in one
--   transaction); an answer a person gives is stamped later. A group a
--   person answered since is left as it is.
-- * A charge is re-read only while it holds exactly what 242 gave it
--   from its own copy's answer, no edit where 242 gave none included. A
--   charge a person edited, or sent back to the rules, since holds
--   something else and is left.
--
-- * A group is left as 241 answered it when any copy's label no longer
--   reads as it did then: the person it named was renamed or archived
--   since. A rename or an archive never takes a person's accounts away.
--
-- A re-read group holds no 241 stamp, so running this again changes
-- nothing; a household without labels has no 241 stamp at all. An account
-- in no linked group read the same both ways and is not touched.

WITH t241 AS (
    SELECT applied_at AS at FROM schema_migrations
     WHERE name = '241_a_household_names_the_people_its_money_is_for.sql'
), groups AS (
    -- linked groups whose every answer is 241's, and at least one is
    SELECT l.tenant_id, l.group_id
      FROM account_links l
      JOIN accounts a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
     GROUP BY l.tenant_id, l.group_id
    HAVING bool_or(a.default_member_set_at = (SELECT at FROM t241))
       AND NOT bool_or((a.default_member_id IS NOT NULL
                        OR a.default_member_set_at IS NOT NULL)
                       AND a.default_member_set_at
                           IS DISTINCT FROM (SELECT at FROM t241))
), labelled AS (
    SELECT a.tenant_id, a.id, g.group_id, a.default_member_id AS own,
           a.default_member_set_at AS set_at,
           lower(btrim(left(btrim(regexp_replace(a.owner, '\s+', ' ', 'g')),
                            40))) AS label
      FROM groups g
      JOIN account_links l ON l.tenant_id = g.tenant_id
                          AND l.group_id = g.group_id
      JOIN accounts a ON a.tenant_id = l.tenant_id AND a.id = l.account_id
), unsure AS (
    -- a group where some copy no longer holds what 241 gives its label now
    -- (the label names no live person, or another one than 241 gave, was
    -- blanked or made a word meaning everyone, or 241's person was
    -- archived since) is left as 241 answered it: a rename or an
    -- archive never takes a person's accounts away
    SELECT DISTINCT lb.tenant_id, lb.group_id
      FROM labelled lb
      LEFT JOIN household_members p
             ON p.tenant_id = lb.tenant_id AND p.archived_at IS NULL
            AND lower(regexp_replace(btrim(p.name), '\s+', ' ', 'g'))
                = lb.label
      LEFT JOIN household_members o
             ON o.tenant_id = lb.tenant_id AND o.id = lb.own
     WHERE (o.id IS NOT NULL AND o.archived_at IS NOT NULL)
        OR CASE WHEN COALESCE(lb.label, '') = ''
                THEN lb.own IS NOT NULL OR lb.set_at IS NOT NULL
                WHEN lb.label IN ('joint', 'shared', 'household', 'family',
                                  'both', 'ours')
                THEN lb.own IS NOT NULL OR lb.set_at IS NULL
                ELSE p.id IS NULL OR p.id IS DISTINCT FROM lb.own END
), members AS (
    SELECT lb.* FROM labelled lb
     WHERE NOT EXISTS (SELECT 1 FROM unsure u
                        WHERE u.tenant_id = lb.tenant_id
                          AND u.group_id = lb.group_id)
), said AS (
    -- what each copy's label says: a live person, or Shared for a word
    -- meaning everyone; a label naming no one says nothing
    SELECT mb.tenant_id, mb.id, mb.group_id,
           CASE WHEN mb.label IN ('joint', 'shared', 'household', 'family',
                                  'both', 'ours') THEN NULL
                ELSE p.id END AS member
      FROM members mb
      LEFT JOIN household_members p
             ON p.tenant_id = mb.tenant_id AND p.archived_at IS NULL
            AND lower(regexp_replace(btrim(p.name), '\s+', ' ', 'g'))
                = mb.label
     WHERE mb.label IN ('joint', 'shared', 'household', 'family', 'both',
                        'ours')
        OR p.id IS NOT NULL
), agreed AS (
    -- a group whose labels agree takes their answer; one whose labels
    -- disagree is left to be asked
    SELECT tenant_id, group_id, (array_agg(member))[1] AS member
      FROM said
     GROUP BY tenant_id, group_id
    HAVING count(DISTINCT COALESCE(member::text, '')) = 1
), answers AS (
    SELECT mb.tenant_id, mb.id,
           CASE WHEN s.id IS NOT NULL AND ag.group_id IS NOT NULL
                THEN s.member END AS member,
           CASE WHEN s.id IS NOT NULL AND ag.group_id IS NOT NULL
                THEN '1970-01-01 00:00:00+00'::timestamptz END AS at
      FROM members mb
      LEFT JOIN said s ON s.tenant_id = mb.tenant_id AND s.id = mb.id
      LEFT JOIN agreed ag ON ag.tenant_id = mb.tenant_id
                         AND ag.group_id = mb.group_id
), charges AS (
    SELECT t.tenant_id, t.id, t.people_override AS held, mb.own,
           ag.member AS group_member,
           lower(btrim(left(btrim(regexp_replace(t.owner_override, '\s+',
                                                 ' ', 'g')), 40))) AS label,
           p.id AS named
      FROM transactions t
      JOIN members mb ON mb.tenant_id = t.tenant_id AND mb.id = t.account_id
      LEFT JOIN agreed ag ON ag.tenant_id = mb.tenant_id
                         AND ag.group_id = mb.group_id
      LEFT JOIN household_members p
             ON p.tenant_id = t.tenant_id AND p.archived_at IS NULL
            AND lower(regexp_replace(btrim(p.name), '\s+', ' ', 'g'))
                = lower(btrim(left(btrim(regexp_replace(
                      t.owner_override, '\s+', ' ', 'g')), 40)))
     WHERE t.owner_override IS NOT NULL
), edits AS (
    SELECT c.tenant_id, c.id, c.held,
           -- what 242 gave it, from its own copy's answer
           CASE WHEN c.named IS NOT NULL
                     AND c.named IS DISTINCT FROM c.own
                THEN jsonb_build_array(jsonb_build_object(
                         'member', c.named::text, 'pct', 100))
                WHEN c.named IS NULL
                     AND c.label IN ('joint', 'shared', 'household',
                                     'family', 'both', 'ours')
                     AND c.own IS NOT NULL
                THEN '[{"member": null, "pct": 100}]'::jsonb
           END AS gave,
           -- what the restore gives it, from its group's person
           CASE WHEN c.label IN ('joint', 'shared', 'household', 'family',
                                 'both', 'ours')
                THEN CASE WHEN c.group_member IS NOT NULL
                          THEN '[{"member": null, "pct": 100}]'::jsonb END
                WHEN c.named IS NOT NULL
                     AND c.named IS DISTINCT FROM c.group_member
                THEN jsonb_build_array(jsonb_build_object(
                         'member', c.named::text, 'pct', 100))
           END AS reads
      FROM charges c
), charges_reread AS (
    UPDATE transactions t SET people_override = e.reads
      FROM edits e
     WHERE t.tenant_id = e.tenant_id AND t.id = e.id
       AND e.held IS NOT DISTINCT FROM e.gave
       AND e.gave IS DISTINCT FROM e.reads
       AND t.people_override IS NOT DISTINCT FROM e.gave
    RETURNING t.id
)
UPDATE accounts a SET default_member_id = n.member,
                      default_member_set_at = n.at
  FROM answers n
 WHERE a.tenant_id = n.tenant_id AND a.id = n.id
   AND (a.default_member_set_at = (SELECT at FROM t241)
        OR (a.default_member_id IS NULL AND a.default_member_set_at IS NULL))
   AND (a.default_member_id IS DISTINCT FROM n.member
        OR a.default_member_set_at IS DISTINCT FROM n.at);
