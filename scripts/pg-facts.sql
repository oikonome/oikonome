-- What a database is made of, one fact a line: kind, name, details, with
-- tabs between them. scripts/pg-major-migrate.sh runs it in every database
-- of the old server and of the new one, and swaps the new cluster in only
-- when both lists are the same. Exact row counts alone are not enough: a
-- load that is cut after the rows has them all, and no row-level security,
-- so one household could read another's.
--
-- Everything here must read the same on any two majors after a dump and a
-- load. So: names, never numbers of columns (a dump closes the gaps dropped
-- columns leave); no definitions as the server prints them, whose wording
-- changes (only that there is one); no privilege an older major doesn't
-- know; no NOT NULL constraints, which newer majors list by name; no
-- invalid indexes, which a dump leaves out. One statement, read-only.
with
-- what an extension brought is made by CREATE EXTENSION, at its version, and
-- the constructors of a range type come with the type, not from the dump
ext as materialized (
  select classid, objid from pg_depend
   where deptype = 'e' or (deptype = 'i' and classid = 'pg_proc'::regclass)
),
sch as materialized (
  select oid, nspname, nspowner, nspacl from pg_namespace n
   where nspname !~ '^pg_' and nspname <> 'information_schema'
     and not exists (select from ext where classid = 'pg_namespace'::regclass and objid = n.oid)
),
rel as materialized (
  select c.oid, c.relkind, c.relowner, c.relacl, c.reloptions, c.relpersistence,
         c.relrowsecurity, c.relforcerowsecurity, c.relispopulated, c.relname, s.nspname,
         c.reltype, format('%I.%I', s.nspname, c.relname) as name
    from pg_class c join sch s on s.oid = c.relnamespace
   where not exists (select from ext where classid = 'pg_class'::regclass and objid = c.oid)
),
fun as materialized (
  select p.*, format('%I.%I(%s)', s.nspname, p.proname,
                     (select string_agg(format_type(t, null), ',' order by i)
                        from unnest(p.proargtypes) with ordinality a(t, i))) as name
    from pg_proc p join sch s on s.oid = p.pronamespace
   where not exists (select from ext where classid = 'pg_proc'::regclass and objid = p.oid)
),
typ as materialized (
  select t.*, format('%I.%I', s.nspname, t.typname) as name
    from pg_type t join sch s on s.oid = t.typnamespace
   where t.typtype in ('e', 'd', 'r', 'b') and t.typcategory <> 'A'
     and not exists (select from ext where classid = 'pg_type'::regclass and objid = t.oid)
),
-- every access list, with the default written out where none was set
acl as (
  select 'grant on ' || case relkind when 'S' then 'sequence ' else 'relation ' end || name as name,
         coalesce(relacl, acldefault(case relkind when 'S' then 's' else 'r' end::"char", relowner)) as acl
    from rel where relkind in ('r', 'p', 'v', 'm', 'f', 'S')
  union all
  select 'grant on column ' || r.name || '.' || quote_ident(a.attname), a.attacl
    from rel r join pg_attribute a on a.attrelid = r.oid where a.attacl is not null and not a.attisdropped
  union all
  select 'grant on function ' || name, coalesce(proacl, acldefault('f', proowner)) from fun
  union all
  select 'grant on type ' || name, coalesce(typacl, acldefault('T', typowner)) from typ
  union all
  select 'grant on database', coalesce(datacl, acldefault('d', datdba))
    from pg_database where datname = current_database()
  union all
  select 'grant on large object ' || oid, coalesce(lomacl, acldefault('L', lomowner))
    from pg_largeobject_metadata
  union all
  select format('default grant by %s in %s on %s', pg_get_userbyid(defaclrole),
                coalesce((select nspname from sch where oid = defaclnamespace), '*'), defaclobjtype), defaclacl
    from pg_default_acl
  union all
  -- majors differ in who may create in "public" from the start, so there
  -- only what the owner of the database added counts
  select 'grant on schema ' || quote_ident(nspname),
         case when nspname <> 'public' then coalesce(nspacl, acldefault('n', nspowner))
              else (select array_agg(makeaclitem(x.grantee, x.grantor, x.privilege_type, x.is_grantable))
                      from aclexplode(nspacl) x where x.grantee not in (0, nspowner)) end
    from sch
),
fact(kind, name, detail) as (
  select case relkind when 'r' then 'table' when 'p' then 'partitioned table' when 'v' then 'view'
                      when 'm' then 'materialized view' when 'S' then 'sequence' when 'f' then 'foreign table'
                      when 'c' then 'composite type' end,
         name, concat_ws(' ', 'owner=' || pg_get_userbyid(relowner), 'persistence=' || relpersistence::text,
                         'populated=' || relispopulated, array_to_string(reloptions, ' '))
    from rel where relkind in ('r', 'p', 'v', 'm', 'S', 'f', 'c')
  union all
  select 'row security', name, concat_ws(' ', 'on=' || relrowsecurity, 'forced=' || relforcerowsecurity)
    from rel where relkind in ('r', 'p')
  union all
  select 'policy', r.name || '.' || quote_ident(p.polname),
         concat_ws(' ', 'for=' || p.polcmd::text, 'permissive=' || p.polpermissive,
                   'using=' || (p.polqual is not null), 'check=' || (p.polwithcheck is not null),
                   'to=' || (select string_agg(case x when 0 then 'public' else pg_get_userbyid(x) end, ','
                                               order by 1) from (select distinct unnest(p.polroles)) y(x)))
    from pg_policy p join rel r on r.oid = p.polrelid
  union all
  select 'column', r.name || '.' || quote_ident(a.attname),
         concat_ws(' ', format_type(a.atttypid, a.atttypmod), 'notnull=' || a.attnotnull,
                   'default=' || a.atthasdef, 'identity=' || a.attidentity::text, 'generated=' || a.attgenerated::text)
    from rel r join pg_attribute a on a.attrelid = r.oid
   where r.relkind in ('r', 'p', 'v', 'm', 'f', 'c') and a.attnum > 0 and not a.attisdropped
  union all
  select 'constraint', coalesce(r.name, t.name) || '.' || quote_ident(k.conname),
         concat_ws(' ', 'type=' || k.contype::text, 'valid=' || k.convalidated, 'deferrable=' || k.condeferrable,
                   'deferred=' || k.condeferred,
                   'on=' || (select string_agg(a.attname, ',' order by o.i)
                               from unnest(k.conkey) with ordinality o(n, i)
                               join pg_attribute a on a.attrelid = k.conrelid and a.attnum = o.n),
                   case when k.contype = 'f' then
                     'to=' || k.confrelid::regclass || '('
                     || (select string_agg(a.attname, ',' order by o.i)
                           from unnest(k.confkey) with ordinality o(n, i)
                           join pg_attribute a on a.attrelid = k.confrelid and a.attnum = o.n)
                     || ') update=' || k.confupdtype::text || ' delete=' || k.confdeltype::text end)
    from pg_constraint k
    left join rel r on r.oid = k.conrelid
    left join typ t on t.oid = k.contypid
   where k.contype in ('c', 'f', 'p', 'u', 'x') and (r.oid is not null or t.oid is not null)
  union all
  select 'index', i.name,
         concat_ws(' ', 'table=' || r.name, 'unique=' || x.indisunique, 'primary=' || x.indisprimary,
                   'columns=' || x.indnkeyatts || '/' || x.indnatts, 'method=' || m.amname,
                   'expression=' || (x.indexprs is not null), 'partial=' || (x.indpred is not null))
    from pg_index x join rel i on i.oid = x.indexrelid join rel r on r.oid = x.indrelid
    join pg_class c on c.oid = i.oid join pg_am m on m.oid = c.relam
   where x.indisvalid
  union all
  select 'function', f.name,
         concat_ws(' ', 'owner=' || pg_get_userbyid(f.proowner), 'kind=' || f.prokind::text, 'language=' || l.lanname,
                   'returns=' || format_type(f.prorettype, null), 'definer=' || f.prosecdef,
                   'volatile=' || f.provolatile::text, 'strict=' || f.proisstrict, 'leakproof=' || f.proleakproof,
                   'body=' || md5(coalesce(f.prosrc, '')), 'settings=' || array_to_string(f.proconfig, ','))
    from fun f join pg_language l on l.oid = f.prolang
  union all
  select 'trigger', r.name || '.' || quote_ident(t.tgname),
         concat_ws(' ', 'enabled=' || t.tgenabled::text, 'type=' || t.tgtype, 'calls=' || t.tgfoid::regproc)
    from pg_trigger t join rel r on r.oid = t.tgrelid where not t.tgisinternal
  union all
  select 'rule', r.name || '.' || quote_ident(w.rulename), 'type=' || w.ev_type::text || ' enabled=' || w.ev_enabled::text
    from pg_rewrite w join rel r on r.oid = w.ev_class where w.rulename <> '_RETURN'
  union all
  select 'event trigger', evtname, concat_ws(' ', evtevent, 'enabled=' || evtenabled::text, 'calls=' || evtfoid::regproc)
    from pg_event_trigger e
   where not exists (select from ext where classid = 'pg_event_trigger'::regclass and objid = e.oid)
  union all
  select 'type', name,
         concat_ws(' ', 'kind=' || typtype::text, 'owner=' || pg_get_userbyid(typowner), 'notnull=' || typnotnull,
                   'base=' || format_type(nullif(typbasetype, 0), typtypmod),
                   'values=' || (select string_agg(quote_literal(enumlabel), ',' order by enumsortorder)
                                   from pg_enum where enumtypid = typ.oid))
    from typ
  union all
  select 'extension', extname, 'schema=' || extnamespace::regnamespace from pg_extension
  union all
  select 'statistics', format('%I.%I', s.nspname, x.stxname), 'table=' || x.stxrelid::regclass
    from pg_statistic_ext x join sch s on s.oid = x.stxnamespace
  union all
  select 'publication', pubname, 'all=' || puballtables from pg_publication
  union all
  select 'schema', nspname, case when nspname <> 'public' then 'owner=' || pg_get_userbyid(nspowner) end from sch
  union all
  -- a sequence that starts again hands out numbers that are taken
  select 'sequence value', name,
         (xpath('/row/v/text()', query_to_xml(format(
           'select last_value || '' called='' || is_called as v from %s', name), false, true, '')))[1]::text
    from rel where relkind = 'S'
  union all
  -- (query_to_xml is the one built-in that runs a generated count(*) for
  -- each table; the counts are exact, unlike the planner's)
  select 'rows', name,
         (xpath('/row/c/text()', query_to_xml(format(
           'select count(*) as c from only %s', name), false, true, '')))[1]::text
    from rel where relkind = 'r'
  union all
  select 'large object', m.oid::text,
         concat_ws(' ', 'owner=' || pg_get_userbyid(m.lomowner),
                   'bytes=' || (select coalesce(sum(length(data)), 0) from pg_largeobject where loid = m.oid))
    from pg_largeobject_metadata m
  union all
  select a.name, case x.grantee when 0 then 'public' else pg_get_userbyid(x.grantee) end,
         string_agg(distinct x.privilege_type || case when x.is_grantable then '*' else '' end, ','
                    order by x.privilege_type || case when x.is_grantable then '*' else '' end)
    from acl a, lateral aclexplode(a.acl) x
   where x.privilege_type in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER',
                              'USAGE', 'CREATE', 'CONNECT', 'TEMPORARY', 'EXECUTE')
   group by 1, 2
  union all
  select 'database', datname,
         concat_ws(' ', 'owner=' || pg_get_userbyid(datdba), 'encoding=' || pg_encoding_to_char(encoding),
                   'collate=' || datcollate, 'ctype=' || datctype, 'limit=' || datconnlimit)
    from pg_database where datname = current_database()
  union all
  select 'setting', concat_ws(' ', 'role', pg_get_userbyid(nullif(setrole, 0)), 'database', d.datname),
         array_to_string(array(select unnest(setconfig) order by 1), ' ')
    from pg_db_role_setting s left join pg_database d on d.oid = s.setdatabase
   where d.datname = current_database() or (setdatabase = 0 and current_database() = 'postgres')
  union all
  -- the roles belong to the whole server, so one database lists them
  select 'role', rolname,
         concat_ws(' ', 'super=' || rolsuper, 'inherit=' || rolinherit, 'createrole=' || rolcreaterole,
                   'createdb=' || rolcreatedb, 'login=' || rolcanlogin, 'replication=' || rolreplication,
                   'bypassrls=' || rolbypassrls, 'limit=' || rolconnlimit, 'until=' || case when isfinite(rolvaliduntil)
                     then to_char(rolvaliduntil at time zone 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') else 'infinity' end)
    from pg_authid where rolname !~ '^pg_' and current_database() = 'postgres'
  union all
  select 'password', rolname, md5(coalesce(rolpassword, ''))
    from pg_authid where rolname !~ '^pg_' and current_database() = 'postgres'
  union all
  select 'membership', pg_get_userbyid(member) || ' in ' || pg_get_userbyid(roleid), 'admin=' || bool_or(admin_option)
    from pg_auth_members
   where pg_get_userbyid(member) !~ '^pg_' and current_database() = 'postgres' group by member, roleid
)
select replace(replace(replace(kind || E'\t' || current_database() || ': ' || name || E'\t'
                               || coalesce(detail, ''), E'\\', E'\\\\'), E'\n', E'\\n'), E'\r', E'\\r')
  from fact order by 1
