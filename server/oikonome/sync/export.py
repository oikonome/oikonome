"""The full-data export — one ZIP of CSVs, the user's whole household as
plain files. Built here so the download door (web/pages.export_data) and
the operator/test clone path (restore this ZIP into a throwaway tenant)
produce byte-identical archives; the README inside names every file."""
from __future__ import annotations

import csv as _c
import io as _io
import json as _json
import logging
import os
import zipfile

from .. import ext
from .archive_upgrades import MANIFEST, manifest, migration_names

log = logging.getLogger(__name__)


DATA_MAP = {
    "items": "bank/brokerage connections (one row per institution login)",
    "accounts": "your accounts — names, types, balances",
    "household_members": "the people of the household money is "
                         "attributed to (Shared is no one)",
    "member_roles": "which person is the primary earner and which the "
                    "spouse, from which date (a blank person is no one)",
    "transactions": "every transaction (amount positive = money out)",
    "bills": "recurring bills and income the app tracks",
    "bill_proposals": "recurring bills the app offered to track, and what "
                      "you said about each",
    "reimbursements": "expense↔repayment pairs you linked",
    "reimburse_flags": "transactions marked awaiting reimbursement",
    "business_flags": "transactions flagged business on personal cards",
    "manual_categories": "per-transaction category overrides",
    "merchants": "merchants as rows — name, Plaid entity id, logo, "
                 "website, kind; transactions.merchant_id points here",
    "alerts_log": "alert history (a restore brings back only the alerts "
                  "you dismissed, so they stay dismissed; the rest the "
                  "destination rebuilds)",
    "import_batches": "file-import history (what was imported, when)",
    "liabilities": "credit-card / loan terms (due dates, APRs)",
    "holdings": "investment holdings (positions and prices)",
    "crypto_holdings": "crypto positions",
    "networth_recorded": "net-worth history (recorded points)",
    "networth_snapshot": "net-worth history (nightly snapshots)",
    "forecast_nights": "the cash forecast as it stood each night — the "
                       "balances it predicted 7 to 60 days ahead — so the "
                       "app can show how close it landed",
    "income_annual": "yearly income summary",
    "income_documents": "income documents metadata (W-2s and the like)",
    "income_uploads": "each stored tax or income document (kind, file "
                      "name, when; one removed in the last 30 days)",
    "income_upload_values": "the yearly figures each stored tax document "
                            "wrote",
    "merchant_canonical": "merchant-name spelling variants → one name",
    "merchant_renames": "your merchant rename/merge history (the undo "
                        "journal behind the Merchants screen)",
    "merchant_categories": "learned merchant→category rules + source",
    "merchant_merge_proposals": "merchants the app offered to merge as one "
                                "business, and what you said about each",
    "amazon_orders": "imported Amazon order history",
    "amazon_matches": "Amazon orders matched to card charges",
    "amazon_summaries": "short item summaries for matched orders",
    "costco_receipts": "imported Costco receipts with their line items",
    "costco_matches": "Costco receipts matched to card charges",
    "business_entity": "your business entities",
    "entity_membership": "who belongs to which business",
    "equity_movement": "owner draws / contributions",
    "business_txn_class": "business transaction classifications",
    "compliance_obligation": "business compliance calendar entries",
    "mileage_log": "business mileage entries",
    "vendor_1099": "1099 vendor records",
    "transaction_notes": "your notes on transactions",
    "payee_answers": "your answers about which payee a charge belongs to",
    "person_rules": "your rules saying whose a merchant's, a category's "
                    "or an Amazon account's charges are (each person's "
                    "share in percent; a blank person is Shared)",
    "card_users": "who uses each card: each cardholder a bank named on a "
                  "card's charges, as a keyed token (never the name), and "
                  "the person you said they are (a blank person with a "
                  "time is Shared)",
    "transaction_splits": "charges split across categories, the parts in "
                          "order — split by hand (source user) or from a "
                          "store receipt's items (source amazon/costco; a "
                          "restore skips these and the store match "
                          "rebuilds them from the restored receipts)",
    "activity_log": "the household's activity log — who changed which "
                    "category, bill, note or rule, and when",
    "account_links": "same-account links across data sources",
    "account_adoptions": "the ids an account stood under before a bank "
                         "reconnect moved it (so a re-imported statement "
                         "finds its earlier rows)",
    "account_sources": "which account each imported or typed account "
                       "name fills — a keyed fingerprint, never the name "
                       "(a restore into another household matches by the "
                       "accounts' names instead)",
    "receipts": "receipt images (base64 in the CSV)",
    "receipt_items": "receipt line items",
    "tenant_settings": "your settings (credentials scrubbed)",
    "budget_snapshots": "each closed month's budget, as it stood then",
    "recipient_invites": "everyone you added to the daily email — the "
                         "address, who invited them, and whether they said "
                         "yes (the invite link itself never travels)",
}


