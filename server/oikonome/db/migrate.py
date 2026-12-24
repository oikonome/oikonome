"""Apply schema + migrations, bootstrap the app role. Idempotent.

Usage: python -m oikonome.db.migrate  (env: OIKONOME_ADMIN_DSN, OIKONOME_DSN)

Order: (1) advisory lock so concurrent app starts don't race, (2) ensure the
non-superuser `oikonome_app` role exists with least privilege and its
password matches OIKONOME_APP_PASSWORD (rotations take effect), (3) schema.sql
(idempotent DDL), (4) numbered migrations from migrations/ not yet recorded
in schema_migrations, (5) re-grant on all tables (new tables need grants).
"""

import os
import re
import secrets
import sys
from pathlib import Path

import psycopg
from psycopg import sql

from ..envnum import env_int
# when this install first dated OFX lines by their printed day: kept beside
# the dating rule, since each OFX import reads it too
from ..sync.feed_dates import (  # noqa: F401 (PRINTED_DAY_DATING_MIGRATIONS re-exported)
    PRINTED_DAY_DATING_MIGRATIONS, printed_day_dating_began)
from .tenancy import admin_connect

HERE = Path(__file__).parent
LOCK_KEY = 74210091  # arbitrary constant, shared by all oikonome processes


def _manifest_subject(version: str) -> str | None:
    """The real 'what changed' for a version — its commit subject from the
    build manifest (server/oikonome/version_history.tsv, the same file the
    admin console's Version-history panel reads). This is why the deploy
    'what changed' text is accurate per version instead of echoing a
    hand-set OIKONOME_VERSION_NOTE that goes stale (every deploy re-stamps
    the last string typed, so a whole run of versions ends up describing
    one of them). Returns None when the manifest lacks the version
    (unreadable file, or an image built before the version was numbered),
    so the caller falls back to the env note."""
    path = HERE.parent / "version_history.tsv"
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 4 and parts[0] == version:
                    return parts[3] or None
    except OSError:
        return None
    return None


def _deploy_summary(version: str) -> str | None:
    """What to stamp as this deployment's 'what changed'. The manifest is
    authoritative; the env note is honored ONLY when it was captured for
    this exact version (OIKONOME_VERSION_NOTE_FOR, stamped by install.sh
    next to the note). A note without a matching version marker is stale —
    a deploy path that bumps OIKONOME_VERSION without
    re-running install.sh (a compose-build deploy, say) re-serves the last
    note ever typed, so two different versions claim the same change. An
    honest blank beats a wrong answer."""
    subject = _manifest_subject(version)
    if subject:
        return subject
    note = os.environ.get("OIKONOME_VERSION_NOTE", "").strip()
    note_for = os.environ.get("OIKONOME_VERSION_NOTE_FOR", "").strip()
    if note and note_for == version:
        return note
    return None


APP_ROLE_SQL = """
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'oikonome_app') THEN
        CREATE ROLE oikonome_app LOGIN PASSWORD '{pw}';
    ELSE
        -- re-assert on every run: create-if-absent alone meant a rotated
        -- OIKONOME_APP_PASSWORD in .env never took effect on an existing
        -- database. Sent through _set_role, never as is: a password may
        -- hold any character, and must not reach a server log.
        ALTER ROLE oikonome_app WITH LOGIN PASSWORD '{pw}';
    END IF;
END $$;
"""

# the RUNTIME admin role — what app/worker get instead of the
# postgres superuser. BYPASSRLS + DML is everything the runtime admin
# paths need (cross-tenant reads, tenant/user lifecycle, control-plane
# writes the app role is column-revoked from, pg_dump); it deliberately
# CANNOT do DDL beyond its grants, create roles, or reach superuser —
# those stay in the one-shot migrate container with the real superuser.
# {attrs} is "BYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE" on a real
# superuser connection and EMPTY on the managed-PG fallback — merely
# *mentioning* NOSUPERUSER in ALTER counts as "changing the SUPERUSER
# attribute" and needs superuser (managed-provider CREATEROLE admins fail
# on the ALTER even though CREATE defaults to all the NO-attributes).
ADMIN_ROLE_SQL = """
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'oikonome_admin') THEN
        CREATE ROLE oikonome_admin LOGIN PASSWORD '{pw}' {attrs};
    ELSE
        ALTER ROLE oikonome_admin WITH LOGIN PASSWORD '{pw}' {attrs};
    END IF;
END $$;
"""



def _role_sql(conn, template: str, pw: str, **kw) -> str:
    """A role statement above with `pw` as a quoted SQL literal and its
    DO block quoted by a dollar tag the password does not hold: a
    password is any text ('$$', a quote, a backslash) and never SQL."""
    tag = "$role$"
    while tag in pw:
        tag = f"$role{secrets.token_hex(4)}$"
    lit = sql.Literal(pw).as_string(conn)
    return (template.replace("$$", tag).replace("'{pw}'", "{pw}")
            .format(pw=lit, **kw))


def _set_role(conn, template: str, pw: str, **kw) -> None:
    """Create or re-assert the role `template` names, with the password
    `pw`, keeping the clear text out of the server's log.

    A server logs the text of every statement that fails, a DO block and
    its inner statement included, and one step here is expected to fail on
    a managed server (the attributes only a superuser may name). So the
    role and its attributes go first, with no password in the statement,
    and the password follows as the verifier the server would have stored,
    worked out on this side. A provider that insists on hashing it itself
    refuses that; only then, once everything else about the statement is
    known to be allowed, is the clear text sent."""
    conn.execute(_role_sql(conn, template.replace(" PASSWORD '{pw}'", ""),
                           "", **kw))
    role = re.search(r"rolname = '(\w+)'", template).group(1)
    verifier = conn.pgconn.encrypt_password(
        pw.encode(), role.encode()).decode()
    try:
        conn.execute(_role_sql(conn, template, verifier, **kw))
        return
    except (psycopg.errors.InsufficientPrivilege, psycopg.OperationalError):
        raise
    except psycopg.DatabaseError:
        pass
    try:
        conn.execute(_role_sql(conn, template, pw, **kw))
    except psycopg.Error as e:
        # the error's own text quotes the statement
        raise RuntimeError(f"could not set the password of {role}: "
                           f"{e.diag.message_primary}") from None


# Managed-PG fallback: granting the BYPASSRLS attribute needs a
# real superuser, which managed providers don't give you.
# Equivalent access without the attribute: make oikonome_admin OWN the
# tables — an owner bypasses RLS unless the table is FORCEd (ours aren't),
# and CREATEROLE admins can grant themselves the role to hand ownership
# over. Tradeoff (documented): as owner, oikonome_admin could ALTER/DROP
# its own tables on managed PG — still no superuser, no role powers, no
# new objects. Re-run every boot so new migration tables transfer too.
ADMIN_OWNERSHIP_SQL = """
GRANT oikonome_admin TO CURRENT_USER;
-- receiving ownership requires CREATE on the schema — part
-- of the documented fallback tradeoff on managed providers
GRANT CREATE ON SCHEMA public TO oikonome_admin;
DO $$ DECLARE t text; BEGIN
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public'
    LOOP
        EXECUTE format('ALTER TABLE %I OWNER TO oikonome_admin', t);
    END LOOP;
    FOR t IN SELECT sequencename FROM pg_sequences
             WHERE schemaname = 'public'
    LOOP
        EXECUTE format('ALTER SEQUENCE %I OWNER TO oikonome_admin', t);
    END LOOP;
END $$;
"""

def _local_host(host: str | None) -> bool:
    """Is the connection local? Unix sockets report the socket directory
    (a path); TCP reports the host name/address given in the DSN."""
    return (host is None or host.startswith("/")
            or host in ("127.0.0.1", "::1", "localhost"))


# A migration whose FIRST line is this marker runs outside a transaction,
# one statement at a time. CREATE INDEX CONCURRENTLY is why the marker
# exists: it is illegal inside a transaction block, and an ordinary index
# build holds ACCESS EXCLUSIVE on the table for its whole duration — on a
# large ledger that is an outage, where a concurrent build only takes
# SHARE UPDATE EXCLUSIVE and lets the household keep working.
# The price: a failure part-way leaves the migration applied in part and
# NOT recorded, so every statement in such a file must be idempotent
# (IF NOT EXISTS / drop-then-create) and safe to re-run.
NO_TRANSACTION = "-- oikonome: no-transaction"

