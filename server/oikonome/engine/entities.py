"""Business entities — CRUD + account/transaction assignment.

A tenant declares one or more business entities (their LLC / sole prop). Whole
accounts and/or individual transactions get assigned to an entity; the
hard-separation filter (entity money excluded from personal budgets) reads
these assignments — see the `entity_id IS NULL` predicate in engine/budget.py
and engine/reporting.py. This module only records the model; it never touches
money math directly.

EIN is encrypted at rest under the tenant envelope (db/crypto). The plaintext
EIN is NEVER returned by list/get — only `ein_last4` for display. Reveal is a
separate, explicit call.
"""
from __future__ import annotations

import re

from ..db import crypto, tenancy

STRUCTURES = ("single_member_llc", "multi_member_llc", "sole_prop", "s_corp")

# Whose business it is (specs/business-books.md, "Whose business it is"):
# whose W-2 Social Security wages close its self-employment wage base. The
# labels are the server's; both clients' pickers print them in this order.
OWNERS = ("primary", "spouse", "unknown")
OWNER_OPTIONS = ({"value": "primary", "label": "Primary earner"},
                 {"value": "spouse", "label": "Spouse"},
                 {"value": "unknown", "label": "Not set"})

# columns safe to return to the client (no ein ciphertext). The table's
# filing_status column is left out here and below: no estimate reads it, so
# offering it would be a setting that changes nothing. The column stays for
# export and restore round-trips.
_PUBLIC = ("id", "name", "structure", "state", "formation_date",
           "business_start_date", "ein_last4", "registered_agent",
           "fiscal_year_end", "status", "home_office_sqft", "income_tax_rate",
           "tax_reserve_account_id", "archived_at", "owner",
           "created_at", "updated_at")


def _ein_digits(ein: str | None) -> str | None:
    """Normalize an EIN to 9 digits, or None. Accepts 'XX-XXXXXXX' etc."""
    if ein is None or ein == "":
        return None
    if not isinstance(ein, str):
        # a JSON number would lose a leading zero, and anything else is not
        # an EIN at all
        raise ValueError("EIN must be text (formatted XX-XXXXXXX)")
    digits = re.sub(r"\D", "", ein)
    if len(digits) != 9:
        raise ValueError("EIN must be 9 digits (formatted XX-XXXXXXX)")
    return digits


def _row(r: dict) -> dict:
    """Serialize a business_entity row for the API — dates to ISO, no EIN."""
    out = {k: r.get(k) for k in _PUBLIC}
    for k in ("formation_date", "business_start_date"):
        if out.get(k) is not None:
            out[k] = out[k].isoformat()
    for k in ("archived_at", "created_at", "updated_at"):
        if out.get(k) is not None:
            out[k] = out[k].isoformat()
    if out.get("income_tax_rate") is not None:
        out["income_tax_rate"] = float(out["income_tax_rate"])
    out["id"] = str(out["id"])
    out["owner"] = out.get("owner") or "unknown"
    out["owner_options"] = [dict(o) for o in OWNER_OPTIONS]
    return out


# Free-text entity fields, as stored: text or nothing. A JSON object, list
# or number reaching the database is a 500 (psycopg cannot adapt a dict, a
# NOT NULL name refuses null); every one of them is a bad request.
_TEXT = ("name", "state", "registered_agent", "fiscal_year_end")
_TEXT_MAX = 200


def _text(field: str, v) -> str | None:
    """A free-text field's value, trimmed; None for empty. ValueError for
    anything that is not text."""
    if v is None:
        return None
    if not isinstance(v, str):
        raise ValueError(f"{field} must be text")
    v = v.strip()
    if len(v) > _TEXT_MAX:
        raise ValueError(f"{field} is too long")
    return v or None


def _name(v) -> str:
    v = _text("name", v)
    if not v:
        raise ValueError("name is required")
    return v