# Tables with a tenant_id and NO row-level security are invisible to the
# discovery below — it asks Postgres which tables have RLS on, precisely so
# that a plain SELECT can never return another household's rows. That makes
# them a hand-maintained list, and a control-plane table left off it goes
# missing from this ZIP without anything failing. `recipient_invites` is the
# example that has to be named: the daily email's recipients and their
# consent stamps live in a table no door can see, so a migration would carry
# the recipient LIST across (it is ordinary config) and leave the acceptances
# behind — and the worker mails an extra recipient only if they accepted, so
# the addresses reappear in Settings while the mail silently stops.
#
# So both halves are named, and `test_control_plane_export_coverage` fails
# until a newly added control-plane table joins one of them.
CONTROL_TABLES = ("recipient_invites",)

CONTROL_SKIP = {
    "users": "the household roster. Accounts are created by signing up or "
             "accepting an invite; a data file must not be able to mint one.",
    "sessions": "live logins on the instance the ZIP came from.",
    "invites": "pending household invites, keyed to tokens in somebody's "
               "mailbox that point at the source instance.",
    "api_tokens": "collector credentials — re-issued on the destination.",
    "device_tokens": "phone enrolments, bound to the source instance.",
    "widget_tokens": "home-screen widget credentials, children of those "
                     "enrolments.",
    "push_subscriptions": "browser push endpoints, bound to the source "
                          "instance's keys.",
    "support_consents": "consent to let THIS platform's operator read the "
                        "data — it cannot be transferred to another one.",
    "email_change_reverts": "links that undo a login-email change — token "
                            "hashes keyed to a mailbox and to the source "
                            "instance.",
} | ext.gate.export_exclusions()

def _control_csv(conn, table: str) -> str:
    """One control-plane table as a CSV, scoped to the tenant `conn` is
    bound to.

    Two things differ from every other member. The rows come off the ADMIN
    connection, because the migration that created `recipient_invites` grants
    the app role nothing at all — an `accepted_at` row is what makes a
    household's financial mail flow to a mailbox, so forging one has to stay
    out of reach of injected app-role SQL. The tenant therefore has to be
    named explicitly in the WHERE clause rather than left to RLS, which is
    also why this stays a small hand-written query per table instead of a
    generic SELECT *.

    And the token hash never travels. It is a credential in two directions:
    the raw token is sitting in a recipient's mailbox, so a hash that rode
    the ZIP would let that same link enrol them on any instance the archive
    was restored into — an invite answered on a copy the recipient has never
    heard of. `invited_by` travels as the inviter's ADDRESS, not their user
    id: the ZIP carries no users, so the id would point at nothing (and at
    the wrong person on a destination that happens to reuse it). An inviter
    who has since moved to another household travels as nobody: their row,
    and whatever address it carries now, is that household's.
    """
    if table != "recipient_invites":                # pragma: no cover
        raise ValueError(f"no control-plane export defined for {table}")
    from ..db import tenancy
    from ..web.pages import _csv_cell
    row = conn.execute(
        "SELECT current_setting('app.tenant_id', true) AS tid").fetchone()
    tid = row["tid"] if row else None
    cols = ["email", "invited_by_email", "created_at", "expires_at",
            "accepted_at", "declined_at", "last_sent_at", "send_count"]
    rows = []
    if tid:
        admin = tenancy.admin_connect()
        try:
            rows = admin.execute(
                """SELECT i.email, u.email AS invited_by_email, i.created_at,
                          i.expires_at, i.accepted_at, i.declined_at,
                          i.last_sent_at, i.send_count
                     FROM recipient_invites i
                     LEFT JOIN users u ON u.id = i.invited_by
                                      AND u.tenant_id = i.tenant_id
                    WHERE i.tenant_id = %s
                    ORDER BY i.email""", (tid,)).fetchall()
        finally:
            admin.close()
    sio = _io.StringIO()
    w = _c.DictWriter(sio, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: _csv_cell(r[k]) for k in cols})
    return sio.getvalue()