# Inside a no-transaction migration a statement may be preceded by
#     -- oikonome: skip-unless <query>
# and then runs only if <query> returns a row. It buys back the
# conditionality a DO block would have given (CONCURRENTLY cannot live in
# one) without a blanket try/except, which would swallow real errors.
SKIP_UNLESS = re.compile(r"^[ \t]*--[ \t]*oikonome:[ \t]*skip-unless[ \t]+(.+)$",
                         re.MULTILINE)

_DOLLAR_TAG = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


def _sql_statements(sql: str) -> list[str]:
    """Split a migration into top-level statements, each keeping the
    comments that precede it (that is where its directives live).

    A ';' inside a string literal, a comment or a dollar-quoted body
    ($$ … $$ — every DO block we write) does not split. Chunks holding
    nothing but comments are dropped. Only the no-transaction path needs
    this; ordinary migrations are still handed to the server whole.
    """
    out: list[str] = []
    raw: list[str] = []      # the text to send, comments included
    code: list[str] = []     # the same minus comments, to spot empty chunks
    i, n, tag = 0, len(sql), None
    while i < n:
        ch = sql[i]
        if tag is not None:                      # inside $tag$ … $tag$
            if sql.startswith(tag, i):
                raw.append(tag)
                code.append(tag)
                i += len(tag)
                tag = None
            else:
                raw.append(ch)
                code.append(ch)
                i += 1
            continue
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j + 1
            raw.append(sql[i:j])
            i = j
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i)
            j = n if j < 0 else j + 2
            raw.append(sql[i:j])
            i = j
            continue
        if ch == "'":
            j = i + 1
            while j < n and (sql[j] != "'" or sql.startswith("''", j)):
                j += 2 if sql.startswith("''", j) else 1
            j = min(j + 1, n)
            raw.append(sql[i:j])
            code.append(sql[i:j])
            i = j
            continue
        m = _DOLLAR_TAG.match(sql, i)
        if m:
            tag = m.group(0)
            raw.append(tag)
            code.append(tag)
            i += len(tag)
            continue
        if ch == ";":
            if "".join(code).strip():
                out.append("".join(raw))
            raw, code = [], []
            i += 1
            continue
        raw.append(ch)
        code.append(ch)
        i += 1
    if "".join(code).strip():
        out.append("".join(raw))
    return out


def _apply_no_transaction(conn: psycopg.Connection, sql: str) -> None:
    """Run a NO_TRANSACTION migration statement by statement on the
    autocommit connection. A single-statement simple query is not a
    transaction block, which is exactly what makes CONCURRENTLY legal
    here — sending the file whole would put it back inside one."""
    for stmt in _sql_statements(sql):
        guard = SKIP_UNLESS.search(stmt)
        if guard is not None:
            if conn.execute(guard.group(1).strip().rstrip(";")).fetchone() is None:
                continue
        conn.execute(stmt)


def _cut_bill_keys_and_log_names(conn) -> None:
    """Migration 208's step: the card numbers a detected bill's match key
    and identity names still spell (bills.cut_detected_keys), and those in
    the activity log's targets and the names its details quote
    (activity.cut_stored_names), cut in Python over every household. See
    the migration file for why. A first pass, on the deploy that brings
    the file: a row saved between its read and its write is skipped, and
    the log rows an old container writes while the deploy rolls are not
    seen, so `cut_bill_keys_and_log_names` takes both on every migrate."""
    import logging

    from ..engine import activity, bills
    keys = bills.cut_detected_keys(conn)
    logged = activity.cut_stored_names(conn)
    logging.getLogger("oikonome.db").info(
        "208: cut the number from %d bill key(s), %d log row(s)",
        keys, logged)


def _cut_import_file_names(conn) -> None:
    """Migration 209's step: the card numbers an import's file name still
    spells where an underscore or a comma separates the groups, cut the
    way an account id's slug reads them (card_number.cut_as_slug_reads),
    over every household. Only names holding two groups of four digits or
    a run of eight are read; each is written only if it still reads as
    read. See the migration file for why. The migrate tail runs it again
    on every migrate, for names an old container stored after it read;
    idempotent, a cut name is "…" and four digits.

    An SSN or EIN is cut from a name as it is stored (batches.create) and
    never here: the cut keeps no copy, a tax id is told from a bank's own
    numbering by shape alone, and few stored names can hold one."""
    import logging

    from ..sync import card_number
    written = 0
    for r in conn.execute(
            "SELECT tenant_id, id, filename FROM import_batches"
            " WHERE filename ~ '[0-9]{4}[^0-9A-Za-z]+[0-9]{4}|[0-9]{8}'"
            ).fetchall():
        cut = card_number.cut_as_slug_reads(r["filename"])
        if cut != r["filename"]:
            written += conn.execute(
                "UPDATE import_batches SET filename = %s WHERE tenant_id = %s"
                " AND id = %s AND filename = %s",
                (cut, r["tenant_id"], r["id"], r["filename"])).rowcount
    logging.getLogger("oikonome.db").info(
        "209: cut the number from %d import file name(s)", written)


def _follow_cut_payees(conn) -> None:
    """Migration 210's step: the settings that name a detected bill by
    its payee (bills.PAYEE_KEYED_CONFIG) moved onto the name 206's cut
    gave the bill, where 206 left them under the whole number
    (bills.follow_cut_payees). See the migration file for why."""
    import logging

    from ..engine import bills
    logging.getLogger("oikonome.db").info(
        "210: moved the bill settings of %d household(s) onto the cut name",
        bills.follow_cut_payees(conn))


# Migration 206's file: its statements are what moves a bill, its pins,
# offers and settings onto a cut name and what cuts the file rows, merchant
# names, offers and log labels beside them (203's and 204's statements
# again, then its own). Migration 215 runs them again, never a copy.
_MOVES_206 = "206_card_numbers_in_bills_offers_and_the_activity_log_are_cut.sql"

# What reads as whitespace in a number's separator and was not read by the
# grammar 203, 204 and 206 froze (they read a space, dash, dot or slash):
# a tab, a line break, a vertical tab, a form feed, a no-break space, also
# as jsonb's text spells them inside a raw document ("\t", "\u000b").
_ODD_WS = r"(?:[\t\n\v\f\r ]|\\[tnfr]|\\u000b)"
_ANY_SEP = rf"(?:[ ./-]|{_ODD_WS})"
_ODD_SEP = rf"{_ANY_SEP}{{0,2}}{_ODD_WS}{_ANY_SEP}{{0,2}}"
_SEP_RUN = rf"{_ANY_SEP}{{1,3}}"


def _odd_whitespace_selector() -> str:
    """A pattern for `~` matching a card layout (sync/card_number.py) with
    at least one of its separators holding whitespace other than a space:
    the only numbers 206's frozen cut can have left, since it is held to
    the module's cut in every other case
    (tests/test_card_number_sql_matches_python.py). Wider than the cut;
    what it selects is handed to the cut, which decides. A run of eight
    digits is not selected: 206 read every one."""
    g, o, a = r"\d{4}", _ODD_SEP, _SEP_RUN
    return "|".join((
        f"{g}{o}{g}{a}{g}{a}{g}", f"{g}{a}{g}{o}{g}{a}{g}",
        f"{g}{a}{g}{a}{g}{o}{g}",
        rf"{g}{o}\d{{6}}{a}\d{{5}}", rf"{g}{a}\d{{6}}{o}\d{{5}}"))


def _function_206(sql: str, name: str) -> re.Match:
    m = re.search(rf"CREATE OR REPLACE FUNCTION pg_temp\.{name}\(.*?\$\$;",
                  sql, re.S)
    if m is None:
        raise RuntimeError(f"{_MOVES_206}: no pg_temp.{name} to replace")
    return m