def _fiscal_year_end(v) -> str | None:
    """'MM-DD', a real calendar day (Feb 29 allowed), or None. The books are
    kept by calendar year whatever this says; it is a fact about the
    business that the continuity document prints for whoever takes over."""
    v = _text("fiscal_year_end", v)
    if v is None:
        return None
    import datetime as _dt
    m = re.fullmatch(r"(\d{2})-(\d{2})", v)
    try:
        if m is None:
            raise ValueError
        _dt.date(2000, int(m.group(1)), int(m.group(2)))
    except ValueError:
        raise ValueError("fiscal_year_end must be MM-DD, e.g. 12-31")
    return v


def create_entity(conn, *, name: str, structure: str, state: str | None = None,
                  formation_date=None, business_start_date=None,
                  ein: str | None = None, registered_agent: str | None = None,
                  fiscal_year_end: str | None = None,
                  owner: str | None = None) -> dict:
    name = _name(name)
    owner = check_field("owner", owner or "unknown")
    state = _text("state", state)
    registered_agent = _text("registered_agent", registered_agent)
    fiscal_year_end = _fiscal_year_end(fiscal_year_end)
    if structure not in STRUCTURES:
        raise ValueError(f"structure must be one of {STRUCTURES}")
    from .compat import as_date        # parse/validate optional dates (400 not 500)
    formation_date = as_date(formation_date)
    business_start_date = as_date(business_start_date)
    digits = _ein_digits(ein)
    ein_enc = crypto.encrypt(conn, digits) if digits else None
    ein_last4 = digits[-4:] if digits else None
    row = conn.execute(
        """INSERT INTO business_entity
             (name, structure, state, formation_date, business_start_date,
              ein_enc, ein_last4, registered_agent, fiscal_year_end, owner)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING *""",
        (name, structure, state, formation_date, business_start_date,
         ein_enc, ein_last4, registered_agent, fiscal_year_end,
         owner)).fetchone()
    return _row(row)


# How long an identical create counts as the same request repeated (a
# double tap, a second tab, a retry after a lost response) rather than a
# deliberate second business.
REPEAT_CREATE_WINDOW = "10 minutes"


def create_entity_once(conn, **kw) -> dict:
    """create_entity for a door a person can press twice. An ACTIVE business
    with the same name (any case) and structure created within
    REPEAT_CREATE_WINDOW is the same request arriving again, so it is
    returned (with any field the repeat supplies applied to it) instead of
    inserting a twin. A household may keep several
    businesses, so anything else is a new one. Serialized per tenant, so two
    copies sent at once cannot both miss the other."""
    name = _name(kw.get("name"))
    with conn.transaction():
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('entity-create'), hashtext("
            "    coalesce(current_setting('app.tenant_id', true), '')))")
        row = conn.execute(
            """SELECT * FROM business_entity
                WHERE status = 'active' AND lower(name) = lower(%s)
                  AND structure = %s
                  AND created_at > now() - %s::interval
                ORDER BY created_at LIMIT 1""",
            (name, kw.get("structure"), REPEAT_CREATE_WINDOW)).fetchone()
        if row is not None:
            # A retry after a lost answer may carry a corrected date or EIN:
            # the latest answer is the one the person meant, so it is applied
            # to the row just made rather than dropped without a word.
            fields = {k: v for k, v in kw.items()
                      if k not in ("name", "structure") and v is not None}
            if fields:
                return update_entity(conn, str(row["id"]), **fields) or _row(row)
            return _row(row)
        return create_entity(conn, **kw)


def list_entities(conn, *, include_archived: bool = True) -> list[dict]:
    q = "SELECT * FROM business_entity"
    if not include_archived:
        q += " WHERE status = 'active'"
    q += " ORDER BY created_at"
    return [_row(r) for r in conn.execute(q).fetchall()]


def _valid_uuid(s) -> bool:
    import uuid as _uuid
    try:
        _uuid.UUID(str(s))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def get_entity(conn, entity_id: str) -> dict | None:
    if not _valid_uuid(entity_id):   # a malformed id is a 404, not a DB 500
        return None
    r = conn.execute("SELECT * FROM business_entity WHERE id = %s",
                     (entity_id,)).fetchone()
    return _row(r) if r else None