def schema_version(conn) -> str | None:
    """The last migration this database applied: the shape its rows are
    in. The code's own newest migration when the record cannot be read
    (the two agree on any install `db.migrate` has run on)."""
    try:
        # a savepoint, so a refusal cannot abort a caller's transaction
        with conn.transaction():
            names = [r["name"] for r in conn.execute(
                "SELECT name FROM schema_migrations").fetchall()]
    except Exception:                                    # noqa: BLE001
        log.warning("export: schema_migrations unreadable", exc_info=True)
        names = []
    names = names or migration_names()
    # the order db.migrate applies the files in
    return max(names) if names else None


def binary_tables(conn) -> set[str]:
    """Tables with a binary column. Their rows are as large as a file the
    person uploaded, so a reader streaming them must fetch one at a time.
    Asked of the catalog rather than listed, so a table that gains such a
    column is streamed that way without anyone remembering to add it."""
    return {r["table_name"] for r in conn.execute(
        """SELECT DISTINCT table_name FROM information_schema.columns
            WHERE table_schema='public' AND data_type='bytea'""").fetchall()}


# Tables whose rows need more than SELECT * to survive a CSV round trip.
# A link that replaced a person's explicit "no category" pin remembers it
# as the empty string, and NULL means it replaced nothing; a CSV cell
# writes both as empty. The companion flag is what lets restore tell them
# apart — without it the cleared pin comes back as nothing, and unlinking
# on the restored copy deletes the pin instead of putting it back.
_EXPORT_SELECT = {
    "manual_categories": ("SELECT *, (link_prior IS NOT NULL) "
                          "AS link_prior_set FROM manual_categories"),
}


# The tables whose raw holds a feed's own object. An account or person
# identifier in it (sync/plaid.py PLAID_RAW_IDENTIFIERS) never leaves in an
# export, whether the row was written before the rule or not.
_RAW_ID_TABLES = frozenset({"accounts", "transactions", "liabilities",
                            "holdings"})


def _scrub_snapshot(cfg):
    """A closed month's frozen config gets the same deep scrub as the live
    settings row. A snapshot frozen before a scrub rule existed still
    holds what the rule removes — an endpoint URL with a password in it,
    say — and this archive's promise is that credentials never travel."""
    if isinstance(cfg, str):
        try:
            cfg = _json.loads(cfg)
        except ValueError:
            return None
    if not isinstance(cfg, dict):
        return cfg
    from ..web.settings_exposure import export_view
    return export_view(cfg)