# Every stored text 206's statements select their rows by: (table, text
# expression). What follows a bill or a merchant onto its cut name (bill
# ids, the settings that name a bill, rules, 1099 marks) is reached from
# these, never selected on its own.
_SELECTED_BY_206 = (
    ("transactions", "name"), ("transactions", "merchant_name"),
    ("transactions", "merchant_name_set_aside"),
    ("transactions", "merchant_outlet"), ("transactions", "raw::text"),
    ("import_batches", "filename"),
    ("merchant_canonical", "raw_merchant"),
    ("merchant_canonical", "canonical"),
    ("merchant_renames", "raw_merchant"),
    ("merchant_renames", "from_canonical"),
    ("merchant_renames", "to_canonical"),
    ("merchant_categories", "merchant"), ("vendor_1099", "merchant"),
    ("merchants", "name"), ("bills", "payee"),
    ("bill_proposals", "payee"),
    ("bill_proposals", "evidence->>'bill_payee'"),
    ("bill_proposals", "evidence->>'description'"),
    ("activity_log", "label"), ("activity_log", "summary"),
)


def _holds_a_whitespace_joined_number(conn) -> bool:
    """Does any text 206's statements select by hold a number the odd-
    whitespace selector picks? One scan of one table per column, so its
    cost does not depend on a plan: 206's own statements join merchants to
    their rules, and on a database restored moments ago (no statistics
    yet) the planner walks that join row by row, evaluating the cut's
    patterns millions of times to write nothing."""
    sel = _odd_whitespace_selector()
    return any(
        conn.execute(f"SELECT EXISTS (SELECT 1 FROM {table} "
                     f"WHERE {expr} ~ %s) AS hit", (sel,)).fetchone()["hit"]
        for table, expr in _SELECTED_BY_206)


def cut_whitespace_joined_numbers(conn) -> int:
    """Migration 215's cut: 206's statements run again, as written, with
    the two definitions they cut and select by replaced — `cut_numbers`
    by the module's cut (card_number.sql_cut_function, which reads any
    whitespace as a space) and `may_hold_number` by a selector matching
    only a number a tab, a line break or a no-break space joins. Every
    statement of 206 already writes only rows its selector picks and its
    cut changes, so on text holding no such number each one is one scan
    that writes nothing, and the SQL cut is fed only the rows that hold
    one. Then 208's step (bills.cut_detected_keys, which follows the
    settings 210 moves, and activity.cut_stored_names), whose cut is the
    module's own in Python. The statements run only when some stored
    text holds such a number (_holds_a_whitespace_joined_number), and then
    on fresh statistics. Returns the rows written."""
    from ..engine import activity, bills
    from ..sync import card_number
    if not _holds_a_whitespace_joined_number(conn):
        return bills.cut_detected_keys(conn) + activity.cut_stored_names(conn)
    conn.execute("ANALYZE " + ", ".join(sorted(
        {t for t, _ in _SELECTED_BY_206}
        | {"tenant_settings", "manual_categories"})))
    sql = (HERE / "migrations" / _MOVES_206).read_text()
    cut_fn = _function_206(sql, "cut_numbers")
    sql = sql[:cut_fn.start()] + card_number.sql_cut_function() + sql[cut_fn.end():]
    sel_fn = _function_206(sql, "may_hold_number")
    selector = ("CREATE OR REPLACE FUNCTION pg_temp.may_hold_number(v text)\n"
                "RETURNS boolean LANGUAGE sql IMMUTABLE AS $$\n"
                "    SELECT v ~ '"
                + _odd_whitespace_selector().replace("'", "''") + "'\n$$;")
    sql = sql[:sel_fn.start()] + selector + sql[sel_fn.end():]
    written = 0
    for stmt in _sql_statements(sql):
        cur = conn.execute(stmt)
        # a CREATE TABLE … AS reports the rows it selected, not rows written
        if cur.rowcount > 0 and not _strip_comments(
                stmt).lstrip().upper().startswith("CREATE"):
            written += cur.rowcount
    written += bills.cut_detected_keys(conn)
    written += activity.cut_stored_names(conn)
    return written


def _strip_comments(stmt: str) -> str:
    return "\n".join(line.split("--")[0] for line in stmt.splitlines())


def _cut_whitespace_joined_numbers(conn) -> None:
    """Migration 215's step (cut_whitespace_joined_numbers). See the
    migration file for why."""
    import logging
    logging.getLogger("oikonome.db").info(
        "215: cut %d stored value(s) whose number a tab or a no-break "
        "space joins", cut_whitespace_joined_numbers(conn))


# the raw keys of a bill that hold a date, top level and in recurrence
_BILL_DATE_KEYS = ("dueOn", "lastDueOn")
_RECURRENCE_DATE_KEYS = ("endOn", "dueOn")


def _readable_bill_dates(raw: dict, due_on) -> dict:
    """`raw` with every date key bills.stored_date cannot read dropped (a
    null stays: it means no date yet) and dueOn taken from `due_on` where
    it is then missing, as restore.clean_bill_raw and the bills pass
    shape an archived bill. A copy; `raw` is not changed."""
    from ..engine import bills

    def bad(d: dict, key: str) -> bool:
        return (key in d and d[key] is not None
                and bills.stored_date(d[key]) is None)
    out = {k: v for k, v in raw.items() if not (
        k in _BILL_DATE_KEYS and bad(raw, k))}
    rec = out.get("recurrence")
    if isinstance(rec, dict) and any(bad(rec, k)
                                     for k in _RECURRENCE_DATE_KEYS):
        out["recurrence"] = {k: v for k, v in rec.items() if not (
            k in _RECURRENCE_DATE_KEYS and bad(rec, k))}
    due = bills.stored_date(due_on)
    if due is not None and not out.get("dueOn"):
        out["dueOn"] = due.isoformat()
    return out


def drop_unreadable_bill_dates(conn) -> int:
    """Migration 216's work over every bill `conn` sees (see
    _readable_bill_dates). The bills table is one row per series, so it
    is read whole; a row is written only if its dates change, and only if
    it still reads as it was read, so a save landing between the two is
    never overwritten. Idempotent. Returns the bills written."""
    from ..engine.compat import jsonb
    written = 0
    for r in conn.execute(
            "SELECT tenant_id, id, raw, due_on FROM bills"
            " WHERE jsonb_typeof(raw) = 'object'").fetchall():
        new = _readable_bill_dates(r["raw"], r["due_on"])
        if new == r["raw"]:
            continue
        written += conn.execute(
            "UPDATE bills SET raw = %s::jsonb WHERE tenant_id = %s"
            " AND id = %s AND raw = %s::jsonb",
            (jsonb(new), r["tenant_id"], r["id"], jsonb(r["raw"]))).rowcount
    return written


def _drop_unreadable_bill_dates(conn) -> None:
    """Migration 216's step (drop_unreadable_bill_dates). See the
    migration file for why."""
    import logging
    logging.getLogger("oikonome.db").info(
        "216: dropped the unreadable dates of %d bill(s)",
        drop_unreadable_bill_dates(conn))


def _mark_printed_day_ofx_rows(conn) -> None:
    """Migration 220's step (ofximport.mark_printed_day_rows from the
    moment printed-day dating began). See the migration file for why."""
    import logging
    from ..sync import ofximport
    since = printed_day_dating_began(conn)
    n = ofximport.mark_printed_day_rows(conn, since) if since else 0
    logging.getLogger("oikonome.db").info(
        "220: %d OFX row(s) noted as dated by the printed day", n)