def reveal_ein(conn, entity_id: str) -> str | None:
    """Decrypt the full EIN — an explicit, separate call (never in list/get)."""
    r = conn.execute("SELECT ein_enc FROM business_entity WHERE id = %s",
                     (entity_id,)).fetchone()
    if not r or not r["ein_enc"]:
        return None
    return crypto.decrypt(conn, r["ein_enc"])


_EDITABLE = {"name", "state", "formation_date", "business_start_date",
             "registered_agent", "fiscal_year_end", "structure",
             "home_office_sqft", "income_tax_rate",
             "tax_reserve_account_id", "owner"}


def check_field(k: str, v):
    """One business field as it is stored, or ValueError: the page's own
    judgement of it, which both doors that write a business apply (an
    edit here, a restore's archived row). The tax reserve is judged
    against the accounts, by the door that has them."""
    from .compat import as_date
    if k == "structure":
        if not isinstance(v, str) or v not in STRUCTURES:
            raise ValueError(f"structure must be one of {STRUCTURES}")
        return v
    if k == "owner":
        if not isinstance(v, str) or v not in OWNERS:
            raise ValueError(f"owner must be one of {OWNERS}")
        return v
    if k == "name":
        return _name(v)
    if k == "fiscal_year_end":
        return _fiscal_year_end(v)
    if k in _TEXT:
        return _text(k, v)
    if k in ("formation_date", "business_start_date"):
        return as_date(v)                        # parse/validate → 400 not 500
    if k == "income_tax_rate" and v is not None and v != "":
        try:
            v = float(v)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("income_tax_rate must be a number")
        if not 0 <= v <= 100:
            raise ValueError("income_tax_rate must be 0–100")
        return v
    if k == "home_office_sqft" and v is not None and v != "":
        try:
            v = int(v)
        # OverflowError: JSON 1e999 / Infinity parse to float inf
        except (TypeError, ValueError, OverflowError):
            raise ValueError("home_office_sqft must be a whole number")
        # upper bound too: the column is fixed-precision, and an
        # out-of-range value becomes a psycopg NumericValueOutOfRange
        # 500 rather than the 400 the lower bound produces.
        # 4.3 billion sq ft is ~154 sq miles of home office.
        if not 0 <= v <= 1_000_000_000:
            raise ValueError("home_office_sqft must be between 0 and 1e9")
        return v
    return v


def update_entity(conn, entity_id: str, **fields) -> dict | None:
    """Patch editable fields. `ein` (if present) is re-encrypted; `structure`
    is validated. Refuses to edit an archived (read-only) entity."""
    cur = conn.execute("SELECT status FROM business_entity WHERE id = %s",
                       (entity_id,)).fetchone()
    if not cur:
        return None
    if cur["status"] != "active":
        raise ValueError("entity is archived (read-only)")
    if "structure" in fields:
        check_field("structure", fields["structure"])
    sets, params = [], []
    for k in _EDITABLE:
        if k not in fields:
            continue
        v = fields[k]
        if k != "tax_reserve_account_id":
            v = check_field(k, v)
        else:
            # "" clears the nomination — the picker's own empty option, and
            # the difference between "no reserve account" and "the account
            # whose id is the empty string" is not one the DB should have to
            # keep straight.
            v = (str(v).strip() or None) if v is not None else None
            if v is not None and not conn.execute(
                    "SELECT 1 FROM accounts WHERE id = %s AND entity_id = %s",
                    (v, entity_id)).fetchone():
                # RLS scopes this to the tenant, so a foreign id fails here
                # too. The entity check is the real point: nominating
                # somebody else's account — or a personal one — as this
                # business's tax reserve would silently misreport the
                # set-aside for both.
                raise ValueError(
                    "the tax reserve must be an account assigned to this "
                    "business")
        sets.append(f"{k} = %s")
        params.append(v)
    if "ein" in fields:
        digits = _ein_digits(fields["ein"])
        sets.append("ein_enc = %s")
        params.append(crypto.encrypt(conn, digits) if digits else None)
        sets.append("ein_last4 = %s")
        params.append(digits[-4:] if digits else None)
    if not sets:
        return get_entity(conn, entity_id)
    sets.append("updated_at = now()")
    params.append(entity_id)
    # the status is checked again by the write itself: an archive that
    # commits after the early check above must not be followed by an edit
    r = conn.execute(
        f"UPDATE business_entity SET {', '.join(sets)} WHERE id = %s "
        "AND status = 'active' RETURNING *", tuple(params)).fetchone()
    if r is None:
        if conn.execute("SELECT 1 FROM business_entity WHERE id = %s",
                        (entity_id,)).fetchone() is None:
            return None
        raise ValueError("entity is archived (read-only)")
    return _row(r)


