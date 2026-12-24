-- A stored W-2 keeps no SSN and no EIN among its boxes
-- (specs/tax-documents.md, "Stored documents and what each one wrote").
--
-- Box a of a W-2 is the employee's whole Social Security number and box b
-- the employer's EIN. Neither belongs beside the wages, in the store or in
-- an export: the reader keeps only the money boxes. This makes the same
-- cut in rows already stored, in the documents and in the forms a removed
-- upload still holds for its put-back.
--
-- The keys taken out are named, not the ones kept: older builds stored a
-- box under other names ("box1"), and those figures stay. A key is read
-- with everything but letters and digits dropped, so box 12a is not box a.
-- The rule is taxdocs.w2_without_ids, spelled in SQL.
--
-- Data only, on two tables of a few rows per household; only rows holding
-- such a key are written, so a second run writes nothing. An older build
-- beside this one reads the rows unchanged. A restore makes the same cut
-- (sync/archive_upgrades).

UPDATE income_documents d
   SET amounts = (
        SELECT COALESCE(jsonb_object_agg(e.key, e.value), '{}'::jsonb)
          FROM jsonb_each(d.amounts) e
         WHERE regexp_replace(lower(e.key), '[^a-z0-9]', '', 'g') !~
               '^(box)?[ab]$|ssn|ein$|tin$|socialsecurityn|identificationn|employerid|taxid')
 WHERE d.form = 'W-2'
   AND CASE WHEN jsonb_typeof(d.amounts) = 'object' THEN EXISTS (
        SELECT 1 FROM jsonb_object_keys(d.amounts) k
         WHERE regexp_replace(lower(k), '[^a-z0-9]', '', 'g') ~
               '^(box)?[ab]$|ssn|ein$|tin$|socialsecurityn|identificationn|employerid|taxid')
       ELSE false END;

UPDATE income_uploads u
   SET held_documents = (
        SELECT jsonb_agg(
                 CASE WHEN h.form ->> 'form' = 'W-2'
                       AND jsonb_typeof(h.form -> 'amounts') = 'object'
                 THEN jsonb_set(h.form, '{amounts}', (
                        SELECT COALESCE(jsonb_object_agg(e.key, e.value),
                                        '{}'::jsonb)
                          FROM jsonb_each(h.form -> 'amounts') e
                         WHERE regexp_replace(lower(e.key),
                                              '[^a-z0-9]', '', 'g') !~
               '^(box)?[ab]$|ssn|ein$|tin$|socialsecurityn|identificationn|employerid|taxid'))
                 ELSE h.form END ORDER BY h.n)
          FROM jsonb_array_elements(u.held_documents)
               WITH ORDINALITY AS h(form, n))
 WHERE CASE WHEN jsonb_typeof(u.held_documents) = 'array' THEN EXISTS (
        SELECT 1
          FROM jsonb_array_elements(u.held_documents) f,
               LATERAL jsonb_object_keys(
                   CASE WHEN f ->> 'form' = 'W-2'
                         AND jsonb_typeof(f -> 'amounts') = 'object'
                        THEN f -> 'amounts' ELSE '{}'::jsonb END) k
         WHERE regexp_replace(lower(k), '[^a-z0-9]', '', 'g') ~
               '^(box)?[ab]$|ssn|ein$|tin$|socialsecurityn|identificationn|employerid|taxid')
       ELSE false END;