# A migration whose stored text is changed in Python, by file name: the
# step runs in the same transaction as the file, right after it, so the
# file is recorded only once the step has landed, and a step that fails
# leaves the migration pending for the next run. The step is given the
# migrate's own connection, which sees every household (the superuser, or
# on managed PG a member of the role that owns every table). Card numbers
# are cut this way (sync/card_number.py): the SQL cut is slow per byte on
# text dense with digits, and a migration never feeds stored text to it.
# A step runs once, and the app serves while it runs, so a cut that must
# hold for rows written later (or written past the step) is also a pass
# every migrate runs, as `cut_bill_keys_and_log_names` is for 208. Only
# the product's own files have steps: an add-on's file of the same name
# is another migration.
PYTHON_STEPS = {
    "208_card_numbers_in_bill_keys_and_log_names_are_cut.sql":
        _cut_bill_keys_and_log_names,
    "209_card_numbers_in_import_file_names_are_cut.sql":
        _cut_import_file_names,
    "210_payee_keyed_settings_follow_a_cut_bill_name.sql":
        _follow_cut_payees,
    "215_card_numbers_joined_by_any_whitespace_are_cut.sql":
        _cut_whitespace_joined_numbers,
    "216_bill_dates_that_do_not_read_as_dates_are_dropped.sql":
        _drop_unreadable_bill_dates,
    "220_ofx_rows_dated_by_the_printed_day_say_so.sql":
        _mark_printed_day_ofx_rows,
}


def _apply_dir(conn, mig_dir, done: set, applied: list) -> None:
    for f in sorted(mig_dir.glob("*.sql")) if mig_dir.exists() else []:
        if f.name in done:
            continue
        sql = f.read_text()
        step = (PYTHON_STEPS.get(f.name)
                if mig_dir.resolve() == (HERE / "migrations").resolve()
                else None)
        if step is not None and sql.lstrip().startswith(NO_TRANSACTION):
            raise RuntimeError(f"{f.name}: a Python step needs a transaction")
        if sql.lstrip().startswith(NO_TRANSACTION):
            # recorded only once every statement landed; a failed run
            # leaves nothing recorded and is fixed by re-running
            # migrate, which is why these files are idempotent
            _apply_no_transaction(conn, sql)
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)",
                         (f.name,))
        else:
            with conn.transaction():
                conn.execute(sql)
                if step is not None:
                    step(conn)
                conn.execute(
                    "INSERT INTO schema_migrations (name) VALUES (%s)",
                    (f.name,))
        applied.append(f.name)


# schema.sql runs on EVERY start, pending migrations or not, and it is one
# implicit transaction whose `ALTER TABLE … ADD COLUMN IF NOT EXISTS` lines
# take ACCESS EXCLUSIVE on the ledger tables before they find the column
# already there. Queued behind one long read, that request blocks every
# read that arrives after it — the whole app stalls for as long as the
# slowest report runs. So it asks politely first: each attempt gives up
# after a short lock wait (the transaction rolls back whole, nothing is
# half-applied) and steps aside before trying again, which caps what a
# reader can be held up by at one short wait. Only when every polite
# attempt has failed does the last one wait as long as it takes — a start
# must still finish.
SCHEMA_LOCK_TIMEOUT_MS = env_int("OIKONOME_MIGRATE_LOCK_TIMEOUT_MS", 2000,
                                 lo=1)
SCHEMA_LOCK_ATTEMPTS = env_int("OIKONOME_MIGRATE_LOCK_ATTEMPTS", 30, lo=1)
SCHEMA_LOCK_BACKOFF_S = 1.0


def _apply_schema(conn, sql: str, sleep=None) -> None:
    import time
    sleep = sleep or time.sleep
    for _ in range(max(0, SCHEMA_LOCK_ATTEMPTS)):
        conn.execute("SELECT set_config('lock_timeout', %s, false)",
                     (f"{SCHEMA_LOCK_TIMEOUT_MS}ms",))
        try:
            conn.execute(sql)
            return
        except psycopg.errors.LockNotAvailable:
            sleep(SCHEMA_LOCK_BACKOFF_S)
        finally:
            conn.execute("RESET lock_timeout")
    conn.execute(sql)


# The oldest PostgreSQL server the schema, the migrations and the runtime
# queries work on. They use functions added in 16 (pg_input_is_valid), and a
# function an older server lacks fails when its statement is parsed — so on
# an older external server the migrations would stop part-way with a bare
# "function does not exist" and the app would never start. The bundled
# database is always new enough; an external one is checked before anything
# is changed.
MIN_SERVER_VERSION_NUM = 160000


def _require_server_version(conn) -> None:
    num = int(conn.execute(
        "SELECT current_setting('server_version_num')::int AS v"
    ).fetchone()["v"])
    if num < MIN_SERVER_VERSION_NUM:
        shown = conn.execute(
            "SELECT current_setting('server_version') AS v").fetchone()["v"]
        print(f"Oikonome needs PostgreSQL {MIN_SERVER_VERSION_NUM // 10000} "
              f"or newer; the database server at {conn.info.host!r} runs "
              f"{shown}. Nothing was changed. Upgrade the server (or point "
              "OIKONOME_DB_HOST at a newer one) and start again.",
              file=sys.stderr)
        raise SystemExit(1)