def set_status(conn, entity_id: str, status: str) -> dict | None:
    """active | archived. Archiving is the non-destructive 'delete' — the
    entity and its assignments stay, but it goes read-only. archived_at
    tracks when the business was closed and clears on restore, so a
    restored-then-archived-again entity carries the latest closing date.
    Archiving one that is already archived (a page loaded before it was
    closed) keeps the date it has."""
    if status not in ("active", "archived"):
        raise ValueError("status must be active or archived")
    r = conn.execute(
        "UPDATE business_entity SET status = %s, "
        "archived_at = CASE WHEN %s <> 'archived' THEN NULL "
        "WHEN status = 'archived' THEN archived_at ELSE now() END, "
        "updated_at = now() WHERE id = %s RETURNING *",
        (status, status, entity_id)).fetchone()
    return _row(r) if r else None


def archive_entity(conn, entity_id: str) -> dict | None:
    """The everyday 'remove': hide the entity from active use, keep every
    record. Its books, equity ledger, mileage log, 1099 vendors, compliance
    rows, and transaction assignments all stay readable — tax records carry
    retention obligations, so nothing is destroyed here."""
    return set_status(conn, entity_id, "archived")


def restore_entity(conn, entity_id: str) -> dict | None:
    """Undo an archive: the entity returns to active use, writes reopen."""
    return set_status(conn, entity_id, "active")


# tables whose rows die with the entity (ON DELETE CASCADE) — the counts a
# delete-forever confirmation must put in front of the user, keyed by the
# name the API reports
_CASCADE_TABLES = (("members", "entity_membership"),
                   ("equity_movements", "equity_movement"),
                   ("compliance_obligations", "compliance_obligation"),
                   ("mileage_trips", "mileage_log"),
                   ("vendors_1099", "vendor_1099"))


def delete_impact(conn, entity_id: str) -> dict | None:
    """What delete-forever would destroy (cascaded rows, per table) and what
    it would detach back to personal (accounts/transactions — their FKs are
    ON DELETE SET NULL, so the rows survive with the assignment cleared)."""
    ent = get_entity(conn, entity_id)
    if not ent:
        return None
    out = {"id": ent["id"], "name": ent["name"], "destroyed": {},
           "detached": {}}
    for label, table in _CASCADE_TABLES:
        out["destroyed"][label] = conn.execute(
            f"SELECT count(*) AS n FROM {table} WHERE entity_id = %s",
            (entity_id,)).fetchone()["n"]
    for label, table in (("accounts", "accounts"),
                         ("transactions", "transactions")):
        out["detached"][label] = conn.execute(
            f"SELECT count(*) AS n FROM {table} WHERE entity_id = %s",
            (entity_id,)).fetchone()["n"]
    return out


