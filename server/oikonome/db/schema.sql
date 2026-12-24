-- oikonome schema v1 — Postgres 16+, row-level tenancy.
--
-- TENANCY RULES (load-bearing; see DEVELOPMENT.md → Multi-tenancy):
--   * every domain table: tenant_id UUID NOT NULL
--       DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid
--     so ported engine INSERTs need no tenant_id changes — the ambient
--     session setting fills it.
--   * composite PKs (tenant_id, id); composite FKs.
--   * RLS enabled on every domain table; the app connects as the
--     NON-superuser role `oikonome_app` (created by migrate.py), so RLS is
--     always enforced. Policies read app.tenant_id; unset ⇒ zero rows.
--   * amount sign follows Plaid everywhere: POSITIVE = money out.

-- ---------- control tables (no RLS; only admin code touches them) ----------

CREATE TABLE IF NOT EXISTS tenants (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name        TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    status      TEXT NOT NULL DEFAULT 'active'   -- active | suspended | deleting
);

CREATE TABLE IF NOT EXISTS users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,                 -- argon2id
    totp_secret   TEXT,                          -- NULL = 2FA off
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    verified_at   TIMESTAMPTZ,
    role TEXT NOT NULL DEFAULT 'owner' -- owner | viewer
);
-- pre-012 databases lack role (schema.sql runs before migrations)
ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'owner';
-- a person's own switch for the household's push notices (migration 198)
ALTER TABLE users ADD COLUMN IF NOT EXISTS push_muted BOOLEAN NOT NULL DEFAULT FALSE;
-- confirmed while the gate add-on was not loaded; the nightly job asks it
-- once it is (migration 256)
ALTER TABLE users ADD COLUMN IF NOT EXISTS verify_hook_owed_at TIMESTAMPTZ;