def run(admin_dsn: str | None = None) -> list[str]:
    applied = []
    conn = admin_connect(admin_dsn)
    try:
        _require_server_version(conn)
    except BaseException:
        conn.close()
        raise
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
    try:
        pw = os.environ.get("OIKONOME_APP_PASSWORD")
        if pw is None:
            # the 'apppass' fallback exists for LOCAL dev only (it matches
            # tenancy.APP_DSN's localhost default; compose marks the var
            # required, so containers never land here). ALTERing the app
            # role on a non-local database to a publicly known password
            # is never right — refuse instead of doing it silently.
            if not _local_host(conn.info.host):
                print("OIKONOME_APP_PASSWORD is not set and the database "
                      f"host ({conn.info.host!r}) is not local — refusing "
                      "to default the app role password to 'apppass'. Set "
                      "OIKONOME_APP_PASSWORD and re-run.", file=sys.stderr)
                raise SystemExit(1)
            pw = "apppass"
        _set_role(conn, APP_ROLE_SQL, pw)
        apw = os.environ.get("OIKONOME_ADMIN_PASSWORD")
        if apw is None:
            # same doctrine as the app role above: 'adminpass' is a LOCAL
            # dev fallback only — never silently weaken a remote database
            if not _local_host(conn.info.host):
                print("OIKONOME_ADMIN_PASSWORD is not set and the database "
                      f"host ({conn.info.host!r}) is not local — refusing "
                      "to default the runtime-admin role password. Set "
                      "OIKONOME_ADMIN_PASSWORD and re-run.", file=sys.stderr)
                raise SystemExit(1)
            apw = "adminpass"
        admin_owns = False
        try:
            _set_role(
                conn, ADMIN_ROLE_SQL, apw,
                attrs="BYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE")
        except psycopg.errors.InsufficientPrivilege:
            # managed PG: no superuser to grant BYPASSRLS — fall back to
            # table ownership (see ADMIN_OWNERSHIP_SQL)
            _set_role(conn, ADMIN_ROLE_SQL, apw, attrs="")
            admin_owns = True
        _apply_schema(conn, (HERE / "schema.sql").read_text())
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
        done = {r["name"] for r in conn.execute(
            "SELECT name FROM schema_migrations").fetchall()}
        # the product's own migrations first, then each installed add-on's
        # directory; one ledger records them all by file name, so an add-on
        # that ships a file the database already saw applies nothing
        from .. import ext
        for mig_dir in [HERE / "migrations", *ext.migration_dirs()]:
            _apply_dir(conn, mig_dir, done, applied)
        # deployment history (admin console): stamp each version the FIRST
        # time migrate sees it — re-running the same version (compose
        # restarts re-run migrate) never duplicates the row
        version = os.environ.get("OIKONOME_VERSION", "dev")
        summary = _deploy_summary(version)
        last = conn.execute("SELECT version FROM deployments "
                            "ORDER BY id DESC LIMIT 1").fetchone()
        if last is None or last["version"] != version:
            conn.execute(
                "INSERT INTO deployments (version, migrations, summary) "
                "VALUES (%s, %s, %s)", (version, len(applied), summary))
        # Once a later image's manifest knows a version's real subject,
        # correct any row whose summary disagrees. Idempotent; versions the manifest doesn't
        # know (e.g. 'dev') are left alone.
        for row in conn.execute(
                "SELECT id, version, summary FROM deployments").fetchall():
            real = _manifest_subject(row["version"])
            if real and row["summary"] != real:
                conn.execute("UPDATE deployments SET summary = %s "
                             "WHERE id = %s", (real, row["id"]))
        conn.execute(
            "GRANT USAGE ON SCHEMA public TO oikonome_app;"
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public"
            " TO oikonome_app;"
            "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO oikonome_app;"
            "REVOKE INSERT, UPDATE, DELETE ON tenants FROM oikonome_app;"
            # control-plane tables have no RLS, so an injected
            # UPDATE is global. The app's whole legitimate UPDATE surface
            # on users is password_hash (change/reset) + totp_secret
            # (enroll/disable) — column-scope the grant so email rewrite,
            # role promotion, cross-tenant re-parenting and verified_at
            # forgery are permission errors even under SQL injection.
            # Residual, accepted: password_hash itself must stay writable
            # (a GUC-gated trigger wouldn't help — injected SQL can call
            # set_config() in the same query); closing that means
            # SECURITY DEFINER auth functions, deferred as invasive.
            "REVOKE UPDATE ON users FROM oikonome_app;"
            # totp_last_counter is the TOTP replay defense —
            # the app stamps it on each accepted code; a monotonically
            # increasing counter is not an escalation surface
            "GRANT UPDATE (password_hash, totp_secret, totp_last_counter)"
            " ON users TO oikonome_app;"
            # same column-scoping for the other control-plane
            # tables (no RLS ⇒ an injected write is global). The app's
            # whole legitimate UPDATE surface is timestamps/counters —
            # scope to exactly those columns so an injected UPDATE can't
            # re-point sessions.user_id (session takeover), rewrite
            # api_tokens.token_hash, or promote invites.role. DELETE is
            # revoked where no code path deletes (api_tokens are revoked
            # via revoked_at; password_resets via used_at).
            # Accepted residual: INSERT into
            # sessions/api_tokens must stay grantable — login and token
            # mint run as the app role — so injected SQL could still
            # forge rows; closing that means SECURITY DEFINER auth
            # functions, deferred as invasive.
            # The Plaid Item ledger is APPEND-ONLY: it counts every Item
            # ever created and must be monotonic, so the app role may only
            # insert and read.
            "REVOKE UPDATE, DELETE ON plaid_item_ledger FROM oikonome_app;"
            "REVOKE UPDATE, DELETE ON api_tokens FROM oikonome_app;"
            "GRANT UPDATE (last_used_at, revoked_at) ON api_tokens"
            " TO oikonome_app;"
            "REVOKE UPDATE, DELETE ON password_resets FROM oikonome_app;"
            "GRANT UPDATE (used_at) ON password_resets TO oikonome_app;"
            # the cooling-off factor reset is stamped, never re-pointed: an
            # injected UPDATE must not move a landed request onto another
            # user_id or pull lands_at forward
            "REVOKE UPDATE, DELETE ON factor_resets FROM oikonome_app;"
            "GRANT UPDATE (cancelled_at, cancel_reason, consumed_at) "
            "ON factor_resets TO oikonome_app;"
            "REVOKE UPDATE ON invites FROM oikonome_app;"
            "GRANT UPDATE (used_at) ON invites TO oikonome_app;"
            # elevated_at is the "sudo" window stamp (migration 116):
            # a timestamp the app writes on its own row after a proof, and
            # elevated_passkey_id (migration 120) says which passkey the
            # proof was. Residual, accepted under the doctrine above:
            # injected SQL that can already forge a session row can stamp
            # one too — and the id only ever SPARES a key from eviction,
            # so a forged one costs at most an unevicted passkey.
            "REVOKE UPDATE ON sessions FROM oikonome_app;"
            "GRANT UPDATE (last_seen, expires_at, elevated_at,"
            " elevated_passkey_id) ON sessions"
            " TO oikonome_app;"
            "REVOKE UPDATE ON passkeys FROM oikonome_app;"
            "GRANT UPDATE (sign_count, last_used) ON passkeys"
            " TO oikonome_app;"
            # invites are minted by the OPERATOR (admin role via
            # the CLI) — the app role only reads and burns them, so
            # injected SQL can't mint itself a signup invite.
            # email_verifications mirrors password_resets: the app mints
            # tokens (INSERT) but can only burn, never rewrite or delete.
            # signup_reclaims is ADMIN-ONLY: it holds the token that
            # hands an address to whoever clicks.
            # Signup and the reclaim door both already run on the admin
            # connection (they create tenants), so the app role needs
            # nothing here — not even SELECT.
            "REVOKE ALL ON signup_reclaims FROM oikonome_app;"
            "REVOKE ALL ON email_change_reverts FROM oikonome_app;"
            # Hosted Link add sessions and the queue of Items whose release
            # failed mid-erasure: admin-connection tables (hashed public
            # tokens, master-key-encrypted access tokens) the app role
            # never reads
            "REVOKE ALL ON plaid_link_sessions FROM oikonome_app;"
            "REVOKE ALL ON plaid_release_queue FROM oikonome_app;"
            # a pending login-email change: its link moves the account,
            # so the app role may read that one is pending and whether its
            # link was mailed (the settings card, on /api/me's pooled
            # connection) and never the token, nor write anything
            "REVOKE ALL ON email_change_requests FROM oikonome_app;"
            "GRANT SELECT (id, user_id, old_email, new_email, session_id,"
            " device_id, created_at, expires_at, used_at, mail_sent_at)"
            " ON email_change_requests TO oikonome_app;"
            "REVOKE INSERT, UPDATE, DELETE ON signup_invites"
            " FROM oikonome_app;"
            "GRANT UPDATE (used_at, used_by_tenant) ON signup_invites"
            " TO oikonome_app;"
            "REVOKE UPDATE, DELETE ON email_verifications"
            " FROM oikonome_app;"
            "GRANT UPDATE (used_at) ON email_verifications TO oikonome_app;"
            # Spam-defense tables (migration 060): the check + refresh run on
            # the ADMIN connection only, so the app role gets nothing — an
            # injected app-role write can't seed a known-good domain to slip a
            # spam address past the intake gate, nor scrub the drop log.
            "REVOKE ALL ON spam_domains_public, spam_domains_blocked,"
            " spam_addresses_blocked, spam_reputation_cache, blocklist_meta,"
            " spam_drops FROM oikonome_app;"
            # email_delivery_state (migration 073) is READ by the
            # app role and WRITTEN only by admin. The asymmetry is the
            # point: a row here PAUSES an address's scheduled mail, so an
            # injected app-role INSERT would be a way to silence another
            # household's verdict email — while reading one exposes nothing
            # the app role cannot already see on `users`. Reads are on the
            # hot path (/api/me, every page load) and must come off the
            # pooled app connection; admin_connect opens a fresh unpooled
            # connection per call and has no business there.
            "REVOKE ALL ON email_delivery_state FROM oikonome_app;"
            "GRANT SELECT ON email_delivery_state TO oikonome_app;"
            # recipient_invites (migration 074) is admin-only in
            # BOTH directions — the app role gets nothing at all. An
            # `accepted_at` row is what makes a household's balances and
            # spending flow to an address, so an injected app-role INSERT
            # would be an exfiltration channel that needs no session and no
            # password; and the read side is one query on the Settings page,
            # nowhere near a hot path, so there is no cost to keeping it on
            # admin_connect too. `email_recipients` in tenant_settings stays
            # app-writable: after this, writing config PROPOSES a recipient
            # and only an accepted invite enrols one.
            "REVOKE ALL ON recipient_invites FROM oikonome_app;"
            # logo_cache (migration 099) is a global, tenant-free store of
            # fetched merchant logos, and the app role reads AND writes it.
            # The write grant is deliberate: /api/logo is a per-ledger-row
            # hot path that must run on the pooled app connection, it needs
            # DELETE to hold the cache to its caps, and the exposure is
            # bounded — the URL must be one of Plaid's two logo hosts, the
            # route requires a session, the body must be a PNG under
            # 512 KB, and the table holds no tenant data. The residual (an
            # injected app-role write could plant an image other households
            # would then be served) is worth less than a fresh superuser
            # connection per row.
            "GRANT SELECT, INSERT, UPDATE, DELETE ON logo_cache"
            " TO oikonome_app;"
            # schema_migrations is written by migrate alone (admin role);
            # the app only reads it (doctor, /api/setup-status)
            "REVOKE INSERT, UPDATE, DELETE ON schema_migrations"
            " FROM oikonome_app;"
            # the admin console runs entirely on admin_connect —
            # the app role gets NOTHING, so injected SQL can't forge an
            # operator session or scrub the audit trail
            "REVOKE ALL ON admin_sessions, admin_audit FROM oikonome_app;"
            # same for the operator passkeys and their challenges /
            # step-up tickets — an injected app-role write must not be able
            # to enrol a console credential or mint a step-up ticket.
            "REVOKE ALL ON admin_credentials, admin_challenges"
            " FROM oikonome_app;"
            # recovery codes are MINTED server-side on the admin
            # connection (enrollment); the app role reads + burns (used_at)
            # at login but can't INSERT/DELETE its own codes.
            "REVOKE INSERT, DELETE ON recovery_codes FROM oikonome_app;"

            # deployment history is written by migrate alone (admin role);
            # the app role only reads (console renders on admin anyway)
            "REVOKE INSERT, UPDATE, DELETE ON deployments FROM oikonome_app;"
            # infra metrics are written by the worker sampler and
            # read by the console — both on the admin connection. The app
            # role must not be able to fake or scrub the stress history.
            "REVOKE INSERT, UPDATE, DELETE ON infra_metrics"
            " FROM oikonome_app;"
            "REVOKE UPDATE ON recovery_codes FROM oikonome_app;"
            "GRANT UPDATE (used_at) ON recovery_codes TO oikonome_app;"
            # device_tokens are the mobile twin of sessions — same access
            # as a browser session, so the same shape of grant: the app
            # touches idle deadlines, the native push routing and the
            # revocation stamp; an injected UPDATE must not be able to
            # re-point user_id/tenant_id (session takeover) or rewrite
            # token_hash. Nothing deletes a device row (revoked_at keeps
            # the audit trail).
            "REVOKE UPDATE, DELETE ON device_tokens FROM oikonome_app;"
            "GRANT UPDATE (last_seen, expires_at, push_token, push_platform,"
            " push_updated, push_dead_at, revoked_at, elevated_at,"
            " elevated_passkey_id)"
            " ON device_tokens TO oikonome_app;"
            # widget_tokens hang off a device row: the app mints, stamps
            # last_seen and revokes; an injected UPDATE must not re-parent
            # one onto another device or user (it would then outlive the
            # revocation of the phone that minted it).
            "REVOKE UPDATE, DELETE ON widget_tokens FROM oikonome_app;"
            "GRANT UPDATE (last_seen, revoked_at) ON widget_tokens"
            " TO oikonome_app;"
            # login_unlocks is the lockout-exemption table: an injected
            # UPDATE that re-parents a row to another user_id, or rewrites
            # token_hash to a known value, hands the attacker a working
            # bypass link. The app mints (INSERT), burns older links and
            # follows/consumes/refunds — timestamps only. (expires_at stays
            # writable: whoever can UPDATE it can already INSERT a fresh
            # row, so scoping it out would protect nothing.)
            "REVOKE UPDATE ON login_unlocks FROM oikonome_app;"
            "GRANT UPDATE (used_at, unlocked_until, consumed_at, refunded_at,"
            " expires_at) ON login_unlocks TO oikonome_app;"
            # broadcast is the site-wide banner every signed-in user's
            # /api/me renders; it is set/cleared by the console and the
            # maintenance-reboot choreography, both on admin. The app
            # role only reads it — an injected write must not be able to
            # put arbitrary text (or a countdown) in front of every user.
            "REVOKE INSERT, UPDATE, DELETE ON broadcast FROM oikonome_app;"
            # ops_state (capacity alert transitions) is written by the
            # watcher on admin; the app has no business writing it.
            "REVOKE INSERT, UPDATE, DELETE ON ops_state FROM oikonome_app;"
            # push_vapid holds the instance's web-push signing key. The
            # app role bootstraps it (INSERT … ON CONFLICT DO NOTHING on
            # first use — a singleton, so once present an INSERT is a
            # no-op) and reads it; only rotate-master-key rewrites it, on
            # admin. Revoking UPDATE means injected SQL cannot swap in a
            # key it knows and sign pushes as this instance.
            "REVOKE UPDATE, DELETE ON push_vapid FROM oikonome_app;"
            # support_consents: the tenant grants (INSERT) and revokes
            # (revoked_at) support access; expires_at / tenant_id /
            # granted_by are set once and never rewritten, so an injected
            # UPDATE cannot extend a window or move a consent onto another
            # tenant. Nothing deletes a consent (audit).
            "REVOKE UPDATE, DELETE ON support_consents FROM oikonome_app;"
            "GRANT UPDATE (revoked_at) ON support_consents TO oikonome_app;"
            # push_subscriptions and webauthn_challenges keep full DML: the
            # subscribe upsert legitimately re-parents a row (same browser,
            # proof of possession) and challenges are minted/burned by the
            # app; neither carries anything an injected write could turn
            # into access.
            # the runtime-admin role gets full DML everywhere
            # (BYPASSRLS attribute rides on the role itself) — but none of
            # the app-role REVOKEs above apply to it, and it gets no DDL.
            "GRANT USAGE ON SCHEMA public TO oikonome_admin;"
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA"
            " public TO oikonome_admin;"
            "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public"
            " TO oikonome_admin;")
        # an installed add-on narrows the app role's reach on its own tables
        from .. import ext
        for _sql in ext.grant_sql():
            conn.execute(_sql)
        if admin_owns:
            conn.execute(ADMIN_OWNERSHIP_SQL)
        _encrypt_cp_secrets(conn)
        key_numbered_file_rows(conn, pw)
        cut_bill_keys_and_log_names(conn, pw)
        # 209's cut again on every migrate: a name an old container stored
        # while the deploy rolled, after the step read, would keep its number.
        # A row an open import holds is left for the next migrate rather
        # than holding up the boot.
        try:
            conn.execute("SET lock_timeout = '2s'")
            _cut_import_file_names(conn)
        except Exception:                                   # noqa: BLE001
            import logging
            logging.getLogger("oikonome.db").warning(
                "could not cut card numbers from import file names",
                exc_info=True)
        finally:
            conn.execute("RESET lock_timeout")
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        conn.close()
    return applied