def delete_forever(conn, entity_id: str, confirm_name: str) -> dict | None:
    """Permanently destroy an entity and everything the CASCADE FKs hang off
    it — the made-this-by-mistake case only; archiving is the normal way to
    remove a business. The caller must present the entity's EXACT name:
    that is enforced HERE, server-side, so no client shortcut can skip the
    typed-name confirmation. Returns the pre-delete impact (what was
    destroyed/detached), or None if the entity doesn't exist."""
    impact = delete_impact(conn, entity_id)
    if impact is None:
        return None
    if (confirm_name or "").strip() != impact["name"]:
        raise ValueError(
            "type the business's exact name to delete it forever")
    from ..sync.reanchor import hold_pairing_lock_for_request
    with conn.transaction():
        # The pairing lock before any row, the order every writer that
        # deletes rows or records keeps: a row deleted while off the
        # ledger locks its records as it goes, under that lock, and this
        # delete takes the same records from the business's side. A
        # person's door: it waits a bounded time, then says busy.
        hold_pairing_lock_for_request(conn)
        # The delete's SET NULL cascade rewrites every account and
        # transaction booked to the entity. Those rows are locked first, in
        # id order, and the entity row last — the order an assignment takes
        # them in (its row, then the entity's FOR SHARE) — so a delete and a
        # concurrent assignment queue behind each other instead of each
        # holding what the other waits for.
        conn.execute("SELECT id FROM accounts WHERE entity_id = %s "
                     "ORDER BY id FOR UPDATE", (entity_id,))
        conn.execute("SELECT id FROM transactions WHERE entity_id = %s "
                     "ORDER BY id FOR UPDATE", (entity_id,))
        conn.execute("DELETE FROM business_entity WHERE id = %s",
                     (entity_id,))
    # the FK returns the entity's accounts to personal (SET NULL), which
    # changes the per-connection entity-account snapshot
    tenancy.set_entity_scope(conn)
    return impact


def _in_transaction(conn) -> bool:
    from psycopg import pq
    return conn.info.transaction_status != pq.TransactionStatus.IDLE


def require_active(conn, entity_id: str) -> dict:
    """Existence + not-archived guard for every business WRITE path (equity,
    mileage, members, classification, obligations…). Archived entities are
    read-only — an archived entity must reject writes, not just entity-update.
    Returns the entity row; raises ValueError (→ 404/409) otherwise."""
    if not _valid_uuid(entity_id):
        raise ValueError("no such entity")
    # Inside the caller's writing transaction the row is read FOR SHARE and
    # held until the write commits, so an archive (an UPDATE of the row)
    # waits for it, and a write that starts after the archive sees it.
    # Outside a transaction a lock would end with the statement and protect
    # nothing, so there this is only the early answer a door gives before
    # it starts: a door whose write must not land in a closed entity's
    # books makes the check again inside the transaction that writes.
    # Lock order: a write that also locks transaction or account rows takes
    # those first and checks the entity after (assign_transaction,
    # assign_account and delete_forever all go rows, then entity).
    lock = " FOR SHARE" if _in_transaction(conn) else ""
    r = conn.execute("SELECT * FROM business_entity WHERE id = %s" + lock,
                     (entity_id,)).fetchone()
    if not r:
        raise ValueError("no such entity")
    e = _row(r)
    if e["status"] != "active":
        raise ValueError("entity is archived (read-only)")
    return e


# ---- assignment ------------------------------------------------------------

_ARCHIVED = "entity is archived (read-only)"


def _is_archived(conn, entity_id) -> bool:
    if not entity_id:
        return False
    # FOR SHARE for the reason require_active gives: the callers hold a
    # transaction, and an archive must wait for the move it would forbid.
    # Taken after the caller's row lock, never before (see delete_forever).
    r = conn.execute("SELECT status FROM business_entity WHERE id = %s "
                     "FOR SHARE", (entity_id,)).fetchone()
    return bool(r) and r["status"] != "active"