def build_zip(conn, out=None, *,
              warnings: list[str] | None = None) -> bytes | None:
    """The export for the tenant `conn` is scoped to. Credentials never
    travel (tenant_settings is scrubbed; the secret columns are excluded);
    receipt blobs DO — this is the user's full copy.

    The archive is checked against what a restore accepts once it is
    written. One that a restore would refuse is still produced (it is the
    household's own copy, and every file in it still opens), but the reason
    is logged, appended to `warnings` for the caller to show, and written
    into the archive beside the README."""
    from ..web.pages import EXPORT_SKIP, _EXPORT_ORDER, _csv_cell
    from .plaid import scrub_raw as _plaid_scrub
    # The same RLS-only discovery the portable metadata archive
    # (tenant_export) uses:
    # tenant_id alone is NOT enough (users/invites/api_tokens carry it
    # with NO row-level security — an unscoped SELECT there would be
    # every tenant's rows), so membership is "RLS actually enabled",
    # minus the conscious EXPORT_SKIP set above
    from ..tenant_export import rls_tenant_tables
    from .restore import RESTORED_MEMBERS as _RESTORED
    discovered = [t for t in rls_tenant_tables(conn)
                  if t not in EXPORT_SKIP]
    TABLES = ([t for t in _EXPORT_ORDER if t in discovered]
              + [t for t in discovered if t not in _EXPORT_ORDER]
              # the hand-named control-plane members, last: discovery
              # cannot see them (see CONTROL_TABLES above)
              + list(CONTROL_TABLES))
    readme = (
        "Oikonome full data export\n"
        "=========================\n\n"
        "Every file is a plain CSV — open any of them in a spreadsheet.\n"
        "Amounts follow the ledger convention: POSITIVE = money out.\n"
        "This ZIP restores into any Oikonome instance (Settings -> Your\n"
        "data on self-host or hosted); credentials never travel in it, so\n"
        "bank connections are re-linked on the destination.\n\n"
        # restore reads this line to know how the cells were guarded
        # (restore.GUARD_MARK); keep it word for word
        "Spreadsheet guard: v2 — a cell, or a piece after ';', a tab or a\n"
        "line break, that would open with = + - or @ starts with an extra\n"
        "apostrophe so a spreadsheet shows it as text; a restore removes\n"
        "exactly that apostrophe.\n\n"
        "What each file is. Files marked (records only) are written for\n"
        "your own reading and are NOT loaded by a restore — they hold\n"
        "this instance's operating state (sync logs, staged uploads),\n"
        "which the destination rebuilds for itself.\n\n"
        + "\n".join(
            f"  {t}.csv — {DATA_MAP.get(t, '')}"
            + ("" if t in _RESTORED else "  (records only)")
            for t in TABLES)
        + f"\n  {MANIFEST} — which version of the app wrote this archive;"
          "\n    a restore reads it to bring an older archive's rows up to"
          "\n    date\n")
    from ..tenant_export import _EXCLUDE_COLS
    # The metadata archive's secret-column set, plus tenant_id (ambient
    # here, meaningless to the recipient) — membership is discovered, so
    # the column filter must be shared too, or a future secret column
    # rides out in a table nobody hand-vetted. Blob columns are the one
    # deliberate difference: this ZIP is the user's full copy, so receipt
    # images DO travel here, while the metadata archive omits them by
    # design.
    _blobs = {"raw_bytes", "image", "image_optimized", "content"}
    drop = (_EXCLUDE_COLS - _blobs) | {"tenant_id"}
    binary = binary_tables(conn)
    # read before the snapshot opens: a failure here must not abort it
    schema = schema_version(conn)
    buf = out if out is not None else _io.BytesIO()
    # ONE snapshot for the whole archive. Syncs, collectors and other
    # members keep committing while it streams; read table by table at
    # their own moments, a charge on an account opened between the
    # accounts read and the transactions read lands in the ZIP without its
    # account, and the restore (one transaction, foreign keys) refuses the
    # whole archive. A read-only REPEATABLE READ transaction makes every
    # member see the same moment; the per-table blocks below become
    # savepoints inside it. Row-level security is unchanged: the tenant
    # setting is on the session, not the transaction.
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z, \
            conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, "
                     "READ ONLY")
        z.writestr("README.txt", readme)
        # the shape every row below is in, so a restore on a newer install
        # knows which of its migrations these rows have not had yet
        z.writestr(MANIFEST, manifest(
            schema, os.environ.get("OIKONOME_VERSION") or "dev", TABLES))
        for tbl in TABLES:
            if tbl in CONTROL_TABLES:
                z.writestr(f"{tbl}.csv", _control_csv(conn, tbl))
                continue
            if tbl == "tenant_settings":
                # one row, and it needs the deep credential scrub — the
                # only table still materialized before writing
                import json as _j

                from ..web.settings_exposure import export_view as _scrub
                rows = []
                for r in conn.execute("SELECT * FROM tenant_settings"
                                      ).fetchall():
                    cfg = r["config"]
                    cfg = cfg if isinstance(cfg, dict) else _j.loads(cfg)
                    d = dict(r)
                    d["config"] = _j.dumps(_scrub(cfg))
                    rows.append(d)
                sio = _io.StringIO()
                if rows:
                    cols = [c for c in rows[0].keys() if c not in drop]
                    w = _c.DictWriter(sio, fieldnames=cols,
                                      extrasaction="ignore")
                    w.writeheader()
                    for r in rows:
                        w.writerow({k: _csv_cell(r[k]) for k in cols})
                z.writestr(f"{tbl}.csv", sio.getvalue())
                continue
            # Every other table STREAMS: a server-side cursor hands rows
            # over one batch at a time and each is written straight into
            # the zip member. A fetchall() per table — receipts included,
            # whose image column is base64 photos — would take a household
            # with a year of receipts past the process memory limit, on
            # the one door out.
            with z.open(f"{tbl}.csv", "w") as raw:
                fh = _io.TextIOWrapper(raw, encoding="utf-8",
                                       newline="", write_through=True)
                w = None
                with conn.transaction():
                    with conn.cursor(name=f"exp_{tbl}") as cur:
                        # the prefetch is counted in rows, so it has to be
                        # sized by the widest row: a ledger row is small
                        # and comes in batches, a row holding binary
                        # columns (a receipt's photo and its optimised
                        # copy) comes one at a time, or memory grows with
                        # the number of receipts instead of the size of one
                        cur.itersize = 1 if tbl in binary else 500
                        cur.execute(_EXPORT_SELECT.get(
                            tbl, f"SELECT * FROM {tbl}"))
                        for r in cur:
                            r = dict(r)
                            if tbl == "budget_snapshots":
                                r["config"] = _scrub_snapshot(r.get("config"))
                            elif tbl in _RAW_ID_TABLES:
                                r["raw"] = _plaid_scrub(r.get("raw"))
                            elif tbl == "income_uploads":
                                # a name stored whole by an older build
                                # leaves with its SSN or EIN cut to the
                                # last four, as every reader shows it
                                from ..engine.taxdocs import _clean_filename
                                if r.get("filename"):
                                    r["filename"] = _clean_filename(
                                        r["filename"])
                            if w is None:
                                cols = [c for c in r.keys()
                                        if c not in drop]
                                w = _c.DictWriter(fh, fieldnames=cols,
                                                  extrasaction="ignore")
                                w.writeheader()
                            w.writerow({k: _csv_cell(r[k]) for k in cols})
                fh.flush()
                fh.detach()
        notes = restore_limits(z.infolist())
        for note in notes:
            log.warning("export: %s", note)
        if warnings is not None:
            warnings.extend(notes)
        if notes:
            z.writestr("RESTORE-NOTE.txt",
                       "This archive is larger than a restore accepts:\n"
                       + "".join(f"  {n}\n" for n in notes))
    return buf.getvalue() if out is None else None


def restore_limits(infos) -> list[str]:
    """What, of a written archive, a restore would refuse: the restore's
    own size rule, and the restore upload's ceiling on the archive file."""
    from ..web.pages import RESTORE_MAX_UPLOAD
    from .restore import zip_size_problem
    infos = list(infos)
    out = []
    problem = zip_size_problem(infos)
    if problem:
        out.append(problem)
    packed = sum(i.compress_size for i in infos)
    if packed > RESTORE_MAX_UPLOAD:
        out.append(f"the archive is {packed // (1024 * 1024)} MB, over the "
                   f"{RESTORE_MAX_UPLOAD // (1024 * 1024)} MB a restore "
                   "upload takes")
    return out