def key_numbered_file_rows(conn, app_password: str) -> int:
    """Move, in every household that has them, each hand-made account
    whose id spells a full account number onto one that keeps the last
    four, re-hashing its rows under the new id, and cut the number from
    every adoption record that names it in full (sync/base.
    rekey_numbered_accounts); cut a number typed in groups from every
    hand-made account's stored names (base.mask_manual_account_names);
    then re-id the file rows whose id may still
    hash a full account number — on a split account migration 199 moved
    without them, or imported while the row's name still held one
    (base.key_file_import_ids; migration 202 made the table their secret
    lives in) — and carry any record a move left naming a row by its old
    id (base.carry_stale_mentions). Last, after the names are cut and never
    before (a name row taken earlier would digest a whole card number),
    make the household's stored-name rows true (account_sources.backfill):
    migration 207 took one over every hand-made name as it stood, before
    the cut, and that digest of a whole card number would ride every
    export; a row an archive or a move left naming a name its account no
    longer stores is dropped, and a missing one written.

    Python, so it cannot be a .sql migration, and it must run as the
    household: the rows move through the same carry every other id move
    uses, which leans on row-level security, and the secret is minted
    under the household's own key. So each household with work — found
    with one query over all of them on this connection — gets a
    connection of its own as the app role, whose password this run has
    just set. The move happens under the household's sync lock, as every
    file import and restore writes under it: a migrate runs while the app
    still serves, and a row moved under an import that had just looked it
    up would be written again under its old id beside its new one, for
    good. A household whose lock is held is tried once more after the
    pass, then logged and left. Runs on every
    migrate and moves nothing once done, so a household left or failed
    here is taken again by the next one; a failure never stops the
    migrate. A household whose masked names all hash as masked is still
    visited (the query cannot recompute a sha1), and the visit moves
    nothing. Returns the rows moved."""
    import logging

    from psycopg.conninfo import make_conninfo

    from ..sync import account_sources, base, mx
    from . import tenancy
    log = logging.getLogger("oikonome.db")
    try:
        rows = {str(r["tenant_id"]) for r in conn.execute(
            "SELECT DISTINCT tenant_id FROM ("
            + base.NUMBERED_FILE_ROWS_SQL + ") x",
            base.NUMBERED_FILE_ROWS_ARGS).fetchall()}
        # an account still under an id that spells a full number, or an
        # adoption record naming one in full: the account moves and its
        # rows are re-hashed before anything is keyed
        rows |= {str(r["tenant_id"]) for r in conn.execute(
            "SELECT tenant_id FROM accounts WHERE id ~ %(n)s"
            " UNION SELECT tenant_id FROM account_adoptions"
            "  WHERE old_account_id ~ %(n)s",
            {"n": base.NUMBERED_MANUAL_ID_PATTERN}).fetchall()}
        # a hand-made account whose stored names still spell a number
        # (read as the name rows read it, base.NUMBERED_NAMES_WHERE)
        rows |= {str(r["tenant_id"]) for r in conn.execute(
            "SELECT DISTINCT tenant_id FROM accounts WHERE "
            + base.NUMBERED_NAMES_WHERE,
            {"p": base.NUMBERED_NAME_PATTERN}).fetchall()}
        # a bank feed's account names stored before they were cut
        feed_names = {str(r["tenant_id"]) for r in conn.execute(
            "SELECT DISTINCT tenant_id FROM accounts WHERE "
            + base.FEED_NAMES_WHERE,
            {"p": base.FEED_NAME_PATTERN}).fetchall()}
        # records MX sent, stored before only listed fields were kept
        mx_raws = {str(r["tenant_id"]) for r in conn.execute(
            mx.UNLISTED_TENANTS_SQL, mx.STORED_RAW_ARGS).fetchall()}
        mentions = {str(r["tenant_id"]) for r in conn.execute(
            base.STALE_MENTION_TENANTS_SQL, base.MENTION_ARGS).fetchall()}
        # a stored-name row to drop or to write: made true in the
        # household's own visit, under its lock like every other pass
        # here, so a purge or restore in flight never has one recreated
        # or dropped under it
        name_rows = {str(r["tenant_id"]) for r in conn.execute(
            account_sources.UNTRUE_TENANTS_SQL,
            {"p": base.NUMBERED_NAME_PATTERN}).fetchall()}
    except Exception:                                       # noqa: BLE001
        log.warning("could not look for file rows to re-id", exc_info=True)
        return 0
    if not (rows or mentions or name_rows or feed_names or mx_raws):
        return 0
    dsn = make_conninfo(
        conn.info.dsn, user="oikonome_app", password=app_password)
    moved = 0

    def visit(tid: str, last: bool) -> bool:
        """One household's pass; False when its lock was held."""
        nonlocal moved
        try:
            tconn = tenancy.tenant_connect(tid, dsn)
        except Exception:                                   # noqa: BLE001
            log.warning("re-id of file rows: no connection for household "
                        "%s", tid, exc_info=True)
            return True
        try:
            with base.tenant_sync_lock(tconn, tid) as held:
                if not held:
                    if last:
                        log.warning("re-id of file rows: household %s is "
                                    "syncing, importing or restoring; the "
                                    "next migrate takes it", tid)
                    return False
                if tid in rows:
                    # one pass: the numbered accounts move with their rows
                    # re-hashed, full adoption records are cut the same
                    # way (both in rekey_numbered_accounts), and only then
                    # is what no re-hash could reach keyed
                    base.rekey_numbered_accounts(tconn)
                    base.mask_manual_account_names(tconn)
                    moved += base.key_file_import_ids(tconn)
                elif tid in mentions:
                    base.carry_stale_mentions(tconn)
                if tid in feed_names:
                    base.cut_feed_account_names(tconn)
                if tid in mx_raws:
                    mx.cut_stored_raws(tconn)
                account_sources.backfill(tconn)
        except Exception:                                   # noqa: BLE001
            log.warning("re-id of file rows failed for household %s", tid,
                        exc_info=True)
        finally:
            tconn.close()
        return True

    # a household whose sync or restore held the lock at its turn is
    # usually free by the end of the pass, so it is tried once more then
    # rather than left until the next deploy
    busy = [tid for tid in sorted(rows | mentions | name_rows | feed_names
                               | mx_raws)
            if not visit(tid, last=False)]
    for tid in busy:
        visit(tid, last=True)
    return moved