-- passkeys (WebAuthn) — control-plane like users/sessions
CREATE TABLE IF NOT EXISTS passkeys (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    credential_id TEXT NOT NULL UNIQUE,          -- base64url
    public_key    TEXT NOT NULL,                 -- base64url COSE
    sign_count    BIGINT NOT NULL DEFAULT 0,
    transports    TEXT NOT NULL DEFAULT '',      -- comma-joined hints
    label         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_passkeys_user ON passkeys(user_id);

CREATE TABLE IF NOT EXISTS webauthn_challenges (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    purpose    TEXT NOT NULL,                    -- register | login
    user_id    UUID,                             -- register: whose; login: NULL
    challenge  TEXT NOT NULL,                    -- base64url
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
-- a step-up ticket records WHICH credential signed the assertion that
-- minted it (migration 120) — a credential rotation keeps exactly that key
-- and evicts every other, including one an attacker keeps freshly used.
ALTER TABLE webauthn_challenges
    ADD COLUMN IF NOT EXISTS passkey_id UUID
        REFERENCES passkeys(id) ON DELETE CASCADE;
-- a device-mint ticket names the login session it came with (migration
-- 144), so spending the ticket closes that session
ALTER TABLE webauthn_challenges
    ADD COLUMN IF NOT EXISTS session_hash TEXT;

-- one-time share-link invites — control-plane like users
CREATE TABLE IF NOT EXISTS invites (
    token_hash TEXT PRIMARY KEY,                 -- sha256 of the URL token
    tenant_id  UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    role       TEXT NOT NULL DEFAULT 'viewer',
    label      TEXT NOT NULL DEFAULT '',         -- who it's for (display only)
    created_by UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    used_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_invites_tenant ON invites(tenant_id);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,                -- sha256 of the cookie token
    id          UUID NOT NULL DEFAULT gen_random_uuid(),  -- API-safe handle
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tenant_id   UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    last_seen   TIMESTAMPTZ,
    user_agent  TEXT
);
-- pre-006 databases lack id/last_seen; schema.sql runs BEFORE migrations,
-- so the index below needs the column to exist either way (idempotent)
ALTER TABLE sessions
    ADD COLUMN IF NOT EXISTS id UUID NOT NULL DEFAULT gen_random_uuid(),
    ADD COLUMN IF NOT EXISTS last_seen TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS ip TEXT,
    -- when this session last re-proved identity (migration 116): the
    -- ten-minute "sudo" window the account-security doors read instead
    -- of asking for the password on every request
    ADD COLUMN IF NOT EXISTS elevated_at TIMESTAMPTZ,
    -- and WHICH passkey proved it (migration 120), so a credential
    -- rotation keeps that key and no other. NULL means the proof was a
    -- password or a recovery code, and no key is kept.
    ADD COLUMN IF NOT EXISTS elevated_passkey_id UUID,
    -- which passkey signed this session in (migration 187), so removing
    -- that key ends the session. NULL = not a passkey sign-in. Filled at
    -- insert from the sign-in's transaction-local setting.
    ADD COLUMN IF NOT EXISTS signin_passkey_id UUID
        DEFAULT NULLIF(current_setting('oikonome.signin_passkey', true), '')::uuid;
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_id ON sessions(id);

-- script tokens — long-lived bearer credentials for host-side
-- collector scripts; control-plane like sessions (lookup precedes tenant
-- scope). Restricted server-side to the import doors.
CREATE TABLE IF NOT EXISTS api_tokens (
    token_hash   TEXT PRIMARY KEY,               -- sha256 of the oik_ token
    id           UUID NOT NULL DEFAULT gen_random_uuid(),  -- API-safe handle
    tenant_id    UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    created_by   UUID REFERENCES users(id) ON DELETE SET NULL,
    name         TEXT NOT NULL DEFAULT '',       -- which script (display only)
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ,
    revoked_at   TIMESTAMPTZ,
    -- push = the import doors only (a collector); read = the summary,
    -- metrics and query doors only (a scraper, a sensor, an MCP server).
    -- Migration 140.
    scope        TEXT NOT NULL DEFAULT 'push'
                 CONSTRAINT api_tokens_scope_known CHECK (scope IN ('push', 'read'))
);
CREATE INDEX IF NOT EXISTS idx_api_tokens_tenant ON api_tokens(tenant_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_api_tokens_id ON api_tokens(id);

-- mobile device tokens: long-lived bearer credentials for the native
-- apps — full-session access (unlike script tokens), minted by an
-- authenticated session, revocable from the sessions panel. Mirrors
-- migration 084.
CREATE TABLE IF NOT EXISTS device_tokens (
    token_hash   TEXT PRIMARY KEY,               -- sha256 of the oikd_ token
    id           UUID NOT NULL DEFAULT gen_random_uuid(),  -- API-safe handle
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tenant_id    UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    device_name  TEXT NOT NULL DEFAULT '',       -- e.g. "Pixel 8" (display only)
    platform     TEXT NOT NULL DEFAULT '',       -- ios | android
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ NOT NULL,           -- sliding idle deadline
    last_seen    TIMESTAMPTZ,
    revoked_at   TIMESTAMPTZ,
    -- native push routing (opaque platform token; no account data)
    push_token    TEXT,
    push_platform TEXT,                          -- fcm | apns
    push_updated  TIMESTAMPTZ,
    push_dead_at  TIMESTAMPTZ                    -- push service said gone
);
-- the phone's own "sudo" window (migration 116) — a device token is a
-- session by another name, and an elevation must not leak across rows
ALTER TABLE device_tokens ADD COLUMN IF NOT EXISTS elevated_at TIMESTAMPTZ;
ALTER TABLE device_tokens ADD COLUMN IF NOT EXISTS elevated_passkey_id UUID;
-- the passkey whose sign-in this device token was minted from (migration
-- 187); removing the key revokes the token
ALTER TABLE device_tokens ADD COLUMN IF NOT EXISTS signin_passkey_id UUID
    DEFAULT NULLIF(current_setting('oikonome.signin_passkey', true), '')::uuid;
CREATE INDEX IF NOT EXISTS idx_device_tokens_user ON device_tokens(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_device_tokens_id ON device_tokens(id);

-- Home-screen widget tokens (migration 141): the lesser credential a
-- phone's widget polls with while nobody is holding the phone. A child
-- of one device row, allowed one read door (the glance payload), and
-- alive only while its parent device is — the lookup joins through the
-- live parent, so every revocation of the device ends the widget too.
CREATE TABLE IF NOT EXISTS widget_tokens (
    token_hash   TEXT PRIMARY KEY,               -- sha256 of the oikw_ token
    device_id    UUID NOT NULL,                  -- device_tokens.id (the parent)
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tenant_id    UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen    TIMESTAMPTZ,
    revoked_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_widget_tokens_device ON widget_tokens(device_id);

CREATE TABLE IF NOT EXISTS password_resets (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT NOT NULL UNIQUE,            -- sha256 of the link token
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,             -- 1 hour from creation
    used_at     TIMESTAMPTZ                       -- one-time: set on consume
);
CREATE INDEX IF NOT EXISTS idx_password_resets_user ON password_resets(user_id);

-- A cooling-off request for a factor-clearing reset, for the account that
-- has lost password, authenticator and recovery codes together (migration
-- 122). Control plane, no RLS; the cancel link token is stored hashed.
CREATE TABLE IF NOT EXISTS factor_resets (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id           UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    requested_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    lands_at          TIMESTAMPTZ NOT NULL,
    cancel_token_hash TEXT NOT NULL UNIQUE,
    cancelled_at      TIMESTAMPTZ,
    cancel_reason     TEXT,                      -- link | sign-in | superseded
    consumed_at       TIMESTAMPTZ,               -- the reset that used it
    requested_ip      TEXT
);
CREATE INDEX IF NOT EXISTS idx_factor_resets_user ON factor_resets(user_id);

-- Signup gate (mirrored in migration 023 for
-- existing databases). Operator-minted invites: admin role writes, the
-- app role can only read + burn. email_verifications follows the
-- password_resets token discipline exactly.
CREATE TABLE IF NOT EXISTS signup_invites (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    token_hash     TEXT NOT NULL UNIQUE,
    email          TEXT NOT NULL,
    note           TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at     TIMESTAMPTZ NOT NULL,
    used_at        TIMESTAMPTZ,
    used_by_tenant UUID,
    -- what an installed add-on wants the new account born with
    options        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_signup_invites_email ON signup_invites(email);

CREATE TABLE IF NOT EXISTS email_verifications (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash  TEXT NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ,
    -- the address the link was mailed to (migration 195)
    sent_to     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_email_verifications_user
    ON email_verifications(user_id);

-- Spam defense (mirrored in migration 060): control plane, no RLS; writes
-- are admin-role only, the check runs on an admin connection.
CREATE TABLE IF NOT EXISTS spam_domains_public (
    domain     TEXT PRIMARY KEY,
    sources    TEXT[] NOT NULL DEFAULT '{}',
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS spam_domains_blocked (
    domain   TEXT PRIMARY KEY,
    reason   TEXT,
    source   TEXT NOT NULL DEFAULT 'manual',
    added_by TEXT,
    added_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS spam_addresses_blocked (
    email    TEXT PRIMARY KEY,
    reason   TEXT,
    source   TEXT NOT NULL DEFAULT 'manual',
    added_by TEXT,
    added_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS spam_reputation_cache (
    domain     TEXT PRIMARY KEY,
    verdict    TEXT NOT NULL,
    score      JSONB NOT NULL DEFAULT '{}'::jsonb,
    source     TEXT,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS blocklist_meta (
    id              BOOLEAN PRIMARY KEY DEFAULT true CHECK (id),
    last_fetched_at TIMESTAMPTZ,
    public_count    INTEGER NOT NULL DEFAULT 0,
    source_state    JSONB NOT NULL DEFAULT '{}'::jsonb
);
INSERT INTO blocklist_meta (id) VALUES (true) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS spam_drops (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain     TEXT,
    surface    TEXT NOT NULL,
    reason     TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_spam_drops_created ON spam_drops(created_at DESC);

-- ---------- domain tables (RLS) ----------

CREATE TABLE IF NOT EXISTS tenant_settings (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    config     JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id)
);

-- A month's budget, frozen as the month closes: the nightly job upserts the
-- CURRENT month's config here and never touches earlier months, so the last
-- write before the month turns is the budget the month actually ran under.
-- Closed months are judged against their snapshot; a closed month with no
-- row shows net income vs spending instead of a budget verdict.
CREATE TABLE IF NOT EXISTS budget_snapshots (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    year        INT NOT NULL,
    month       INT NOT NULL CHECK (month BETWEEN 1 AND 12),
    config      JSONB NOT NULL,
    -- the bill schedule frozen with the budget: {rows: [active bill rows],
    -- bills_monthly, income_monthly}. Closed months load their fixed
    -- schedule from here so a later bill edit can't re-judge them; NULL
    -- (pre-freeze snapshots) falls back to the live bills table.
    bills       JSONB,
    captured_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source      TEXT NOT NULL DEFAULT 'close',  -- close | backfill
    PRIMARY KEY (tenant_id, year, month)
);

-- The categorizer's learned overlay: a per-tenant model retrained nightly
-- from this household's own corrections (see engine/model_train.py). In
-- the database so RLS, backups and restore carry it; the read-only
-- /models artifact stays the deployment-wide floor.
CREATE TABLE IF NOT EXISTS categorizer_model (
    tenant_id   UUID PRIMARY KEY DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    artifact    BYTEA NOT NULL,
    trained_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    samples     INT NOT NULL,
    classes     INT NOT NULL,
    sklearn_version TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS items (
    tenant_id        UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id               TEXT NOT NULL,              -- aggregator item/connection id
    aggregator       TEXT NOT NULL DEFAULT 'plaid',  -- plaid | simplefin | csv
    institution_id   TEXT,
    institution_name TEXT,
    access_token     TEXT,                       -- encrypted at rest (app-layer envelope)
    tx_cursor        TEXT,
    status           TEXT DEFAULT 'ok',
    linked_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- a document, always: every writer extends it with `||` / jsonb_set,
    -- which raise on a scalar and silently append to an array
    raw              JSONB CONSTRAINT items_raw_is_an_object
                     CHECK (raw IS NULL OR jsonb_typeof(raw) = 'object'),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS accounts (
    tenant_id         UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id                TEXT NOT NULL,
    item_id           TEXT,
    name              TEXT,
    display_name      TEXT,                      -- user override; sync never touches
    official_name     TEXT,
    type              TEXT,
    subtype           TEXT,
    type_user_set     BOOLEAN NOT NULL DEFAULT FALSE,  -- user classified; sync never overwrites type/subtype
    mask              TEXT,
    balance_current   DOUBLE PRECISION,
    balance_available DOUBLE PRECISION,
    balance_limit     DOUBLE PRECISION,
    currency          TEXT,
    updated_at        TIMESTAMPTZ,
    raw               JSONB,
    entity_id UUID, -- account belongs to a business entity (whole-account assignment)
    user_removed_at   TIMESTAMPTZ,               -- soft-remove: hide this account, keep connection
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, item_id) REFERENCES items(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS transactions (
    tenant_id              UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id                     TEXT NOT NULL,
    account_id             TEXT,
    date                   DATE,
    authorized_date        DATE,
    amount                 DOUBLE PRECISION NOT NULL,  -- positive = money out (Plaid); 0 with raw._amount_missing when an archive had none
    name                   TEXT,
    merchant_name          TEXT,
    category_primary       TEXT,                 -- working machine category
    category_detailed      TEXT,
    category_plaid         TEXT,                 -- last Plaid PFC primary (sync-only)
    category_plaid_detailed TEXT,                -- last Plaid PFC detailed
    category_plaid_confidence TEXT,              -- VERY_HIGH|HIGH|MEDIUM|LOW|…
    category_override      TEXT,                 -- user-sacred; sync never touches
    pending                INTEGER DEFAULT 0,
    pending_transaction_id TEXT,
    payment_channel        TEXT,
    removed                INTEGER NOT NULL DEFAULT 0,
    -- a document, always (see items.raw; migration 132)
    raw                    JSONB CONSTRAINT transactions_raw_is_an_object
                           CHECK (raw IS NULL OR jsonb_typeof(raw) = 'object'),
    entity_id UUID, -- per-transaction business override (e.g. business cost on a personal card)
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, account_id) REFERENCES accounts(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_txn_tenant_date ON transactions(tenant_id, date);
CREATE INDEX IF NOT EXISTS idx_txn_tenant_account ON transactions(tenant_id, account_id);

CREATE TABLE IF NOT EXISTS liabilities (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    account_id TEXT NOT NULL,
    as_of      TIMESTAMPTZ NOT NULL DEFAULT now(),
    raw        JSONB,
    PRIMARY KEY (tenant_id, account_id)
);

CREATE TABLE IF NOT EXISTS sync_log (
    id        BIGINT GENERATED ALWAYS AS IDENTITY,
    tenant_id UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    ran_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    item_id   TEXT,
    added     INTEGER,
    modified  INTEGER,
    removed   INTEGER,
    error     TEXT,
    PRIMARY KEY (tenant_id, id)
);

-- Push heartbeats for host-side collector scripts (sync doors
-- stamp; Doctor renders staleness; worker sends opt-in stale emails).
-- expected_hours: NULL = undecided (auto-watches at 24 on a second-day
-- push), 0 = never warn.
CREATE TABLE IF NOT EXISTS script_heartbeats (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    source         TEXT NOT NULL,          -- item_id or a script-chosen slug
    label          TEXT,                   -- display name for the panel
    first_push     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_push      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_rows      INTEGER,
    expected_hours INTEGER,                -- NULL undecided · 0 off · N watch
    alerts         INTEGER NOT NULL DEFAULT 0,
    alerted_at     TIMESTAMPTZ,            -- edge-trigger guard, cleared on push
    via            TEXT,                   -- token | exec | app (push mechanism)
    kind           TEXT,                   -- api | scrape (collection half)
    PRIMARY KEY (tenant_id, source)
);

-- feedback submissions (number + message; the package itself is
-- emailed or downloaded, never stored)
CREATE TABLE IF NOT EXISTS feedback_reports (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    number     TEXT NOT NULL,            -- FB-YYYYMMDD-xxxx
    message    TEXT NOT NULL DEFAULT '',
    delivery   TEXT NOT NULL,            -- emailed | downloaded
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    kind       TEXT NOT NULL DEFAULT 'feedback',   -- feedback | bug
    PRIMARY KEY (tenant_id, number)
);

-- live progress for user-triggered background jobs (the setup
-- wizard's Sync step polls this); one row per tenant per job kind
CREATE TABLE IF NOT EXISTS job_progress (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         TEXT NOT NULL,            -- job kind: 'sync'
    state      TEXT NOT NULL,            -- running | done | error
    progress   JSONB NOT NULL DEFAULT '{}'::jsonb,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

-- Multi-source accounts: one group_id = one real-world
-- account fed by several sources; effective primary computed at read
-- time (health-aware), home_rank is the user's preference order
CREATE TABLE IF NOT EXISTS account_links (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    group_id   UUID NOT NULL,
    account_id TEXT NOT NULL,
    home_rank  INTEGER NOT NULL DEFAULT 0,
    failover_alerted TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, account_id),
    -- migration 100: a link is meaningless without its account, and the
    -- collector unlink paths delete accounts without clearing links.
    -- Collector account ids are derived, so the orphan re-attaches on the
    -- next import and silently shadow-excludes the new account from every
    -- money aggregate.
    CONSTRAINT account_links_account_fk FOREIGN KEY (tenant_id, account_id)
        REFERENCES accounts (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_account_links_group
    ON account_links(tenant_id, group_id);

-- receipts on transactions (images in-db; line items taggable)
CREATE TABLE IF NOT EXISTS receipts (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    -- NULL while the receipt waits for its charge (migration 155)
    txn_id     TEXT,
    image      BYTEA NOT NULL,
    mime       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'receipt',  -- receipt | check
    status     TEXT NOT NULL DEFAULT 'uploaded', -- uploaded | parsed | failed
    parsed     JSONB,
    error      TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    parsed_at  TIMESTAMPTZ,
    -- migration 155: how a waiting receipt found its transaction
    matched_at        TIMESTAMPTZ,
    match_method      TEXT CONSTRAINT receipts_match_method_known
        CHECK (match_method IS NULL OR match_method IN ('auto', 'manual')),
    unmatched_txn_ids TEXT[] NOT NULL DEFAULT '{}',
    -- migration 232: which slip it is (specs/receipts.md, "A receipt is
    -- one slip"); its indexes are in that file
    image_sha256      BYTEA GENERATED ALWAYS AS (sha256(image)) STORED,
    slip_id           UUID,
    slip_source       TEXT CONSTRAINT receipts_slip_source_known
        CHECK (slip_source IS NULL OR slip_source IN ('image', 'person')),
    slip_decided_at   TIMESTAMPTZ,
    not_same_slip     UUID[] NOT NULL DEFAULT '{}',
    -- migration 259: the phone's id for the photo, the same on every try
    send_id           UUID,
    PRIMARY KEY (tenant_id, id),
    -- migration 071: the FK migration 067 gave every other transaction-child
    -- table. Without it a purge/resync (collector ids are content hashes, so
    -- the same id comes back) re-attached an orphaned receipt IMAGE to a
    -- transaction that never had one.
    CONSTRAINT receipts_txn_fk FOREIGN KEY (tenant_id, txn_id)
        REFERENCES transactions (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_receipts_txn ON receipts(tenant_id, txn_id);
CREATE INDEX IF NOT EXISTS idx_receipts_waiting
    ON receipts (tenant_id, created_at) WHERE txn_id IS NULL;

CREATE TABLE IF NOT EXISTS receipt_items (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    receipt_id  UUID NOT NULL,
    line        INTEGER NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    qty         DOUBLE PRECISION,
    amount      DOUBLE PRECISION,
    tag         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (tenant_id, receipt_id, line),
    -- migration 076: the cascade migration 071's comment assumed — without
    -- it, receipts' own txn cascade stranded line items forever
    CONSTRAINT receipt_items_receipt_fk FOREIGN KEY (tenant_id, receipt_id)
        REFERENCES receipts (tenant_id, id) ON DELETE CASCADE
);

-- a hand split of one charge across categories (migration 138): parts in
-- line order, summing to the row's amount; category rollups LEFT JOIN it
-- and read COALESCE(sp.category, effective) / COALESCE(sp.amount, t.amount)
-- the household's activity log (migration 139): who changed what, and
-- when — one row per hand-authored act, the actor kept as text so a
-- removed member's changes still carry their name
CREATE TABLE IF NOT EXISTS activity_log (
    tenant_id     UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id            UUID NOT NULL DEFAULT gen_random_uuid(),
    at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor_user_id UUID,
    actor         TEXT NOT NULL,
    kind          TEXT NOT NULL,
    action        TEXT NOT NULL,
    target        TEXT,
    label         TEXT NOT NULL DEFAULT '',
    summary       TEXT NOT NULL,
    detail        JSONB CONSTRAINT activity_log_detail_is_an_object
                  CHECK (detail IS NULL OR jsonb_typeof(detail) = 'object'),
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS activity_log_at ON activity_log (tenant_id, at DESC);

-- Outbound webhooks and their deliveries (migration 140): a URL the
-- household asked to be told at, with the events it wants and a signing
-- secret encrypted under the tenant key; one delivery row per event per
-- webhook, attempted with backoff by the worker and kept a week for the
-- Settings card. Neither table is exported.
CREATE TABLE IF NOT EXISTS webhooks (
    tenant_id       UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id              UUID NOT NULL DEFAULT gen_random_uuid(),
    url             TEXT NOT NULL,
    name            TEXT NOT NULL DEFAULT '',
    secret          TEXT NOT NULL,
    events          TEXT[] NOT NULL DEFAULT '{}',
    enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by      TEXT NOT NULL DEFAULT '',
    created_by_user UUID REFERENCES users(id) ON DELETE SET NULL,
    last_attempt_at TIMESTAMPTZ,
    last_status     INTEGER,
    last_error      TEXT,
    failures        INTEGER NOT NULL DEFAULT 0,
    disabled_reason TEXT,
    PRIMARY KEY (tenant_id, id)
);
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    tenant_id       UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id              UUID NOT NULL DEFAULT gen_random_uuid(),
    webhook_id      UUID NOT NULL,
    event           TEXT NOT NULL,
    payload         JSONB NOT NULL,
    state           TEXT NOT NULL DEFAULT 'pending',
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at    TIMESTAMPTZ,
    response_status INTEGER,
    last_error      TEXT,
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS webhook_deliveries_due
    ON webhook_deliveries (tenant_id, next_attempt_at) WHERE state = 'pending';
CREATE INDEX IF NOT EXISTS webhook_deliveries_hook
    ON webhook_deliveries (tenant_id, webhook_id, created_at DESC);

CREATE TABLE IF NOT EXISTS transaction_splits (
    tenant_id UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    txn_id    TEXT NOT NULL,
    line      INTEGER NOT NULL,              -- 1-based, display order
    category  TEXT NOT NULL,                 -- stored key (FOOD_AND_DRINK / a custom name)
    amount    DOUBLE PRECISION NOT NULL,     -- same sign as the row; parts sum to it
    -- who wrote the parts: 'user' (a hand split, outranks everything) or a
    -- store matcher ('amazon' / 'costco' — the receipt's items, recomputed
    -- on every match run, never over a person's)
    source    TEXT NOT NULL DEFAULT 'user',
    PRIMARY KEY (tenant_id, txn_id, line),
    CONSTRAINT transaction_splits_txn_fk FOREIGN KEY (tenant_id, txn_id)
        REFERENCES transactions (tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS bills (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id             TEXT NOT NULL,                -- rec:<slug>
    -- the bill's identity, kept through a rename (the id is not); its
    -- index is migration 234's
    uid            UUID NOT NULL DEFAULT gen_random_uuid(),
    -- the day the bill was set up (NULL: set up before it was kept);
    -- migration 235
    created_on     DATE DEFAULT CURRENT_DATE,
    type           TEXT,                         -- BILL | INCOME
    payee          TEXT,
    amount         DOUBLE PRECISION,             -- per occurrence; negative = money out
    frequency      TEXT,
    monthly_amount DOUBLE PRECISION,
    due_on         DATE,
    category       TEXT,
    account_id     TEXT,
    merchant       TEXT,                         -- canonical match key
    is_completed   INTEGER,
    active         INTEGER,
    synced_at      TIMESTAMPTZ,
    -- a document, always (see items.raw)
    raw            JSONB CONSTRAINT bills_raw_is_an_object
                   CHECK (raw IS NULL OR jsonb_typeof(raw) = 'object'),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS bill_proposals (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         TEXT NOT NULL,                    -- prop:<sha1 evidence signature>
    kind       TEXT,
    bill_type  TEXT DEFAULT 'occurrence',
    payee      TEXT,
    amount     DOUBLE PRECISION,
    frequency  TEXT,
    interval   INTEGER,
    next_due   DATE,
    evidence   JSONB,
    llm_tag    TEXT,
    status     TEXT DEFAULT 'pending',
    created_at TIMESTAMPTZ,
    decided_at TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, id)
);

-- merchants the ledger thinks are one business, offered to the person
-- (engine/merchant_merge.py): id is deterministic per pair so a decision
-- sticks and a re-run inserts nothing
-- a pending charge a person retired by hand: removed=1 like any soft
-- retirement, but stamped so the next sync's upsert leaves it retired
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS retired_at TIMESTAMPTZ;

-- WHEN a row last went from live to retired, by any path; NULL while it is
-- live (migration 230, specs/receipts.md "When a row left the ledger").
-- It says when only: why stays with raw.feed_removed_at (the bank took it
-- back) and retired_at (someone decided). Written by the trigger below,
-- never by a caller: every door retires a row with an UPDATE of
-- `removed`, and a row that arrives already retired (a restore, a
-- whole-row copy, an older build's insert) is stamped as it lands, so one trigger
-- covers them all; an explicit value is kept. No index: readers reach
-- retired rows through receipts or an id list.
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS removed_at TIMESTAMPTZ;
COMMENT ON COLUMN transactions.removed_at IS
    'when the row last left the ledger (removed went from 0 to non-zero, '
    'or it was inserted retired); NULL while live. Set by the trigger '
    'transactions_stamp_removed, specs/receipts.md';

CREATE OR REPLACE FUNCTION transactions_stamp_removed() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.removed = 0 THEN
        NEW.removed_at := NULL;
    ELSIF TG_OP = 'INSERT' THEN
        -- a row that arrives retired left the ledger now, unless the
        -- writer says when (an archive, a whole-row copy)
        NEW.removed_at := COALESCE(NEW.removed_at, now());
    ELSIF OLD.removed = 0
          AND NEW.removed_at IS NOT DISTINCT FROM OLD.removed_at THEN
        -- an explicit value (a whole-row copy, a restore) is kept
        NEW.removed_at := now();
    END IF;
    RETURN NEW;
END $$;

-- an INSERT fires it on every row; an UPDATE only when it names
-- `removed` or `removed_at`
CREATE OR REPLACE TRIGGER transactions_stamp_removed
    BEFORE INSERT OR UPDATE OF removed, removed_at ON transactions
    FOR EACH ROW EXECUTE FUNCTION transactions_stamp_removed();

CREATE TABLE IF NOT EXISTS merchant_merge_proposals (
    tenant_id        UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id               TEXT NOT NULL,
    from_merchant_id UUID NOT NULL,
    into_merchant_id UUID NOT NULL,
    evidence         JSONB NOT NULL DEFAULT '{}'::jsonb,
    status           TEXT NOT NULL DEFAULT 'pending',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at       TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS reimbursements (
    tenant_id    UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    expense_id   TEXT NOT NULL,
    reimburse_id TEXT NOT NULL,
    partial INTEGER NOT NULL DEFAULT 0, -- nets amount, expense stays spend
    amount       DOUBLE PRECISION,            -- received credited to the expense
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, expense_id, reimburse_id)
);
-- The primary key answers "what paid this charge back"; the deposit side
-- ("how much of this deposit is claimed", the income net every income
-- aggregate computes per row) looks rows up by reimburse_id and needs its
-- own index, or each probe scans the tenant's whole link table.
CREATE INDEX IF NOT EXISTS idx_reimbursements_deposit
    ON reimbursements(tenant_id, reimburse_id);

CREATE TABLE IF NOT EXISTS reimburse_flags (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    txn_id     TEXT NOT NULL,
    partial INTEGER NOT NULL DEFAULT 0, -- expect only a fraction back
    expected   DOUBLE PRECISION,              -- optional expected-back value
    flagged_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, txn_id)
);

CREATE TABLE IF NOT EXISTS business_flags (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    txn_id     TEXT NOT NULL,
    flagged_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, txn_id)
);

-- free-text per-transaction notes (see migration 059)
CREATE TABLE IF NOT EXISTS transaction_notes (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    txn_id     TEXT NOT NULL,
    note       TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, txn_id)
);

-- business entities + members (see migration 054 for the full note).
CREATE TABLE IF NOT EXISTS business_entity (
    tenant_id           UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id                  UUID NOT NULL DEFAULT gen_random_uuid(),
    name                TEXT NOT NULL,
    structure           TEXT NOT NULL,           -- single_member_llc | multi_member_llc | sole_prop | s_corp
    state               TEXT,
    formation_date      DATE,
    business_start_date DATE,                     -- §195 start-up hinge
    ein_enc             TEXT,                     -- encrypted EIN (crypto.encrypt)
    ein_last4           TEXT,
    registered_agent    TEXT,
    fiscal_year_end     TEXT,                     -- 'MM-DD'
    status              TEXT NOT NULL DEFAULT 'active',
    home_office_sqft INTEGER, -- simplified home-office
    income_tax_rate NUMERIC(5,2), -- assumed effective % for estimated tax
    filing_status TEXT,
    -- The account this entity keeps its tax money in. NULL = not nominated,
    -- and the set-aside card then measures all business cash and says so.
    -- Deliberately TEXT, not a FK: accounts.id is the aggregator's own id
    -- and an account can be purged out from under this without taking the
    -- entity's tax settings with it.
    tax_reserve_account_id TEXT,
    archived_at         TIMESTAMPTZ,             -- when the business was closed (status='archived')
    -- (migration 239) whose business it is: whose W-2 Social Security
    -- wages close its self-employment wage base; 'unknown' nets none
    owner               TEXT NOT NULL DEFAULT 'unknown'
        CONSTRAINT business_entity_owner_is_known
            CHECK (owner IN ('primary', 'spouse', 'unknown')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS entity_membership (
    tenant_id     UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id            UUID NOT NULL DEFAULT gen_random_uuid(),
    entity_id     UUID NOT NULL,
    member_name   TEXT NOT NULL,
    ownership_pct NUMERIC(6,3),
    is_manager    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, entity_id) REFERENCES business_entity(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_entity_membership_entity ON entity_membership(tenant_id, entity_id);

-- Owner-equity movements (see migration 055).
CREATE TABLE IF NOT EXISTS equity_movement (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    entity_id  UUID NOT NULL,
    kind       TEXT NOT NULL,
    amount     NUMERIC(14,2) NOT NULL,
    date       DATE NOT NULL,
    member_id  UUID,
    txn_id     TEXT,
    form       TEXT,
    note       TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- (migration 247) the person answered about this movement recorded
    -- by hand: unlinked, it is other money than any owner transfer;
    -- linked, it is that transfer's record, until the link empties
    -- (equity_movement_answer_follows_link)
    stands_alone BOOLEAN NOT NULL DEFAULT false,
    -- (migration 248) when this record lost its link to a row that was
    -- off the ledger; NULL on every other row. A stopped record counts
    -- nothing until it is paired with an owner transfer
    -- (transactions_stop_their_records, equity.counted_movements)
    stopped_at TIMESTAMPTZ,
    -- (migration 251) when the transfer this hand record was taken to be
    -- was deleted; while set it pairs only with an open transfer, never
    -- as a repeat of a recorded one (books.cover_owner_transfers)
    cover_lost_at TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, entity_id) REFERENCES business_entity(tenant_id, id) ON DELETE CASCADE,
    CONSTRAINT equity_movement_stopped_is_unlinked
        CHECK (stopped_at IS NULL OR txn_id IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_equity_entity ON equity_movement(tenant_id, entity_id);
-- An install that already has the table gets the column here, ahead of
-- its migrations: the trigger below writes it, and an emptied link would
-- be refused until they ran. A constant default: no table rewrite.
ALTER TABLE equity_movement
    ADD COLUMN IF NOT EXISTS stands_alone BOOLEAN NOT NULL DEFAULT false;
-- The same for the column both triggers below write (migration 248): a
-- table from before it would refuse every re-made link, and every delete
-- of a row off the ledger, until its migrations ran. Nullable, no
-- default: the catalog only. The CHECK on a table that already exists is
-- the migration's to add.
ALTER TABLE equity_movement ADD COLUMN IF NOT EXISTS stopped_at TIMESTAMPTZ;
-- And the column the trigger below clears (migration 251).
ALTER TABLE equity_movement ADD COLUMN IF NOT EXISTS cover_lost_at TIMESTAMPTZ;

-- (migration 247) the answer follows its link: when a linked movement's
-- transaction goes (the foreign key's SET NULL included), it is asked
-- about again. (migration 248) And a record linked again is no longer
-- stopped: the row it is linked to says whether it counts. (migration
-- 251) Nor waiting for a deleted transfer: it is linked to one.
CREATE OR REPLACE FUNCTION equity_movement_answer_follows_link()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.txn_id IS NOT NULL AND NEW.txn_id IS NULL THEN
        NEW.stands_alone := false;
    END IF;
    IF NEW.txn_id IS NOT NULL THEN
        NEW.stopped_at := NULL;
        NEW.cover_lost_at := NULL;
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS equity_movement_answer_follows_link ON equity_movement;
CREATE TRIGGER equity_movement_answer_follows_link
    BEFORE UPDATE ON equity_movement
    FOR EACH ROW EXECUTE FUNCTION equity_movement_answer_follows_link();

-- (migration 248) a row deleted while it is off the ledger leaves its
-- records unlinked AND stopped, in one UPDATE ahead of the foreign key's
-- SET NULL: a record of money that never moved must not count again
-- because the evidence was deleted. Scoped to the row's household: a
-- transaction id is unique only inside one, and a cascade runs as the
-- table's owner, where row security does not narrow the UPDATE. The
-- WHEN clause keeps it off live rows.
CREATE OR REPLACE FUNCTION transactions_stop_their_records()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE equity_movement
       SET txn_id = NULL, stopped_at = now()
     WHERE tenant_id = OLD.tenant_id AND txn_id = OLD.id;
    RETURN OLD;
END $$;

CREATE OR REPLACE TRIGGER transactions_stop_their_records
    BEFORE DELETE ON transactions
    FOR EACH ROW WHEN (OLD.removed <> 0)
    EXECUTE FUNCTION transactions_stop_their_records();

-- Deduction bucket / Schedule C classification (see mig 056).
CREATE TABLE IF NOT EXISTS business_txn_class (
    tenant_id    UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    txn_id       TEXT NOT NULL,
    bucket       TEXT NOT NULL,
    sched_c_line TEXT,
    note         TEXT,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- a loan payment's interest, NULL when not said (migration 253)
    interest_amount NUMERIC(14,2)
        CONSTRAINT business_txn_class_interest_not_negative
        CHECK (interest_amount >= 0),
    PRIMARY KEY (tenant_id, txn_id)
);

-- Compliance calendar custom obligations (see migration 057).
CREATE TABLE IF NOT EXISTS compliance_obligation (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    entity_id  UUID NOT NULL,
    title      TEXT NOT NULL,
    due_date   DATE NOT NULL,
    recurrence TEXT NOT NULL DEFAULT 'yearly',
    fee        NUMERIC(10,2),
    url        TEXT,
    note       TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, entity_id) REFERENCES business_entity(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_compliance_entity ON compliance_obligation(tenant_id, entity_id);

-- self-employed tax pack — mileage log + 1099 vendor marks (mig 058).
CREATE TABLE IF NOT EXISTS mileage_log (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    entity_id  UUID NOT NULL,
    date       DATE NOT NULL,
    miles      NUMERIC(10,1) NOT NULL,
    purpose    TEXT,
    note       TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, entity_id) REFERENCES business_entity(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_mileage_entity ON mileage_log(tenant_id, entity_id);

CREATE TABLE IF NOT EXISTS vendor_1099 (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         UUID NOT NULL DEFAULT gen_random_uuid(),
    entity_id  UUID NOT NULL,
    merchant   TEXT NOT NULL,
    reportable BOOLEAN NOT NULL DEFAULT TRUE,
    tin_last4  TEXT,
    note       TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, entity_id, merchant),
    FOREIGN KEY (tenant_id, entity_id) REFERENCES business_entity(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_vendor1099_entity ON vendor_1099(tenant_id, entity_id);

-- entity_id assignment FKs on accounts/transactions (defined above; entity
-- table exists now). ON DELETE SET NULL: dropping an entity reverts its money
-- to personal, never deletes transactions.
-- Column-guarded: on a fresh DB the CREATE TABLEs above already carry
-- entity_id, so this adds the FK + index; on an EXISTING DB the column is
-- absent here (CREATE TABLE IF NOT EXISTS is a no-op) and migration 054 adds
-- the column + FK + index — so this block must skip cleanly, not error.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name='accounts' AND column_name='entity_id') THEN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='accounts_entity_fk') THEN
            ALTER TABLE accounts ADD CONSTRAINT accounts_entity_fk
                FOREIGN KEY (tenant_id, entity_id)
                REFERENCES business_entity(tenant_id, id) ON DELETE SET NULL (entity_id);
        END IF;
        CREATE INDEX IF NOT EXISTS idx_accounts_entity ON accounts(tenant_id, entity_id);
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name='transactions' AND column_name='entity_id') THEN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='transactions_entity_fk') THEN
            ALTER TABLE transactions ADD CONSTRAINT transactions_entity_fk
                FOREIGN KEY (tenant_id, entity_id)
                REFERENCES business_entity(tenant_id, id) ON DELETE SET NULL (entity_id);
        END IF;
        CREATE INDEX IF NOT EXISTS idx_txn_entity ON transactions(tenant_id, entity_id);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS manual_categories (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    transaction_id TEXT NOT NULL,
    category       TEXT NOT NULL,
    set_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- set when the override came from a BILL's transaction category (the
    -- rows the bill matches are categorized as the bill says) rather than
    -- from a person; NULL = a person's own correction, which always wins
    bill_id        TEXT,
    PRIMARY KEY (tenant_id, transaction_id)
);
ALTER TABLE manual_categories ADD COLUMN IF NOT EXISTS bill_id TEXT;
-- a reimbursement link wrote this pin (migration 150); every person-facing
-- writer resets it. link_prior is the person's own pin the link replaced,
-- which unlink puts back.
ALTER TABLE manual_categories
    ADD COLUMN IF NOT EXISTS link_made BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE manual_categories ADD COLUMN IF NOT EXISTS link_prior TEXT;

CREATE TABLE IF NOT EXISTS alerts_log (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id         BIGINT GENERATED ALWAYS AS IDENTITY,
    kind       TEXT NOT NULL,
    severity   TEXT NOT NULL,
    message    TEXT NOT NULL,
    first_seen DATE NOT NULL,
    last_seen  DATE NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    dismissed  INTEGER NOT NULL DEFAULT 0,
    -- when the mute last flipped (migration 142): an emailed mute link
    -- refuses once the mute changed after the mail went out
    mute_changed_at TIMESTAMPTZ,
    -- the newest view of the world any snapshot applied to this row
    -- (migration 145): orders two writers on the same day
    seen_at    TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, kind, message)
);
-- An install that already has the table gets the column here, ahead of
-- its migrations: the trigger below writes it, and a mute or unmute
-- would be refused until they ran. No default: no table rewrite.
ALTER TABLE alerts_log ADD COLUMN IF NOT EXISTS mute_changed_at TIMESTAMPTZ;

CREATE OR REPLACE FUNCTION alerts_log_stamp_mute() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.dismissed IS DISTINCT FROM OLD.dismissed THEN
        NEW.mute_changed_at := now();
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS alerts_log_stamp_mute ON alerts_log;
CREATE TRIGGER alerts_log_stamp_mute BEFORE UPDATE ON alerts_log
    FOR EACH ROW EXECUTE FUNCTION alerts_log_stamp_mute();

CREATE TABLE IF NOT EXISTS job_runs (
    tenant_id UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    job       TEXT NOT NULL,
    ran_at    TIMESTAMPTZ NOT NULL,
    note      TEXT,
    PRIMARY KEY (tenant_id, job)
);

-- ---------- history / reference tables (migration 008) ----------
-- Snapshot + reference data: investment &
-- crypto positions, net-worth history, the tax-return income spine, merchant
-- display/category maps, and the Amazon order pipeline's tables. Populated
-- by restore (export ZIPs). No FKs to accounts/transactions on purpose:
-- these are snapshot/reference rows that must survive account re-links and
-- removed transactions.

CREATE TABLE IF NOT EXISTS holdings (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    account_id TEXT NOT NULL,
    symbol     TEXT NOT NULL,              -- ticker or CUSIP
    name       TEXT,                       -- fund name
    quantity   DOUBLE PRECISION,           -- net shares
    price      DOUBLE PRECISION,           -- last known share price
    value      DOUBLE PRECISION,           -- quantity * price
    as_of      TIMESTAMPTZ,
    raw        JSONB,
    PRIMARY KEY (tenant_id, account_id, symbol)
);

CREATE TABLE IF NOT EXISTS crypto_holdings (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    account_id TEXT NOT NULL,
    currency   TEXT NOT NULL,
    quantity   DOUBLE PRECISION,
    native_usd DOUBLE PRECISION,
    as_of      TIMESTAMPTZ,
    raw        JSONB,
    PRIMARY KEY (tenant_id, account_id, currency)
);

-- Human-recorded net-worth anchors (statements and archives from whatever
-- tool came before). month stays TEXT 'YYYY-MM' — it is a label, not a date.
CREATE TABLE IF NOT EXISTS networth_recorded (
    tenant_id UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    month     TEXT NOT NULL,               -- 'YYYY-MM'
    total     DOUBLE PRECISION NOT NULL,
    source    TEXT,
    PRIMARY KEY (tenant_id, month)
);

-- Nightly live snapshots (the recorded trend accrues here).
CREATE TABLE IF NOT EXISTS networth_snapshot (
    tenant_id UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    date      DATE NOT NULL,
    total     DOUBLE PRECISION,
    by_class  JSONB,
    PRIMARY KEY (tenant_id, date)
);

-- Authoritative yearly income from tax returns / W-2s / SSA. Reference
-- overlay, NOT transactions. joint=1 rows are MFJ totals incl. spouse.
CREATE TABLE IF NOT EXISTS income_annual (
    tenant_id         UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    year              INTEGER NOT NULL,
    total_income      DOUBLE PRECISION,    -- 1040 total income line (joint if MFJ)
    agi               DOUBLE PRECISION,
    taxable_income    DOUBLE PRECISION,
    tax_paid          DOUBLE PRECISION,
    wages             DOUBLE PRECISION,    -- 1040 wages line (joint if MFJ)
    primary_wages     DOUBLE PRECISION,    -- primary's own W-2 wages
    -- (migration 221) not read: superseded by the *_w2 values below
    primary_wages_from_w2 BOOLEAN NOT NULL DEFAULT false,
    spouse_wages_from_w2  BOOLEAN NOT NULL DEFAULT false,
    -- (migration 226) the value the W-2s last wrote into primary_wages /
    -- spouse_wages; the figure is the W-2s' to set while it is empty or
    -- still equals this (specs/w2-wages.md)
    primary_wages_w2  DOUBLE PRECISION,
    spouse_wages_w2   DOUBLE PRECISION,
    investment_income DOUBLE PRECISION,    -- taxable interest + ordinary dividends
    capital_gain      DOUBLE PRECISION,    -- may be negative
    spouse_wages      DOUBLE PRECISION,
    ss_earnings       DOUBLE PRECISION,    -- SSA SS-taxed earnings (wage-base capped)
    medicare_earnings DOUBLE PRECISION,    -- SSA Medicare-taxed (uncapped ~= gross)
    filing_status     TEXT,
    joint             INTEGER DEFAULT 0,
    source            TEXT,
    note              TEXT,
    PRIMARY KEY (tenant_id, year)
);

-- Itemized income documents (W-2 / 1099 / 5498 / 1098) — full box detail in
-- amounts (JSONB). Original integer ids travel in restores, so no identity.
CREATE TABLE IF NOT EXISTS income_documents (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id             BIGINT NOT NULL,
    year           INTEGER NOT NULL,
    form           TEXT NOT NULL,          -- W-2, 1099-INT, 1099-DIV, ...
    -- whose the document is: 'primary', 'spouse' or 'unassigned'
    -- (migration 221); an unassigned W-2 counts toward nobody's wages
    owner          TEXT NOT NULL DEFAULT 'primary',
    -- (migration 240) a person said whose it is: only such a W-2's wages
    -- are netted in a self-employment estimate (selfemploy.owner_w2_wages)
    owner_chosen   BOOLEAN NOT NULL DEFAULT false,
    payer          TEXT,
    -- (migration 233) a name a person typed: shown exactly as typed,
    -- never read as an IRS name control (taxdocs.payer_shown)
    payer_named_by_person BOOLEAN NOT NULL DEFAULT false,
    -- Always NULL (migration 077): the full EIN is never stored in this
    -- exported table; business_entity keeps that identifier encrypted and
    -- export-excluded. The column stays so restoring an older export still
    -- parses.
    ein            TEXT,
    ein_last4      TEXT,                   -- all a display needs
    primary_amount DOUBLE PRECISION,       -- most-representative figure for the doc
    amounts        JSONB,                  -- all boxes/fields
    notes          TEXT,
    -- (migration 231) the stored upload this form came in
    upload_id      BIGINT,
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS idx_income_docs_tenant_year
    ON income_documents(tenant_id, year);

-- (migration 231) One stored tax or income document and the figures it
-- wrote (specs/tax-documents.md, "Stored documents"): each income_annual
-- column is the value of the newest live upload that wrote it
-- (taxdocs.resolve_year). removed_at marks one taken back; a removed W-2
-- upload holds its forms in held_documents until it is put back or purged.
-- Original integer ids travel in restores, so no identity.
CREATE TABLE IF NOT EXISTS income_uploads (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id             BIGINT NOT NULL,
    -- the upload's identity across an export and a restore
    uid            UUID NOT NULL DEFAULT gen_random_uuid(),
    kind           TEXT NOT NULL CHECK (kind IN ('ssa', 'transcript', '1040',
                       'w2', 'document', 'legacy_ssa', 'legacy_return')),
    filename       TEXT,
    stored_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    stored_by      UUID,
    removed_at     TIMESTAMPTZ,
    removed_by     UUID,
    held_documents JSONB,
    PRIMARY KEY (tenant_id, id)
);
-- a database that holds the table from before its identity converges:
-- every row is given one (the unique index is migration 231's)
ALTER TABLE income_uploads
    ADD COLUMN IF NOT EXISTS uid UUID NOT NULL DEFAULT gen_random_uuid();
CREATE TABLE IF NOT EXISTS income_upload_values (
    tenant_id UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    upload_id BIGINT NOT NULL,
    year      INTEGER NOT NULL,
    fields    JSONB NOT NULL,
    PRIMARY KEY (tenant_id, upload_id, year)
);
CREATE INDEX IF NOT EXISTS income_upload_values_by_year
    ON income_upload_values (tenant_id, year);
GRANT SELECT, INSERT, UPDATE, DELETE ON income_uploads, income_upload_values
    TO oikonome_app, oikonome_admin;

-- One Plaid user per (household, client_id) — what lets a person connect
-- several banks in one Link session (migration 236). Not exported, not
-- restored; erased with the household.
CREATE TABLE IF NOT EXISTS plaid_users (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    client_id  TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- the client_user_id the user was made for: the household id, or it
    -- with a short suffix when Plaid refused the plain one (NULL = plain)
    client_user_id TEXT,
    -- link tokens Plaid refused with this user in a row; dropped at 2
    refusals   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, client_id)
);
ALTER TABLE plaid_users ADD COLUMN IF NOT EXISTS client_user_id TEXT;
ALTER TABLE plaid_users
    ADD COLUMN IF NOT EXISTS refusals INTEGER NOT NULL DEFAULT 0;
-- several banks per sign-in switched off for this household and keys
-- until then (Plaid refusing the flag, or a session that went far past
-- the cap), why, and how many such pauses in a row (each doubles)
ALTER TABLE plaid_users
    ADD COLUMN IF NOT EXISTS multi_item_off_until TIMESTAMPTZ;
ALTER TABLE plaid_users ADD COLUMN IF NOT EXISTS off_reason TEXT;
ALTER TABLE plaid_users
    ADD COLUMN IF NOT EXISTS cooldowns INTEGER NOT NULL DEFAULT 0;
GRANT SELECT, INSERT, UPDATE, DELETE ON plaid_users
    TO oikonome_app, oikonome_admin;

-- Canonical merchant map for DISPLAY/grouping only. Keyed by the raw
-- descriptor COALESCE(merchant_name, name); display surfaces read
-- COALESCE(canonical, merchant_name, name). method='llm' beats 'layer1'.
CREATE TABLE IF NOT EXISTS merchant_canonical (
    tenant_id    UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    raw_merchant TEXT NOT NULL,
    canonical    TEXT NOT NULL,
    method       TEXT,                     -- 'layer1' (deterministic) | 'llm'
    as_of        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, raw_merchant)
);

-- The merchant as a ROW (migration 097): resolved once per transaction by
-- engine/merchant_identity.py, stored on transactions.merchant_id, read by
-- joining the id. merchant_canonical is the alias table under it (its
-- `canonical` mirrors merchants.name for readers not yet on the join).
CREATE TABLE IF NOT EXISTS merchants (
    tenant_id       UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id              UUID NOT NULL DEFAULT gen_random_uuid(),
    plaid_entity_id TEXT,
    name            TEXT NOT NULL,
    name_source     TEXT NOT NULL DEFAULT 'layer1',
    kind            TEXT NOT NULL DEFAULT 'merchant',
    logo_url        TEXT,
    website         TEXT,
    phone           TEXT,
    mcc             TEXT,
    parent_id       UUID,
    merged_into     UUID,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS merchants_plaid_entity
    ON merchants (tenant_id, plaid_entity_id) WHERE plaid_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS merchants_lower_name
    ON merchants (tenant_id, lower(name));
ALTER TABLE merchant_canonical ADD COLUMN IF NOT EXISTS merchant_id UUID;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS merchant_id UUID;
-- The aggregator's merchant name for this row, set aside: the bank line
-- and the aggregator had agreed on one payee several times over, and this
-- charge came back named something the line does not say, so the name was
-- MOVED here and merchant_name left NULL. The row then keys on the bank
-- line — COALESCE(merchant_name, name) reads it by construction, in every
-- reader, with no flag to remember — which is what keeps one merchant per
-- identity key (engine/merchant_sql.raw_key, specs/merchant-identity.md).
-- A re-sync restating either string puts the name back and clears this.
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS merchant_name_set_aside TEXT;
-- migration 098: what the aggregator knows about the row, as columns
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS check_number      TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS payment_processor TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS location_city     TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS location_region   TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS location_address  TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS location_postal   TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS location_lat      DOUBLE PRECISION;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS location_lon      DOUBLE PRECISION;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS location_store    TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS mcc               TEXT;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS category_source   TEXT;
CREATE INDEX IF NOT EXISTS transactions_check_number
    ON transactions (tenant_id, check_number) WHERE check_number IS NOT NULL;
CREATE INDEX IF NOT EXISTS transactions_merchant ON transactions (tenant_id, merchant_id);
ALTER TABLE items ADD COLUMN IF NOT EXISTS logo TEXT;
ALTER TABLE items ADD COLUMN IF NOT EXISTS brand_color TEXT;
ALTER TABLE items ADD COLUMN IF NOT EXISTS url TEXT;

-- What a person changed a merchant's name to, and what it was before —
-- the undo journal for merchant_canonical, which keeps only the current
-- answer per raw string. Mirrors migration 095 (RLS in the block below).
CREATE TABLE IF NOT EXISTS merchant_renames (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id             BIGINT GENERATED BY DEFAULT AS IDENTITY,
    raw_merchant   TEXT NOT NULL,
    from_canonical TEXT,
    to_canonical   TEXT NOT NULL,
    at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE INDEX IF NOT EXISTS merchant_renames_at
    ON merchant_renames (tenant_id, at DESC);
-- the category rules a rename carried or set aside, for its undo
-- (migration 165)
ALTER TABLE merchant_renames ADD COLUMN IF NOT EXISTS rules JSONB;

-- LLM-sharpened merchant → category map (refines vague aggregator buckets).
CREATE TABLE IF NOT EXISTS merchant_categories (
    tenant_id        UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    merchant         TEXT NOT NULL,
    category_primary TEXT NOT NULL,
    source           TEXT NOT NULL DEFAULT 'llm',
    classified_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, merchant)
);

CREATE TABLE IF NOT EXISTS amazon_orders (
    tenant_id       UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    dedup_key       TEXT NOT NULL,
    account         TEXT NOT NULL,
    date            DATE NOT NULL,
    amount          DOUBLE PRECISION NOT NULL,
    payee           TEXT NOT NULL DEFAULT 'Amazon',
    seller          TEXT NOT NULL DEFAULT '',
    memo            TEXT NOT NULL DEFAULT '',
    category        TEXT NOT NULL DEFAULT '',
    category_source TEXT NOT NULL DEFAULT 'rules',
    order_number    TEXT NOT NULL DEFAULT '',
    is_refund       INTEGER NOT NULL,
    payment_method  TEXT NOT NULL DEFAULT '',
    -- '[]' as the default is the author saying "this column is a
    -- list"; say it to the database too. jsonb_array_elements over a
    -- row holding an object RAISES and aborts the whole statement, so
    -- one bad row would blank a query that reads every row in the
    -- household. Named to match the migration that adds it to an
    -- existing database, which then finds it already present.
    items_json      JSONB NOT NULL DEFAULT '[]'::jsonb
        CONSTRAINT amazon_orders_items_json_is_array
        CHECK (jsonb_typeof(items_json) = 'array'),
    inserted_at     TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_amazon_orders_tenant_date
    ON amazon_orders(tenant_id, date);

CREATE TABLE IF NOT EXISTS amazon_matches (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    transaction_id TEXT NOT NULL,
    dedup_key      TEXT,
    matched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, transaction_id)
);

CREATE TABLE IF NOT EXISTS amazon_summaries (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    dedup_key  TEXT NOT NULL,
    summary    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, dedup_key)
);

-- Warehouse-club receipts, pushed by a host-side collector the way Amazon
-- orders are: one row per warehouse, gas-station or online receipt with its
-- line items (item number, the register's abbreviated description,
-- department, amount) and a per-item category, plus the receipt's
-- dominant category and a one-line breakdown. The engine matches each
-- receipt to the card charge that paid for it by amount and date, so a
-- $300 warehouse run reads "groceries $180 · household $60 · apparel $60"
-- instead of one GENERAL_MERCHANDISE row. Same sign convention as
-- amazon_orders: negative = purchase, positive = refund.
CREATE TABLE IF NOT EXISTS costco_receipts (
    tenant_id       UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    dedup_key       TEXT NOT NULL,
    account         TEXT NOT NULL DEFAULT 'main',
    date            DATE NOT NULL,
    amount          DOUBLE PRECISION NOT NULL,
    receipt_type    TEXT NOT NULL DEFAULT 'warehouse',  -- warehouse | gas | online
    warehouse       TEXT NOT NULL DEFAULT '',
    category        TEXT NOT NULL DEFAULT '',            -- dominant by amount
    category_source TEXT NOT NULL DEFAULT 'rules',
    summary         TEXT NOT NULL DEFAULT '',            -- "groceries $180 · household $60"
    is_refund       INTEGER NOT NULL DEFAULT 0,
    payment_method  TEXT NOT NULL DEFAULT '',
    -- '[]' as the default is the author saying "this column is a
    -- list"; say it to the database too. jsonb_array_elements over a
    -- row holding an object RAISES and aborts the whole statement, so
    -- one bad row would blank a query that reads every row in the
    -- household. Named to match the migration that adds it to an
    -- existing database, which then finds it already present.
    items_json      JSONB NOT NULL DEFAULT '[]'::jsonb
        CONSTRAINT costco_receipts_items_json_is_array
        CHECK (jsonb_typeof(items_json) = 'array'),
    inserted_at     TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_costco_receipts_tenant_date
    ON costco_receipts(tenant_id, date);

CREATE TABLE IF NOT EXISTS costco_matches (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    transaction_id TEXT NOT NULL,
    dedup_key      TEXT,
    matched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, transaction_id),
    CONSTRAINT costco_matches_txn_fk FOREIGN KEY (tenant_id, transaction_id)
        REFERENCES transactions (tenant_id, id) ON DELETE CASCADE
);

-- Staged imports awaiting a second request (bulk plan, CSV column
-- mapping, taxdoc review) — in Postgres so any worker can finish what
-- another started, tenant-bound by RLS. One row per staged file; TTL sweep
-- + per-tenant byte budget enforced in db/staging.py.
CREATE TABLE IF NOT EXISTS import_staging (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    token      TEXT NOT NULL,
    idx        INTEGER NOT NULL DEFAULT 0,
    kind       TEXT NOT NULL,                    -- bulk | csv | taxdoc
    filename   TEXT,
    data       BYTEA,
    meta       JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, token, idx)
);

-- A folder import's frozen plan and its files, run in the background by
-- the worker (migration 179). `data` holds a file as uploaded until that
-- file has run, then NULL; one live job per household.
CREATE TABLE IF NOT EXISTS bulk_import_jobs (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id          UUID NOT NULL DEFAULT gen_random_uuid(),
    stage_token_hash TEXT NOT NULL,             -- sha256 of the analyze token
    state       TEXT NOT NULL DEFAULT 'queued'
        CONSTRAINT bulk_import_jobs_state_known CHECK (state IN
            ('queued', 'running', 'cancelling', 'cancelled', 'stopped',
             'done', 'error')),
    stop_reason TEXT,
    starter_user_id UUID,
    starter_cred    TEXT,                       -- the starting credential's fingerprint
    starter_via     TEXT,                       -- app | token
    decisions   JSONB NOT NULL,                 -- the plan, frozen at submit
    notes       JSONB NOT NULL DEFAULT '[]'::jsonb  -- outcomes settled at submit (archives)
        CONSTRAINT bulk_import_jobs_notes_is_a_list
        CHECK (jsonb_typeof(notes) = 'array'),
    total       INTEGER NOT NULL DEFAULT 0,
    done        INTEGER NOT NULL DEFAULT 0,
    rows_total  BIGINT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at  TIMESTAMPTZ,
    heartbeat_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    cancel_requested_at TIMESTAMPTZ,
    runner      UUID,                       -- the claiming worker's token (migration 210)
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, stage_token_hash)
);
CREATE UNIQUE INDEX IF NOT EXISTS bulk_import_jobs_one_live
    ON bulk_import_jobs (tenant_id)
    WHERE state IN ('queued', 'running', 'cancelling');

CREATE TABLE IF NOT EXISTS bulk_import_files (
    tenant_id  UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    job_id     UUID NOT NULL,
    file_id    INTEGER NOT NULL,                -- the staged file's idx
    filename   TEXT,
    data       BYTEA,                           -- NULL once the file has run
    size       INTEGER NOT NULL DEFAULT 0,
    state      TEXT NOT NULL DEFAULT 'pending'
        CONSTRAINT bulk_import_files_state_known CHECK (state IN
            ('pending', 'running', 'done', 'failed', 'skipped')),
    result     JSONB,
    PRIMARY KEY (tenant_id, job_id, file_id),
    FOREIGN KEY (tenant_id, job_id) REFERENCES bulk_import_jobs (tenant_id, id)
        ON DELETE CASCADE
);

-- ---------- row-level security ----------
-- The DO block applies a uniform tenant-isolation policy to every domain
-- table. oikonome_app is NOT the table owner and NOT superuser ⇒ RLS applies.
-- The setting is read through a scalar subquery so the planner evaluates it
-- ONCE per statement (an InitPlan) instead of once per row scanned — same
-- predicate, a fraction of the per-row cost on a full ledger scan
-- (migration 110 converted existing installs; keep the two in step).

-- the assistant's log of questions and answers (migration 185): one row
-- per answered question, instance-local, never exported
CREATE TABLE IF NOT EXISTS assistant_turns (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id          UUID NOT NULL DEFAULT gen_random_uuid(),
    asked_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    asked_by_id UUID,
    asked_by    TEXT NOT NULL DEFAULT '',
    question    TEXT NOT NULL,
    answer      TEXT NOT NULL,
    blocks      JSONB NOT NULL DEFAULT '[]'::jsonb
        CONSTRAINT assistant_turns_blocks_is_a_list
            CHECK (jsonb_typeof(blocks) = 'array'),
    tools_used  TEXT[] NOT NULL DEFAULT '{}',
    -- the conversation this turn belongs to: the first turn's id
    thread_id   UUID NOT NULL DEFAULT gen_random_uuid(),
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS assistant_turns_recent
    ON assistant_turns (tenant_id, asked_at DESC);
-- the thread index is migration 186's: schema.sql runs whole before the
-- pending migrations on every start, and an index on a column a
-- migration adds would fail on a database that predates it

-- a merchant-wide category write's undo, held here and handed to the
-- client as an opaque reference (migration 200): spent once, pruned by
-- the writes, instance-local, never exported. Its index is migration
-- 200's alone.
CREATE TABLE IF NOT EXISTS category_undo (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    id          UUID NOT NULL DEFAULT gen_random_uuid(),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload     JSONB NOT NULL
        CONSTRAINT category_undo_payload_is_an_object
            CHECK (jsonb_typeof(payload) = 'object'),
    used_at     TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, id)
);

-- what the cash forecast learned from history, one row per household per
-- day (migration 237): derived, never exported or restored, gone with
-- the household; the forecast's nightly step and the first build of a
-- day write it, every build reads it (engine/forecast.learned)
CREATE TABLE IF NOT EXISTS forecast_learned (
    tenant_id    UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    as_of        DATE NOT NULL,
    rule_version INTEGER NOT NULL,
    stamp        TEXT NOT NULL,
    written_by   TEXT NOT NULL DEFAULT '',
    facts        JSON NOT NULL
        CONSTRAINT forecast_learned_facts_is_an_object
            CHECK (json_typeof(facts) = 'object'),
    computed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, as_of)
);

-- what the cash forecast said each night (migration 238): one row per
-- household per local day, written once by the nightly forecast step;
-- exported and restored (restored rows are graded only against each
-- other), gone with the household (specs/forecast-grading.md)
CREATE TABLE IF NOT EXISTS forecast_nights (
    tenant_id      UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    as_of          DATE NOT NULL,
    recorded_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    model          TEXT NOT NULL,
    checking_id    TEXT NOT NULL,
    start_checking DOUBLE PRECISION NOT NULL,
    fresh          BOOLEAN NOT NULL,
    restored       BOOLEAN NOT NULL DEFAULT false,
    walks          JSONB NOT NULL
        CONSTRAINT forecast_nights_walks_is_an_object
            CHECK (jsonb_typeof(walks) = 'object'),
    pace           JSONB NOT NULL,
    inputs         JSONB,
    score          JSONB,
    PRIMARY KEY (tenant_id, as_of)
);

-- the people of a household, whom its money is for (migration 241,
-- specs/person-attribution.md); Shared is no row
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
GRANT SELECT, INSERT, UPDATE, DELETE ON household_members
    TO oikonome_app, oikonome_admin;
-- which person each tax role is, one timeline per role: each row starts a
-- period (`since` NULL from the start; `member_id` NULL no one from then)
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
CREATE UNIQUE INDEX IF NOT EXISTS member_roles_one_opening
    ON member_roles (tenant_id, role) WHERE since IS NULL;
CREATE INDEX IF NOT EXISTS member_roles_by_member
    ON member_roles (tenant_id, member_id);
GRANT SELECT, INSERT, UPDATE, DELETE ON member_roles
    TO oikonome_app, oikonome_admin;
-- the person a charge on an account belongs to by default (NULL: Shared),
-- and when that was answered (both NULL: never answered)
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS default_member_id UUID;
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS default_member_set_at TIMESTAMPTZ;

-- whose each charge is (migration 242, specs/person-attribution.md): the
-- household's rules naming people and a person's hand edits; the answer
-- is decided when read, never stored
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
    -- the first day an Amazon account's answer holds (migration 245): an
    -- order dated before it is decided as if the account were not named;
    -- NULL for every order
    starts_on  DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    CONSTRAINT person_rules_one_per_key UNIQUE (tenant_id, kind, key),
    CONSTRAINT person_rules_only_an_amazon_answer_starts
        CHECK (starts_on IS NULL OR kind = 'amazon_account')
);

GRANT SELECT, INSERT, UPDATE, DELETE ON person_rules
    TO oikonome_app, oikonome_admin;
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS people_override JSONB;
ALTER TABLE transaction_splits ADD COLUMN IF NOT EXISTS people JSONB;

-- who used a card (migration 244): the token of the cardholder a feed
-- named on a charge, and each card's tokens with the person named for
-- them (both NULL: not named yet; named_at alone: Shared on purpose)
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
GRANT SELECT, INSERT, UPDATE, DELETE ON card_users
    TO oikonome_app, oikonome_admin;

-- a person's answer about which payee a charge belongs to (migration 252,
-- specs/payee-answers.md): one row per charge, holding while the row still
-- carries the bank line and the feed name it was answered under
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
GRANT SELECT, INSERT, UPDATE, DELETE ON payee_answers
    TO oikonome_app, oikonome_admin;

-- the household's secret that file-row ids hashed over a full account
-- number are keyed with (migration 202): never exported, gone with the
-- household
CREATE TABLE IF NOT EXISTS txn_id_keys (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    secret      TEXT NOT NULL,
    PRIMARY KEY (tenant_id)
);

-- which account each source name fills (migration 207): keyed HMACs of
-- the source and of the card it spells under txn_id_keys' secret ("s:",
-- "d:"), or ("c:") a digest of a hand-made account's stored name; never
-- the name itself (sync/account_sources.py)
CREATE TABLE IF NOT EXISTS account_sources (
    tenant_id   UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    door        TEXT NOT NULL,
    source_hmac TEXT NOT NULL,
    account_id  TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, door, source_hmac, account_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS account_sources_one_account_per_source
    ON account_sources (tenant_id, door, source_hmac)
    WHERE left(source_hmac, 2) = 's:';
CREATE INDEX IF NOT EXISTS account_sources_by_account
    ON account_sources (tenant_id, account_id);

-- the transactions that last wrote a household's dated ledger rows
-- (migration 218): the Cash Flow month stamps are served again while this
-- set is unchanged (engine/reporting._fixed_month_probe). Kept by the
-- triggers below the row-security block.
CREATE TABLE IF NOT EXISTS ledger_writes (
    tenant_id UUID NOT NULL DEFAULT NULLIF(current_setting('app.tenant_id', true), '')::uuid,
    xact      XID8 NOT NULL,
    PRIMARY KEY (tenant_id, xact)
);
-- granted here, not only by migrate's blanket grant: that runs after every
-- migration, and an older database gets the triggers above from this file
-- first, while the running app keeps writing the tables they fire on
GRANT SELECT, INSERT, UPDATE, DELETE ON ledger_writes
    TO oikonome_app, oikonome_admin;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'tenant_settings','budget_snapshots','categorizer_model','items','accounts','transactions','liabilities',
        'sync_log','script_heartbeats','feedback_reports','account_links','receipts','receipt_items','bills','bill_proposals','reimbursements',
        'reimburse_flags','business_flags','transaction_notes','manual_categories','alerts_log','job_runs','job_progress',
        'holdings','crypto_holdings','networth_recorded','networth_snapshot',
        'income_annual','income_documents','income_uploads','income_upload_values',
        'merchant_canonical','merchant_renames','merchants',
        'merchant_categories','merchant_merge_proposals','amazon_orders','amazon_matches','amazon_summaries',
        'costco_receipts','costco_matches',
        'transaction_splits','activity_log','webhooks','webhook_deliveries',
        'import_staging','business_entity','entity_membership','equity_movement',
        'business_txn_class','compliance_obligation','mileage_log','vendor_1099',
        'bulk_import_jobs','bulk_import_files','assistant_turns',
        'category_undo','txn_id_keys','account_sources','ledger_writes',
        'plaid_users','forecast_learned','forecast_nights',
        'household_members','member_roles','person_rules',
        'card_users','payee_answers']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I '
            'USING (tenant_id = (SELECT NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid)) '
            'WITH CHECK (tenant_id = (SELECT NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid))', t);
    END LOOP;
END $$;

-- every write to a dated ledger table records its transaction in
-- ledger_writes (migration 218 says why; mirrored from it)
CREATE OR REPLACE FUNCTION ledger_writes_mark() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    me     xid8 := pg_current_xact_id();
    tids   uuid[];
    marked integer;
BEGIN
    IF TG_OP = 'INSERT' THEN
        tids := ARRAY(SELECT DISTINCT tenant_id FROM ledger_new);
    ELSIF TG_OP = 'DELETE' THEN
        tids := ARRAY(SELECT DISTINCT tenant_id FROM ledger_old);
    ELSE
        -- an update can move a row to another household only on the
        -- admin connection; both are marked
        tids := ARRAY(SELECT tenant_id FROM ledger_new
                      UNION SELECT tenant_id FROM ledger_old);
    END IF;
    IF cardinality(tids) = 0 THEN
        RETURN NULL;
    END IF;
    -- a restore lands its rows one statement each: once this transaction
    -- has marked these households, the rest of its statements stop here
    IF cardinality(tids) = 1 AND current_setting('oikonome.ledger_marked',
            true) = me::text || ':' || tids[1]::text THEN
        RETURN NULL;
    END IF;
    INSERT INTO ledger_writes (tenant_id, xact)
    SELECT t, me FROM unnest(tids) AS t
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS marked = ROW_COUNT;
    IF cardinality(tids) = 1 THEN
        PERFORM set_config('oikonome.ledger_marked',
                           me::text || ':' || tids[1]::text, true);
    END IF;
    IF marked > 0
       AND current_setting('transaction_isolation') = 'read committed' THEN
        DELETE FROM ledger_writes w
         USING (SELECT p.tenant_id, p.xact FROM ledger_writes p
                 WHERE p.tenant_id = ANY (tids) AND p.xact < me
                 FOR UPDATE SKIP LOCKED) prior
         WHERE w.tenant_id = prior.tenant_id AND w.xact = prior.xact;
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION ledger_writes_mark_all() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO ledger_writes (tenant_id, xact)
    SELECT id, pg_current_xact_id() FROM tenants
    ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION ledger_writes_forget() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM ledger_writes WHERE tenant_id IN (SELECT id FROM gone);
    RETURN NULL;
END $$;

DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['transactions', 'transaction_splits',
                             'manual_categories', 'reimbursements']
    LOOP
        -- one trigger per event: a trigger with transition tables may
        -- fire on one event only
        EXECUTE format(
            'CREATE OR REPLACE TRIGGER ledger_writes_mark_insert '
            'AFTER INSERT ON %I REFERENCING NEW TABLE AS ledger_new '
            'FOR EACH STATEMENT EXECUTE FUNCTION ledger_writes_mark()', t);
        EXECUTE format(
            'CREATE OR REPLACE TRIGGER ledger_writes_mark_update '
            'AFTER UPDATE ON %I '
            'REFERENCING NEW TABLE AS ledger_new OLD TABLE AS ledger_old '
            'FOR EACH STATEMENT EXECUTE FUNCTION ledger_writes_mark()', t);
        EXECUTE format(
            'CREATE OR REPLACE TRIGGER ledger_writes_mark_delete '
            'AFTER DELETE ON %I REFERENCING OLD TABLE AS ledger_old '
            'FOR EACH STATEMENT EXECUTE FUNCTION ledger_writes_mark()', t);
        EXECUTE format(
            'CREATE OR REPLACE TRIGGER ledger_writes_mark_all '
            'AFTER TRUNCATE ON %I '
            'FOR EACH STATEMENT EXECUTE FUNCTION ledger_writes_mark_all()', t);
    END LOOP;
END $$;

CREATE OR REPLACE TRIGGER ledger_writes_forget AFTER DELETE ON tenants
    REFERENCING OLD TABLE AS gone
    FOR EACH STATEMENT EXECUTE FUNCTION ledger_writes_forget();

-- merchant logos cached instance-wide (migration 099): Plaid's public
-- assets served from /api/logo so clients never fetch plaid.com themselves
CREATE TABLE IF NOT EXISTS logo_cache (
    url          TEXT PRIMARY KEY,
    content_type TEXT NOT NULL,
    bytes        BYTEA NOT NULL,
    fetched_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- control-plane key/value for operator-facing background state (the level
-- a threshold alert last fired on). Mirrors migration 061.
CREATE TABLE IF NOT EXISTS ops_state (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Plaid Hosted Link sessions on record, so the LINK webhook and a worker
-- sweep can finish one no client is polling (migration 194). Admin
-- connection only; `tenant` is named in every WHERE clause.
CREATE TABLE IF NOT EXISTS plaid_link_sessions (
    link_token      TEXT PRIMARY KEY,
    tenant          UUID NOT NULL,
    kind            TEXT NOT NULL,
    item_id         TEXT,
    manage_accounts BOOLEAN NOT NULL DEFAULT false,
    institution     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    exchanged       JSONB NOT NULL DEFAULT '{}'::jsonb,
    done_at         TIMESTAMPTZ,
    reply           JSONB,
    days_requested  INTEGER,               -- the window its link token asked for (migration 213)
    multi_item      BOOLEAN NOT NULL DEFAULT false, -- several banks in one session (migration 236)
    results_until   TIMESTAMPTZ,           -- until when Plaid can still report a bank (236)
    last_result_at  TIMESTAMPTZ,           -- when it last brought a new bank (236)
    looked_at       TIMESTAMPTZ            -- last look at Plaid once finished (236)
);
ALTER TABLE plaid_link_sessions
    ADD COLUMN IF NOT EXISTS multi_item BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE plaid_link_sessions
    ADD COLUMN IF NOT EXISTS results_until TIMESTAMPTZ;
ALTER TABLE plaid_link_sessions
    ADD COLUMN IF NOT EXISTS last_result_at TIMESTAMPTZ;
ALTER TABLE plaid_link_sessions
    ADD COLUMN IF NOT EXISTS looked_at TIMESTAMPTZ;
-- the client_id whose keys made the session's link token: every exchange
-- and removal of the session uses those keys (236)
ALTER TABLE plaid_link_sessions ADD COLUMN IF NOT EXISTS client_id TEXT;
-- the newest client poll's protocol (2 = keeps its window open on a
-- quiet answer); NULL = only older clients have looked (236)
ALTER TABLE plaid_link_sessions ADD COLUMN IF NOT EXISTS client_v SMALLINT;
CREATE INDEX IF NOT EXISTS plaid_link_sessions_open
    ON plaid_link_sessions (tenant, created_at) WHERE done_at IS NULL;

-- Plaid Items whose release failed during an erasure or reset, kept (token
-- encrypted under the master key) until the nightly retry removes them
-- (migration 194). Admin connection only.
CREATE TABLE IF NOT EXISTS plaid_release_queue (
    item_id       TEXT PRIMARY KEY,
    tenant        TEXT,
    access_token  TEXT NOT NULL,
    client_id     TEXT NOT NULL,
    secret        TEXT,
    base_url      TEXT NOT NULL,
    reason        TEXT NOT NULL,
    queued_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_try_at   TIMESTAMPTZ,
    last_error    TEXT
);

-- a hosted login-email change waits for the new mailbox (migration 196):
-- the request is recorded here and the account moves only when the link
-- mailed to the new address is followed and its button pressed.
-- Control plane, no RLS, admin-only; sha256 of the link token at rest.
CREATE TABLE IF NOT EXISTS email_change_requests (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    old_email   TEXT NOT NULL,
    new_email   TEXT NOT NULL,
    -- the credential that asked: a browser session or a phone's device
    -- token (their API-safe ids), at most one of them
    session_id  UUID,
    device_id   UUID,
    token_hash  TEXT NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ,
    -- when its confirmation mail went out; NULL when a cap withheld it
    -- (migration 197): the caps count only mail that was sent
    mail_sent_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_email_change_requests_user
  ON email_change_requests (user_id) WHERE used_at IS NULL;