def assign_account(conn, account_id: str, entity_id: str | None,
                   *, move: bool = True) -> bool:
    """Assign a whole account to an entity (all its transactions become
    business), or None to return it to personal. entity_id (when set) must
    exist — the FK enforces it.

    An archived entity is read-only in BOTH directions: moving its account
    elsewhere takes every transaction on it out of the archived books, so
    that is refused (ValueError) the same as assigning into one.

    With `move` false, an account another business holds is refused too:
    the web door asks for the caller's word before it takes one business's
    transactions into another's books.

    Assigning the household's pinned primary checking into a business also
    drops the pin unless the household combines entities: the forecast
    already ignores a business account there, and a pin left behind makes
    both account editors refuse every later change to the account (they
    re-send the pin, and pinning a business account is refused)."""
    from . import budget
    with budget.account_config_txn(conn) as cfg:
        row = conn.execute(
            "SELECT entity_id FROM accounts WHERE id = %s FOR UPDATE",
            (account_id,)).fetchone()
        if row is None:
            return False
        cur = str(row["entity_id"]) if row["entity_id"] else None
        if cur != (str(entity_id) if entity_id else None):
            if _is_archived(conn, cur) or _is_archived(conn, entity_id):
                raise ValueError(_ARCHIVED)
            if cur and entity_id and not move:
                held = conn.execute(
                    "SELECT name FROM business_entity WHERE id = %s",
                    (cur,)).fetchone()
                raise ValueError(
                    f"that account belongs to "
                    f"{held['name'] if held else 'another business'}: "
                    "unassign it there first")
        conn.execute("UPDATE accounts SET entity_id = %s WHERE id = %s",
                     (entity_id, account_id))
        if entity_id and not cfg.get("combine_entities") \
                and cfg.get("checking_account_id") == account_id:
            cfg.pop("checking_account_id")
    # the personal-only filter reads a per-connection snapshot of the entity
    # accounts; without this, a caller that assigns and then reads on the
    # same connection still counts the account as personal
    tenancy.set_entity_scope(conn)
    return True


def live_txn_id(conn, txn_id: str) -> str | None:
    """The live row that stands for `txn_id` now, row-locked: the row
    itself while it is on the ledger, else the posted row a settled pending
    hold became, else None. Call inside a transaction.

    A list can show a pending charge after the sync has already posted it.
    A write aimed at the retired hold would land on a row every read hides,
    after the settlement's one-time carry has run: the business tag and
    any capital movement would sit on the hold forever while the posted
    charge stays personal spend. The posted charge may be for a different
    amount (a tip, a fuel pre-authorisation), so it is found by the hold's
    id it carries, never by amount.

    Takes the pairing lock first — the lock the settlement holds from its
    carry to its retire — so a write either commits before the settlement
    starts, and is carried with the rest, or waits and is sent to the
    posted row."""
    from ..sync.reanchor import hold_pairing_lock
    hold_pairing_lock(conn)
    row = conn.execute(
        "SELECT id, removed FROM transactions WHERE id = %s FOR UPDATE",
        (txn_id,)).fetchone()
    if row is None:
        return None
    if not row["removed"]:
        return row["id"]
    # which posted row a hold became is engine.live_txn's one rule
    from .live_txn import successors
    nxt = successors(conn, [txn_id]).get(txn_id)
    if nxt is None:
        return None
    # under the pairing lock nothing retires it before this row lock
    nxt = conn.execute(
        "SELECT id FROM transactions WHERE id = %s AND removed = 0"
        " FOR UPDATE", (nxt,)).fetchone()
    return nxt["id"] if nxt else None


def assign_transaction(conn, txn_id: str, entity_id: str | None) -> bool:
    """Per-transaction override — a business cost paid on a personal card, or
    None to clear the override (falls back to the account's assignment).
    A pending hold that has since posted is assigned through its posted row
    (live_txn_id); a row that has left the ledger otherwise is refused.

    Refused (ValueError) when the row's effective entity — the override,
    else the account's — would change to or from an archived entity: that
    rewrites the archived entity's read-only books either way."""
    with conn.transaction():
        txn_id = live_txn_id(conn, txn_id)
        if txn_id is None:
            return False
        row = conn.execute(
            "SELECT t.entity_id AS own, a.entity_id AS acct "
            "FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id "
            "WHERE t.id = %s FOR UPDATE OF t", (txn_id,)).fetchone()
        if row is None:
            return False
        before = row["own"] or row["acct"]
        after = entity_id or row["acct"]
        before = str(before) if before else None
        after = str(after) if after else None
        if before != after and (_is_archived(conn, before)
                                or _is_archived(conn, after)):
            raise ValueError(_ARCHIVED)
        conn.execute("UPDATE transactions SET entity_id = %s WHERE id = %s",
                     (entity_id, txn_id))
    return True


# ---- members ---------------------------------------------------------------