def _households_to_cut(conn) -> set[str]:
    """The households holding a detected bill key, an identity name or a
    log name the cut would change: the rows bills.cut_detected_keys and
    activity.cut_stored_names read, narrowed to those spelling a number
    (card_number.sql_selector) rather than any four digits, so a household
    whose names are already cut ("…" and four digits) is not visited on
    every migrate. A name a live merchant holds whole stays whole, and its
    household is visited, for nothing, each time."""
    from ..engine import activity, bills
    from ..sync import card_number
    args = {"p": card_number.sql_selector()}
    keys = conn.execute(
        "SELECT DISTINCT tenant_id FROM (" + bills._KEY_ROWS_SQL + ") x"
        " WHERE COALESCE(x.merchant, '') ~ %(p)s"
        "    OR EXISTS (SELECT 1 FROM jsonb_array_elements(CASE WHEN"
        "       jsonb_typeof(x.raw->'merchant_refs') = 'array'"
        "       THEN x.raw->'merchant_refs' END) e"
        "        WHERE jsonb_typeof(e) = 'object' AND e->>'name' ~ %(p)s)"
        "    OR EXISTS (SELECT 1 FROM jsonb_array_elements(CASE WHEN"
        "       jsonb_typeof(x.raw->'merchant_names') = 'array'"
        "       THEN x.raw->'merchant_names' END) e"
        "        WHERE jsonb_typeof(e) = 'string' AND e #>> '{}' ~ %(p)s)",
        args).fetchall()
    # the log's probe, each "four digits" read as "a number"
    logged = conn.execute(
        "SELECT DISTINCT tenant_id FROM ("
        + activity._NAMED_ROWS_SQL.replace("'[0-9]{4}'", "%(p)s") + ") x",
        args).fetchall()
    return {str(r["tenant_id"]) for r in [*keys, *logged]}


def cut_bill_keys_and_log_names(conn, app_password: str) -> int:
    """Migration 208's cut, on every migrate: in each household that still
    holds one, the card numbers a detected bill's match key and identity
    names spell (bills.cut_detected_keys) and those of the activity log's
    name targets and the names its details quote
    (activity.cut_stored_names). The migration's own step runs once, while
    the app still serves; a row a save beat to its write, and a log row an
    old container wrote after it read, would otherwise keep the number for
    good and ride every export.

    As key_numbered_file_rows does, and for the same reasons: each
    household found by one probe over all of them on this connection gets
    a connection of its own as the app role, so the cut sees that
    household alone; the cut runs under the household's sync lock, as
    every import and restore writes; a household whose lock is held is
    logged and left for the next migrate, and a failure never stops the
    migrate. Idempotent: a cut number is "…" and four digits, which no
    cut changes again, and the probe does not select it. Returns the rows
    written."""
    import logging

    from psycopg.conninfo import make_conninfo

    from ..engine import activity, bills
    from ..sync import base
    from . import tenancy
    log = logging.getLogger("oikonome.db")
    try:
        tenants = _households_to_cut(conn)
    except Exception:                                       # noqa: BLE001
        log.warning("could not look for bill keys and log names to cut",
                    exc_info=True)
        return 0
    if not tenants:
        return 0
    dsn = make_conninfo(
        conn.info.dsn, user="oikonome_app", password=app_password)
    written = 0
    for tid in sorted(tenants):
        try:
            tconn = tenancy.tenant_connect(tid, dsn)
        except Exception:                                   # noqa: BLE001
            log.warning("cut of bill keys and log names: no connection for "
                        "household %s", tid, exc_info=True)
            continue
        try:
            with base.tenant_sync_lock(tconn, tid) as held:
                if not held:
                    log.warning("cut of bill keys and log names: household "
                                "%s is syncing, importing or restoring; the "
                                "next migrate takes it", tid)
                    continue
                written += bills.cut_detected_keys(tconn)
                written += activity.cut_stored_names(tconn)
        except Exception:                                   # noqa: BLE001
            log.warning("cut of bill keys and log names failed for "
                        "household %s", tid, exc_info=True)
        finally:
            tconn.close()
    return written


