-- oikonome: no-transaction
-- The people, sessions and devices of one household are found by index.
-- Many reads ask for a household's users (its owner, who its mail goes
-- to, its members), and erasing a household follows the foreign key from
-- it to each of these tables. None had an index on tenant_id, so every
-- one of those read the whole table, and on an instance with many
-- households the work grew with all of them.
--
-- The builds are CONCURRENT, and that is why the file is marked
-- no-transaction: an ordinary build blocks sign-ins for as long as it
-- takes. A build that fails part-way leaves an invalid index under the
-- name, which IF NOT EXISTS would adopt forever, so an invalid one is
-- dropped first and the re-run builds it again.
-- NOT in schema.sql: schema.sql runs on every start, before the
-- migrations, and an index there would be built by it, ordinarily,
-- under that lock; a fresh install gets them here.

DO $$ DECLARE r RECORD; BEGIN
    FOR r IN SELECT c.oid::regclass AS name FROM pg_index i
               JOIN pg_class c ON c.oid = i.indexrelid
              WHERE c.relname IN ('idx_users_tenant', 'idx_sessions_tenant',
                                  'idx_device_tokens_tenant',
                                  'idx_widget_tokens_tenant')
                AND NOT i.indisvalid LOOP
        EXECUTE format('DROP INDEX %s', r.name);
    END LOOP;
END $$;

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_users_tenant
    ON users (tenant_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_sessions_tenant
    ON sessions (tenant_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_device_tokens_tenant
    ON device_tokens (tenant_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_widget_tokens_tenant
    ON widget_tokens (tenant_id);
