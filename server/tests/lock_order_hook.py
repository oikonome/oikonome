"""Every test checks the household lock order it exercises
(specs/invariants-and-fuzzing.md, L1).

The locks a writer WAITS on inside its transaction are taken in one order,
written down beside `erasure.WRITER_LOCKS`. Two writers taking a pair the
other way round can each hold what the other wants, and Postgres then kills
one of them — but only when they happen to meet, which a test of one writer
never shows. So the order is checked on every statement instead: installed
from tests/__init__.py, the hook reads each statement a psycopg cursor runs,
recognises the household locks by their SQL, and records per connection the
ranks taken in the current transaction. Asking for a lower rank after a
higher one (a rank already held may be taken again: the locks are
re-entrant) is a violation, and the test during which it happened fails
when it ends, naming both call sites.

Failing at the end of the test, not by raising in place: a best-effort step
wrapped in `except Exception` would swallow an exception raised inside it,
and the test would pass over the very inversion it ran.

One row pair is checked too: an account row locked or rewritten under the
settings row needs the pairing lock beneath both, because a restore holds
that lock throughout and takes the two rows the other way round
(budget.account_config_txn). Other row locks are out of scope here; the two-connection tests
(tests/lock_order_util.py) catch those through the deadlock count. Try-locks
never wait and so cannot close a cycle; they are not ranked.
"""

from __future__ import annotations

import re
import threading
import traceback
import unittest
import weakref

import psycopg
from psycopg.pq import TransactionStatus

from oikonome.engine.merchant_identity import _IDENTITY_LOCK_SPACE
from oikonome.engine.people import _LOCK as _PEOPLE_LOCK

# The documented order (erasure.WRITER_LOCKS' comment), lowest first.
RANKS = {
    0: "the household bill-claim lock (bills.hold_bill_claims)",
    1: "the file-storage lock (storage_quota.hold_lock)",
    2: "the reimbursement-pairing lock (reanchor.hold_pairing_lock)",
    3: "the merchant-identity lock (merchant_identity._lock_identity)",
    # the people of the household and whose each charge is: a restore
    # takes it when its people land, after identity and before its bills
    3.5: "the people lock (people._lock / people.lock_for_request)",
    4: "the bill-ceiling lock (bills.lock_active_bills)",
    # a stored tax document's locks (engine/taxdocs.py, _lock_years then
    # lock_document_ids): a restore takes them after the bill-ceiling lock
    # when its income lands, and merges the settings row after; numbered
    # between so the ranks below keep the numbers their seams use
    4.5: "a tax-document year lock (taxdocs._lock_years)",
    4.6: "the tax-document ids lock (taxdocs.lock_document_ids)",
    5: "the settings row (budget.config_txn)",
    6: "the household-member lock (oikonome:tenant-members)",
}


def rank_of(query, params) -> int | None:
    """The rank of the household lock `query` waits on, or None."""
    sql = query if isinstance(query, str) else (
        query.decode() if isinstance(query, bytes) else str(query))
    low = sql.lower()
    # the shared form waits on an exclusive holder just as the plain one
    # does (an edit's live_edit_ids takes the pairing lock so), so it is
    # ranked the same
    if "pg_advisory_xact_lock(" in low \
            or "pg_advisory_xact_lock_shared(" in low:
        text = low + " " + " ".join(str(p) for p in (
            params.values() if isinstance(params, dict) else params or ()))
        if "oikonome:bill-claims:" in text:
            return 0
        if "'bills-active'" in low:
            return 4
        if "'income-documents'" in low:
            return 4.5
        if "'income-document-ids'" in low:
            return 4.6
        if "'oikonome:storage:'" in low:
            return 1
        if "'reimbursement-link'" in low:
            return 2
        if "oikonome:tenant-members:" in text:
            return 6
        if params and not isinstance(params, dict) \
                and params[0] == _IDENTITY_LOCK_SPACE:
            return 3
        if params and not isinstance(params, dict) \
                and params[0] == _PEOPLE_LOCK:
            return 3.5
        return None
    if "tenant_settings" in low and "for update" in low \
            and "nowait" not in low and "skip locked" not in low:
        return 5
    return None


class _Txn:
    __slots__ = ("held", "wrote")

    def __init__(self):
        self.held: dict[int, str] = {}       # rank -> where it was taken
        self.wrote: str | None = None        # first person-bearing row write


# The rows a person's door writes under the people lock. A transaction
# that writes or locks one of them and only THEN asks for the people lock
# holds a row while it waits for the lock, while a door holding the lock
# waits for that row: the people lock must come before them
# (specs/person-attribution.md, "Locks").
_PERSON_ROWS = ("transactions", "transaction_splits", "accounts",
                "person_rules", "member_roles", "household_members",
                "card_users",
                # rows locked under the people lock by a category or
                # merchant rename (bills and offers, aliases, 1099 marks)
                "bills", "bill_proposals", "merchant_canonical",
                "vendor_1099")
_ROW_WRITE = re.compile(
    r"^\s*(?:with\b.*?\)\s*)?(?:update|insert\s+into|delete\s+from)\s+"
    r"([a-z_]+)", re.S)