def add_member(conn, entity_id: str, *, member_name: str,
               ownership_pct=None, is_manager: bool = False,
               is_household: bool = False) -> dict:
    """`is_household` marks this member as the household this instance
    keeps the books for — at most one per entity, so marking one clears
    the others. The estimate and the capital account then also give that
    member's share."""
    member_name = _text("member_name", member_name)
    if not member_name:
        raise ValueError("member_name is required")
    ownership_pct = _member_pct(ownership_pct)
    is_manager = bool(is_manager)
    if not isinstance(is_household, bool):
        raise ValueError("is_household must be true or false")
    with conn.transaction():
        if is_household:
            _hold_household_mark(conn, entity_id)
            conn.execute("UPDATE entity_membership SET is_household = FALSE "
                         "WHERE entity_id = %s AND is_household", (entity_id,))
        r = conn.execute(
            """INSERT INTO entity_membership
                 (entity_id, member_name, ownership_pct, is_manager, is_household)
               VALUES (%s,%s,%s,%s,%s) RETURNING id, member_name, ownership_pct,
                       is_manager, is_household""",
            (entity_id, member_name, ownership_pct, is_manager,
             is_household)).fetchone()
    return _member_out(r)


def _hold_household_mark(conn, entity_id: str) -> None:
    """Serialise the writers that set a business's household mark.

    Clear-the-others-then-set is only safe one writer at a time: two
    concurrent marks each clear what the other has not committed yet, so
    both land (the unique index then refuses the second with an error
    instead). The doors hold the business row FOR SHARE, which writers
    share, and upgrading that to FOR UPDATE in two transactions at once
    deadlocks — so the mark takes a transaction-scoped lock of its own,
    keyed by tenant and business. The second writer waits, and its clear
    then sees the first writer's committed mark and replaces it."""
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('entity-household'), hashtext("
        "    coalesce(current_setting('app.tenant_id', true), '') || ':' || %s))",
        (str(entity_id),))


def _member_pct(v):
    """An ownership share: 0–100, or None for none given."""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError("ownership_pct must be a number")
    try:
        v = float(v)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("ownership_pct must be a number")
    if not 0 <= v <= 100:         # NaN fails this too
        raise ValueError("ownership_pct must be 0–100")
    return v


def _member_out(r) -> dict:
    return {"id": str(r["id"]), "member_name": r["member_name"],
            "ownership_pct": (float(r["ownership_pct"])
                              if r["ownership_pct"] is not None else None),
            "is_manager": r["is_manager"],
            "is_household": bool(r["is_household"])}


def update_member(conn, entity_id: str, member_id: str, **fields) -> dict | None:
    """Change one member's name, ownership share or manager flag. Only the
    fields given change; scoped by entity so one entity's door cannot edit
    another's member. None when no such member. The write doors (web)
    allow it to the owner alone, as they do adding a member, after
    require_active in the same transaction."""
    if not _valid_uuid(member_id):
        return None
    sets, params = [], []
    if "member_name" in fields:
        v = _text("member_name", fields["member_name"])
        if not v:
            raise ValueError("member_name is required")
        sets.append("member_name = %s"); params.append(v)
    if "ownership_pct" in fields:
        sets.append("ownership_pct = %s")
        params.append(_member_pct(fields["ownership_pct"]))
    if "is_manager" in fields:
        if not isinstance(fields["is_manager"], bool):
            raise ValueError("is_manager must be true or false")
        sets.append("is_manager = %s"); params.append(fields["is_manager"])
    household = None
    if "is_household" in fields:
        if not isinstance(fields["is_household"], bool):
            raise ValueError("is_household must be true or false")
        household = fields["is_household"]
        sets.append("is_household = %s"); params.append(household)
    if not sets:
        r = conn.execute(
            "SELECT id, member_name, ownership_pct, is_manager, is_household "
            "FROM entity_membership WHERE id = %s AND entity_id = %s",
            (member_id, entity_id)).fetchone()
        return _member_out(r) if r else None
    with conn.transaction():
        if household:
            # one household per business: marking this member clears any
            # other, inside the same transaction as the write
            _hold_household_mark(conn, entity_id)
            # a member that is not this business's (deleted elsewhere, or a
            # stale id) must not cost the real one its mark: look first,
            # under the same lock, and change nothing when it is not here
            if not conn.execute(
                    "SELECT 1 FROM entity_membership WHERE id = %s "
                    "AND entity_id = %s FOR UPDATE",
                    (member_id, entity_id)).fetchone():
                return None
            conn.execute("UPDATE entity_membership SET is_household = FALSE "
                         "WHERE entity_id = %s AND id <> %s AND is_household",
                         (entity_id, member_id))
        r = conn.execute(
            f"UPDATE entity_membership SET {', '.join(sets)} "
            "WHERE id = %s AND entity_id = %s "
            "RETURNING id, member_name, ownership_pct, is_manager, is_household",
            (*params, member_id, entity_id)).fetchone()
    return _member_out(r) if r else None