# Every control-plane column holding a secret written by crypto.encrypt_cp —
# encrypted DIRECTLY under the master key, no tenant data key in between —
# as (table, primary-key column, secret column). The startup sweep below
# encrypts what is still plaintext, and cli's keycheck and
# rotate-master-key read this same list, so a secret added here is swept,
# probed and re-wrapped alike.
CP_SECRET_COLUMNS = (
    ("users", "id", "totp_secret"),            # per-user TOTP seed
    ("push_vapid", "id", "private_key"),       # the instance web-push key
    # a Plaid Item waiting to be released: its access token, and the
    # household's own Plaid secret when the Item was made under its keys
    ("plaid_release_queue", "item_id", "access_token"),
    ("plaid_release_queue", "item_id", "secret"),
)


def _encrypt_cp_secrets(conn) -> int:
    """Encrypt any control-plane secret still stored in plaintext.

    encrypt_cp is a passthrough while no master key exists, so a TOTP seed
    enrolled, or the web-push signing key minted, before the operator added
    one is in the clear; this sweeps them under the master key. Runs on
    every boot (migrate precedes serve), is a no-op once swept, and cannot
    be a .sql migration because Fernet isn't SQL. Without a master key
    (dev) it leaves rows alone; decrypt_cp passes them through."""
    from . import crypto
    if not crypto.master_key():
        return 0
    swept = 0
    for table, pk, col in CP_SECRET_COLUMNS:
        rows = conn.execute(
            f"SELECT {pk} AS k, {col} AS v FROM {table} "
            f"WHERE {col} IS NOT NULL AND {col} <> '' "
            f"AND {col} NOT LIKE %s", (crypto.CP_PREFIX + "%",)).fetchall()
        for r in rows:
            # compare-and-set on the value read: a seed the user turned off
            # or re-enrolled between the read and this write is left as
            # they made it, never put back (see _encrypt_unless_changed)
            swept += _encrypt_unless_changed(
                conn, table, pk, col, r, crypto.encrypt_cp(r["v"]))
    return swept


def _encrypt_unless_changed(conn, table: str, key: str, col: str, row,
                            sealed: str) -> int:
    """Write `sealed` over a secret only while it still holds the plaintext
    the sweep read. The sweeps read first and write later while the app
    serves: an unconditional write would bring back a factor the user just
    turned off, or overwrite the one they just enrolled with the old one. A
    row changed in between is skipped — it was written through the
    encrypting path, or the next boot's sweep takes it. Returns 1 when
    written."""
    return conn.execute(
        f"UPDATE {table} SET {col}=%s WHERE {key}=%s AND {col}=%s",
        (sealed, row["k"], row["v"])).rowcount


# Every tenant secret stored outside the settings document, as (table,
# key column, secret column). Each is written through crypto.encrypt, which
# stores plaintext when no master key exists yet.
_SECRET_COLUMNS = (
    ("items", "id", "access_token"),
    ("business_entity", "id", "ein_enc"),
    ("webhooks", "id", "secret"),
    # the key file-row ids on once-numbered accounts are hashed under
    ("txn_id_keys", "tenant_id", "secret"),
)


def _secret_keys() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The flat settings keys and the per-AI-backend fields that hold a
    secret — read from the config bundle, which has to know them to carry
    them across master keys, so the two lists cannot drift apart."""
    from ..sync import connections_bundle as cb
    return cb._SECRET_KEYS, cb._BACKEND_SECRETS


def _plain(v) -> bool:
    from . import crypto
    return bool(v) and not str(v).startswith(crypto.PREFIX)


def _plain_in_config(cfg: dict) -> int:
    flat, per_backend = _secret_keys()
    n = sum(1 for k in flat if _plain(cfg.get(k)))
    for b in cfg.get("llm_backends") or []:
        if isinstance(b, dict):
            n += sum(1 for k in per_backend if _plain(b.get(k)))
    return n


def plaintext_tenant_secrets(conn) -> int:
    """How many secrets this tenant still stores unencrypted. On a
    tenant-scoped connection; what the doctor should count before it says
    secrets are encrypted at rest."""
    from . import crypto
    from ..engine import budget
    n = 0
    for table, _key, col in _SECRET_COLUMNS:
        n += conn.execute(
            f"SELECT count(*) AS n FROM {table} WHERE {col} IS NOT NULL "
            f"AND {col} <> '' AND {col} NOT LIKE %s",
            (crypto.PREFIX + "%",)).fetchone()["n"]
    return n + _plain_in_config(budget.load_config(conn))


def _reencrypt_tenant(conn) -> int:
    from . import crypto
    from ..engine import budget
    swept = 0
    for table, key, col in _SECRET_COLUMNS:
        rows = conn.execute(
            f"SELECT {key} AS k, {col} AS v FROM {table} "
            f"WHERE {col} IS NOT NULL AND {col} <> '' AND {col} NOT LIKE %s",
            (crypto.PREFIX + "%",)).fetchall()
        for r in rows:
            swept += _encrypt_unless_changed(
                conn, table, key, col, r, crypto.encrypt(conn, r["v"]))
    # per-tenant `tenant_connect`, so config_txn's unqualified FOR UPDATE
    # is RLS-scoped to this tenant's row (it must never be run on an
    # admin_connect — see config_txn's docstring)
    # ONE load for the probe. Calling load_config per key would re-read a
    # whole settings document each time — and load_config is not even
    # read-only: it seed-persists, so the "is there anything to do here"
    # check would itself write, repeatedly.
    if not _plain_in_config(budget.load_config(conn)):
        return swept
    flat, per_backend = _secret_keys()
    with budget.config_txn(conn) as cfg:
        for k in flat:
            if _plain(cfg.get(k)):
                cfg[k] = crypto.encrypt(conn, cfg[k])
                swept += 1
        backends = cfg.get("llm_backends")
        if isinstance(backends, list):
            out = []
            for b in backends:
                if isinstance(b, dict):
                    b = dict(b)
                    for k in per_backend:
                        if _plain(b.get(k)):
                            b[k] = crypto.encrypt(conn, b[k])
                            swept += 1
                out.append(b)
            cfg["llm_backends"] = out
    return swept


def reencrypt_tenant_secrets() -> int:
    """A box run WITHOUT a master key, then given one, keeps its
    already-stored TENANT secrets in plaintext — the
    TOTP sweep above only covers control-plane seeds. Re-encrypt every
    untagged per-tenant secret (the columns in _SECRET_COLUMNS, the flat
    settings secrets and each AI backend's) under each tenant's own key.
    Runs on a tenant-scoped (app-role)
    connection so the ambient tenant key + RLS apply — hence it lives in
    the worker's startup, NOT the migrate one-shot (which has only the
    superuser DSN and would grab the wrong tenant_keys row under
    BYPASSRLS). Idempotent: skips already-tagged rows, a no-op once swept
    and on every dev box without a master key."""
    from . import crypto, tenancy
    if not crypto.master_key():
        return 0
    admin = tenancy.admin_connect()
    try:
        tids = [str(r["id"]) for r in
                admin.execute("SELECT id FROM tenants").fetchall()]
    finally:
        admin.close()
    swept = 0
    for tid in tids:
        conn = tenancy.tenant_connect(tid)
        try:
            swept += _reencrypt_tenant(conn)
        except Exception:                                   # noqa: BLE001
            # one tenant's failure must not block the rest — log and move on
            import logging
            logging.getLogger("oikonome.db").warning(
                "secret re-encryption failed for tenant %s", tid,
                exc_info=True)
        finally:
            conn.close()
    return swept


if __name__ == "__main__":
    names = run()
    print(f"migrations applied: {names or 'none (schema current)'}")