_ROW_LOCK = re.compile(r"\bfrom\s+([a-z_]+)\b.*\bfor\s+(?:update|no key update|"
                       r"share|key share)\b", re.S)


# an account row locked for good: the insert of a new one waits on nobody
_ACCOUNT_ROW = re.compile(
    r"^\s*(?:update\s+accounts\b|delete\s+from\s+accounts\b"
    r"|select\b.*\bfrom\s+accounts\b.*\bfor\s+(?:no key )?update\b)", re.S)


def _row_write(low: str) -> str | None:
    m = _ROW_WRITE.match(low) or (_ROW_LOCK.search(low)
                                  if low.lstrip().startswith("select")
                                  else None)
    if m and m.group(1) in _PERSON_ROWS:
        return m.group(1)
    return None


_txns: "weakref.WeakKeyDictionary[psycopg.Connection, _Txn]" = (
    weakref.WeakKeyDictionary())
_violations: list[str] = []
_guard = threading.Lock()
_installed = False


def _site() -> str:
    """Where the lock was asked for: the helper that took it and the two
    frames that called it, outside psycopg, the pool wrapper and this hook."""
    frames = []
    for fr in reversed(traceback.extract_stack()[:-3]):
        f = fr.filename
        if "/psycopg" in f or f.endswith(("lock_order_hook.py",
                                          "db/tenancy.py")):
            continue
        frames.append(f"{f.rsplit('/server/', 1)[-1]}:{fr.lineno} {fr.name}")
        if len(frames) == 3:
            break
    return " <- ".join(frames) or "?"


def _observe(cur, query, params) -> None:
    rank = rank_of(query, params)
    conn = cur.connection
    with _guard:
        txn = _txns.get(conn)
        idle = conn.info.transaction_status == TransactionStatus.IDLE
        if txn is None or idle:
            txn = _txns[conn] = _Txn()
        if rank is None:
            # a statement run outside a transaction (autocommit) ends with
            # itself and holds nothing after it
            if not idle and txn.wrote is None and 3.5 not in txn.held:
                sql = query if isinstance(query, str) else (
                    query.decode() if isinstance(query, bytes)
                    else str(query))
                table = _row_write(sql.lower())
                if table:
                    txn.wrote = f"{table} at {_site()}"
            if not idle and 5 in txn.held and 2 not in txn.held:
                sql = query if isinstance(query, str) else (
                    query.decode() if isinstance(query, bytes)
                    else str(query))
                if _ACCOUNT_ROW.search(sql.lower()):
                    _violations.append(
                        f"an account row locked at {_site()} while "
                        f"{RANKS[5]} was held (taken at {txn.held[5]}) and "
                        f"{RANKS[2]} was not")
            return
        if rank in txn.held:
            return
        if rank == 3.5 and txn.wrote is not None:
            _violations.append(
                f"{RANKS[rank]} asked for at {_site()} after this "
                f"transaction had already written or locked {txn.wrote}")
        above = [r for r in txn.held if r > rank]
        site = _site()
        if above:
            r = max(above)
            _violations.append(
                f"{RANKS[rank]} asked for at {site} while {RANKS[r]} was "
                f"already held (taken at {txn.held[r]})")
        txn.held[rank] = site


def take_violations() -> list[str]:
    with _guard:
        out = list(dict.fromkeys(_violations))
        _violations.clear()
    return out


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    orig_execute = psycopg.Cursor.execute

    def execute(self, query, params=None, *a, **kw):
        try:
            _observe(self, query, params)
        except Exception:                                # noqa: BLE001
            pass                    # the recorder never breaks a statement
        return orig_execute(self, query, params, *a, **kw)

    psycopg.Cursor.execute = execute

    # A transaction ends without a statement this hook sees (psycopg sends
    # COMMIT and ROLLBACK itself), and the next may BEGIN the same way; so
    # the record is cleared wherever a transaction can end.
    def _ended(conn):
        try:
            if conn.info.transaction_status == TransactionStatus.IDLE:
                with _guard:
                    _txns.pop(conn, None)
        except Exception:                                # noqa: BLE001
            pass

    orig_exit = psycopg.Transaction.__exit__

    def tx_exit(self, *exc):
        try:
            return orig_exit(self, *exc)
        finally:
            _ended(self.connection)

    psycopg.Transaction.__exit__ = tx_exit
    for name in ("commit", "rollback"):
        orig = getattr(psycopg.Connection, name)

        def ending(self, *a, _orig=orig, **kw):
            try:
                return _orig(self, *a, **kw)
            finally:
                _ended(self)
        setattr(psycopg.Connection, name, ending)

    orig_run = unittest.TestCase.run

    def run(self, result=None):
        take_violations()              # anything from before this test
        out = orig_run(self, result)
        found = take_violations()
        if found and result is not None:
            try:
                raise AssertionError(
                    "household locks taken out of the documented order "
                    "(erasure.WRITER_LOCKS):\n  " + "\n  ".join(found))
            except AssertionError as e:
                import sys
                result.addFailure(self, sys.exc_info())
                del e
        return out

    unittest.TestCase.run = run