def delete_member(conn, entity_id: str, member_id: str) -> bool:
    """Remove one member (a partner who left, a duplicate). Scoped by
    entity. A movement that named the member keeps its amount and stops
    naming them, so the capital account does not change and no movement is
    left pointing at a member who is not there."""
    if not _valid_uuid(member_id):
        return False
    with conn.transaction():
        gone = conn.execute(
            "DELETE FROM entity_membership WHERE id = %s AND entity_id = %s",
            (member_id, entity_id)).rowcount > 0
        if gone:
            conn.execute(
                "UPDATE equity_movement SET member_id = NULL "
                "WHERE member_id = %s AND entity_id = %s",
                (member_id, entity_id))
    return gone


# ---- reconcile the legacy business_flags tags + combined toggle -------------

def count_flagged(conn) -> int:
    """How many transactions carry the legacy business_flags tag — which
    entity assignment supersedes — and are not yet assigned to an
    entity."""
    r = conn.execute(
        "SELECT count(*) AS n FROM business_flags f JOIN transactions t "
        "ON t.id = f.txn_id LEFT JOIN accounts a ON a.id = t.account_id "
        "WHERE t.entity_id IS NULL AND a.entity_id IS NULL").fetchone()
    return r["n"]


def import_flagged_transactions(conn, entity_id: str) -> int:
    """Assign every business_flagged transaction (not already on an entity) to
    this entity — the one-time reconcile from the legacy Schedule-C tags.
    Leaves the flags in place (non-destructive); the entity assignment
    drives the money math. Returns the count moved.

    "Already on an entity" includes through the ACCOUNT: a row on an
    account assigned to another entity (archived ones included) already
    belongs there, and a per-row override would pull it out of those
    books."""
    return conn.execute(
        "UPDATE transactions t SET entity_id = %s WHERE t.entity_id IS NULL "
        "AND t.id IN (SELECT txn_id FROM business_flags) "
        "AND NOT EXISTS (SELECT 1 FROM accounts a WHERE a.id = t.account_id "
        "AND a.entity_id IS NOT NULL)",
        (entity_id,)).rowcount


def is_combined(conn) -> bool:
    from . import budget
    return bool(budget.load_config(conn).get("combine_entities"))


def set_combined(conn, on: bool) -> bool:
    """Toggle the combined view (config combine_entities). Refreshes the
    per-connection snapshot too, so reads on this same connection honour
    the new setting rather than the one stamped at checkout."""
    from . import budget
    with budget.config_txn(conn) as cfg:
        cfg["combine_entities"] = bool(on)
    tenancy.set_entity_scope(conn)
    return bool(on)


def list_members(conn, entity_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, member_name, ownership_pct, is_manager, is_household FROM "
        "entity_membership WHERE entity_id = %s ORDER BY created_at",
        (entity_id,)).fetchall()
    return [{"id": str(r["id"]), "member_name": r["member_name"],
             "is_household": bool(r["is_household"]),
             "ownership_pct": (float(r["ownership_pct"])
                               if r["ownership_pct"] is not None else None),
             "is_manager": r["is_manager"]} for r in rows]
