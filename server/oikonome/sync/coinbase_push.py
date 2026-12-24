"""the Coinbase collector's push door — a host-side script
pulls from the Coinbase API (CDP keys never leave the host) and POSTs
the normalized payload here with a script token, exactly like the
plan-CSV endpoint. This module is the product-side half: upsert items /
accounts / transactions and retire rows the source no longer reports
(window-replace inside the pushed prefix).

Payload: {items: [{id, institution_name}],
          accounts: [{id, item_id, name, type, subtype?, mask?,
                      balance_current?, balance_available?, currency?,
                      raw?}],
          transactions: [{id, account_id, date, amount, name,
                          merchant_name?, pending?, category_primary?,
                          category_detailed?, raw?}],
          full_replace: bool (optional),
          prefix: "coinbase:"}

Stale-removal scope: absence is only
treated as deletion where the push actually restated. With
``full_replace: true`` (the community collector sends it — it always
pushes its complete current view) every ``coinbase:`` row on the pushed
accounts that is missing from the payload is retired. Without it, only
rows on the DATES each account actually restated are pruned
so a partial, sparse (anchors years apart), or accidentally EMPTY
``transactions`` list can never wipe an account's history.
"""

from __future__ import annotations

import datetime as dt
import math
import re

from ..engine.compat import MAX_AMOUNT, as_date, key_fits, strip_nul
from . import base

MAX_ROWS = 20_000

# A script token pushing here may ONLY create / touch rows in Coinbase's
# own namespace. Everything is derived server-side and refused unless it
# carries these namespaces: trusting the request's account/item ids or a
# free-form `prefix` would let a leaked collector token re-home a SimpleFIN
# account onto the coinbase item, rewrite its balance, and mass soft-delete
# another source's rows (`prefix: "sfin:"`).
ITEM_PREFIX = "coinbase-"       # items/accounts: coinbase-<label>
TXN_PREFIX = "coinbase:"        # transactions: coinbase:<uuid>
# an existing account with a coinbase-shaped id may still belong to a
# live aggregator (a stray plaid/simplefin row) — only coinbase/csv/manual
# rows are safe for this door to overwrite (enforced in SQL below).


def _money(value, what: str) -> float:
    """Coerce a JSON money field, or say which field was wrong.

    The payload comes from a host-side script, so a field can be a
    number, a string, null, or anything else JSON allows. Coercing here
    — before any row is written — is what keeps a bad value a 400 that
    names the field: `transactions.amount` is NUMERIC NOT NULL, and an
    uncoerced null would travel all the way to Postgres, whose
    complaint is a psycopg error rather than the ValueError this door's
    caller translates into a bad-payload answer. Same helper shape as
    plan_csv's _num() and amazon_orders' float().
    """
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{what}: {value!r} is not a number")
    try:
        num = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        raise ValueError(f"{what}: {value!r} is not a number")
    # NaN and infinity survive float() and are storable in NUMERIC, where
    # they would poison every sum the account appears in
    if not math.isfinite(num):
        raise ValueError(f"{what}: {value!r} is not a finite number")
    # finite but past any real sum (1e308): every cents conversion of it
    # downstream overflows
    if abs(num) > MAX_AMOUNT:
        raise ValueError(f"{what}: {value!r} is out of range")
    return num


# Coinbase's own sign is the WALLET's: + is value arriving in it. The ledger's
# is the other way round (+ is money out), so a Coinbase record's ledger
# amount is its native_amount negated. The record itself (`raw`) is the
# authority: it is what every door stores, so the rule reads the same row
# the same way at push, at the native pull, in migration 229 and on a
# restore. A plain decimal only — the migration's SQL reads exactly this
# shape, so the two can never disagree about a value.
# a plain decimal, digit-capped like migration 229's twin of this rule, so
# no digit string long enough to overflow a float reaches float()
_NATIVE_RE = re.compile(r"^-?[0-9]{1,13}(\.[0-9]{1,12})?$")


def ledger_amount(raw) -> float | None:
    """The ledger amount of a Coinbase transaction record: its
    native_amount with the ledger's sign (positive = money out of the
    account). None when the record carries no readable native amount."""
    nat = raw.get("native_amount") if isinstance(raw, dict) else None
    v = nat.get("amount") if isinstance(nat, dict) else None
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        return None
    s = str(v)
    if not _NATIVE_RE.match(s):
        return None
    n = float(s)
    if abs(n) > MAX_AMOUNT:
        return None
    return -n if n else 0.0


# what Coinbase calls a record that will never move money
_VOID = frozenset({"failed", "canceled", "cancelled", "expired"})


def is_void(raw) -> bool:
    """Whether a Coinbase record moved no money and never will. Anything
    but "completed" reads as pending, so a stored one would stay pending
    for good. Same statuses as reporting._crypto_void, which keeps the
    ones stored before out of the wallet's figures."""
    return (isinstance(raw, dict) and isinstance(raw.get("status"), str)
            and raw["status"].lower() in _VOID)


def transfer_label(amount: float) -> str:
    """Money moved, by the ledger's sign: arriving is TRANSFER_IN."""
    return "TRANSFER_IN" if amount < 0 else "TRANSFER_OUT"


def _money_or_none(value, what: str) -> float | None:
    """A balance is optional — the collector sends an explicit null for
    the ones Coinbase does not report. Absent stays absent; present must
    still be a number."""
    return None if value is None else _money(value, what)


def _text(value, what: str, *, required: bool = False) -> str | None:
    """A name, type or category: a string, or null where it is optional.
    Anything else reaches the INSERT as an object psycopg cannot store and
    the push fails as a bare server error naming nothing; refused here it
    is the 400 every other bad value in the payload gets."""
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{what}: must be a string")
    return value


def _id(value, what: str) -> str:
    """An id as stored. One past an index entry's size would fail the
    whole push as a bare server error naming nothing."""
    if not key_fits(value):
        raise ValueError(f"{what} {str(value)[:40]!r}… is too long")
    return str(value)


def _obj(value, what: str) -> dict:
    """`raw` is an object the importer reads keys from; absent is empty."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{what}: must be an object")
    return value


def _list_of_objects(value, what: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list) or not all(
            isinstance(x, dict) for x in value):
        raise ValueError(f"{what}: must be a list of objects")
    return value


def _pushed_txn(t: dict) -> base.Transaction:
    """One pushed row, coerced. A row whose record carries Coinbase's own
    native amount takes its amount and its transfer direction from that
    record (ledger_amount): a collector sends the wallet's sign, which is
    the ledger's reversed, and the record is the one thing every door
    agrees on. A row with no such record keeps the amount it was sent,
    in the ledger's sign (positive = money out)."""
    tid = t["id"]
    raw = _obj(t.get("raw"), f"transaction {tid} raw")
    amount = _money(t.get("amount"), f"transaction {tid} amount")
    category = _text(t.get("category_primary"),
                     f"transaction {tid} category_primary")
    from_record = ledger_amount(raw)
    if from_record is not None:
        amount = from_record
        if category in (None, "TRANSFER_IN", "TRANSFER_OUT"):
            category = transfer_label(amount)
    return base.Transaction(
        id=str(tid), account_id=str(t["account_id"]),
        # as_date refuses a year the app cannot read, as a ValueError the
        # route reports as a bad payload
        date=as_date(str(t["date"])[:10]),
        amount=amount,
        name=_text(t["name"], f"transaction {tid} name", required=True),
        merchant_name=_text(t.get("merchant_name"),
                            f"transaction {tid} merchant_name"),
        pending=bool(t.get("pending")),
        category_primary=category,
        category_detailed=_text(t.get("category_detailed"),
                                f"transaction {tid} category_detailed"),
        raw=raw)


def import_payload(conn, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    # U+0000 cannot be stored in text or jsonb and means nothing in a
    # collector's names; dropped once here for every id, name and raw
    payload = strip_nul(payload)
    items = _list_of_objects(payload.get("items"), "items")
    accounts = _list_of_objects(payload.get("accounts"), "accounts")
    txns_in = _list_of_objects(payload.get("transactions"), "transactions")
    if not accounts:
        raise ValueError("payload needs accounts")
    if len(txns_in) > MAX_ROWS:
        raise ValueError(f"too many transactions (max {MAX_ROWS})")

    # --- namespace enforcement, before a single row is written ---------
    # The prefix is DERIVED here, never read from the request.
    prefix = TXN_PREFIX
    acct_ids = [_id(a["id"], "account id") for a in accounts]
    for it in items:
        iid = _id(it["id"], "item id")
        if not iid.startswith(ITEM_PREFIX):
            raise ValueError(f"item id {iid!r} outside the coinbase namespace")
        _text(it.get("institution_name"), f"item {iid} institution_name")
    for a in accounts:
        aid, a_item = str(a["id"]), _id(a["item_id"], "item id")
        if not aid.startswith(ITEM_PREFIX):
            raise ValueError(
                f"account id {aid!r} outside the coinbase namespace")
        if "," in aid:
            # the accounts table refuses the id; refused here it is a 400
            # naming the id instead of an integrity error mid-import, and
            # it names the id the account is stored under, so a collector
            # configured before the rule knows what to send instead
            from .adopt import stored_account_id
            raise ValueError(
                f"account id {aid!r} may not contain a comma; this account "
                f"is stored as {stored_account_id(conn, aid)!r}")
        if not a_item.startswith(ITEM_PREFIX):
            raise ValueError(
                f"account {aid!r} item {a_item!r} outside the coinbase "
                "namespace")
    for t in txns_in:
        tid, t_acct = _id(t["id"], "transaction id"), str(t["account_id"])
        if not tid.startswith(TXN_PREFIX):
            raise ValueError(
                f"transaction id {tid!r} outside the coinbase namespace")
        if t_acct not in acct_ids:
            raise ValueError(
                f"transaction {tid!r} names account {t_acct!r} not in "
                "this push")
    # An id can LOOK namespaced yet already belong to a live aggregator
    # (a stray plaid/simplefin account whose id starts with coinbase-).
    # Refuse to overwrite those — only coinbase/csv/manual are ours.
    foreign = conn.execute(
        """SELECT a.id, i.aggregator FROM accounts a
           JOIN items i ON i.id = a.item_id
           WHERE a.id = ANY(%s) AND i.aggregator NOT IN ('coinbase','csv',
                                                         'manual')""",
        (acct_ids,)).fetchall()
    if foreign:
        raise ValueError(
            "refusing to overwrite account "
            f"{foreign[0]['id']!r} owned by aggregator "
            f"{foreign[0]['aggregator']!r}")
    # An account names an item of this push or one already stored. Refused
    # here it is a 400 naming the item, not an integrity error mid-import.
    known = {str(it["id"]) for it in items}
    known |= {r["id"] for r in conn.execute(
        "SELECT id FROM items WHERE id = ANY(%s)",
        ([str(a["item_id"]) for a in accounts],)).fetchall()}
    for a in accounts:
        if str(a["item_id"]) not in known:
            raise ValueError(
                f"account {str(a['id'])!r} names item {str(a['item_id'])!r}, "
                "which is not in this push")

    def counts():
        return {r["account_id"]: r["n"] for r in conn.execute(
            "SELECT account_id, count(*) n FROM transactions "
            "WHERE account_id = ANY(%s) AND removed=0 "
            "GROUP BY account_id", (acct_ids,)).fetchall()}

    # --- coerce every value the payload supplies, still before a write --
    # Building the rows up here means a bad amount, balance or date is a
    # ValueError with nothing written, rather than a database error
    # somewhere in the middle of the batch.
    acct_rows = [(str(a["item_id"]), base.Account(
        id=str(a["id"]),
        name=_text(a["name"], f"account {a['id']} name", required=True),
        type=_text(a["type"], f"account {a['id']} type", required=True),
        subtype=_text(a.get("subtype"), f"account {a['id']} subtype"),
        mask=_text(a.get("mask"), f"account {a['id']} mask"),
        balance_current=_money_or_none(
            a.get("balance_current"), f"account {a['id']} balance_current"),
        balance_available=_money_or_none(
            a.get("balance_available"),
            f"account {a['id']} balance_available"),
        currency=_text(a.get("currency"), f"account {a['id']} currency"),
        raw=_obj(a.get("raw"), f"account {a['id']} raw")))
        for a in accounts]
    txns = [_pushed_txn(t) for t in txns_in]
    # a record that turned void takes its pending row with it, whatever
    # dates the push restates
    void = [t.id for t in txns if is_void(t.raw)]
    txns = [t for t in txns if not is_void(t.raw)]

    before = counts()
    # One transaction for the whole push. The connection is autocommit,
    # so without this each row commits as it is written: anything
    # raising mid-batch (a value the checks above cannot see, a
    # constraint, a lost connection) leaves the account holding half a
    # restatement — some rows updated, the retirement pass never run —
    # while the caller gets an error saying nothing was applied.
    with conn.transaction():
        # the retirement pass retires rows: the pairing lock first, before
        # any row is written (see reanchor.hold_pairing_lock)
        from .reanchor import hold_pairing_lock
        hold_pairing_lock(conn)
        # and then the merchant-identity lock the resolver inside
        # upsert_transactions takes: pairing, then identity, then rows, the
        # order every ledger writer keeps. Asked for after the rows, it would
        # wait on a rename or the nightly split repair that holds identity
        # and is itself waiting on a row this push has just restated.
        from ..engine import merchant_identity
        merchant_identity._lock_identity(conn)
        # and the people lock, for the same reason: a merchant whose charges
        # the resolver moves takes its person rule along
        from ..engine import people
        people._lock(conn)
        for it in items:
            # Stamp the honest source. aggregator='coinbase' (not
            # 'csv') so the item's origin is visible everywhere the value is
            # load-bearing (namespace refusal, token-import guard).
            # status='archived' keeps a push-fed item out of the worker's
            # hourly pull loop and the stale-connection checks — freshness is
            # the script heartbeat's job (same doctrine as plan_csv). The
            # native CDP connector's items differ by carrying an access_token.
            conn.execute(
                "INSERT INTO items (id, aggregator, institution_name, status,"
                " raw) VALUES (%s,'coinbase',%s,'archived','{}'::jsonb)"
                " ON CONFLICT (tenant_id, id) DO NOTHING",
                (str(it["id"]), it.get("institution_name") or "Coinbase"))
        for item_id, account in acct_rows:
            base.upsert_accounts(conn, item_id, [account])

        base.upsert_transactions(conn, txns)

        # Rows inside the pushed prefix that the source stopped reporting
        # are retired. The scope of "stopped reporting" depends on the
        # push —
        #   * full_replace: the payload IS the account's complete view;
        #     anything absent is retired (the community collector always
        #     sends this).
        #   * otherwise: prune only the DATES each account actually
        #     restates — a sparse push (two anchors years apart) must not
        #     retire every row between them. A date the payload reports is
        #     restated in full; dates it says nothing about keep their rows.
        #     An account with no pushed transactions — including an empty
        #     transactions[] — loses nothing.
        pushed = {t.id for t in txns}
        if payload.get("full_replace"):
            candidates = conn.execute(
                "SELECT id FROM transactions WHERE account_id = ANY(%s)"
                " AND id LIKE %s AND removed=0",
                (acct_ids, prefix + "%")).fetchall()
        else:
            date_sets: dict[str, set[dt.date]] = {}
            for t in txns:
                date_sets.setdefault(t.account_id, set()).add(t.date)
            candidates = []
            for aid, dates in date_sets.items():
                candidates += conn.execute(
                    "SELECT id FROM transactions WHERE account_id = %s"
                    " AND id LIKE %s AND removed=0 AND date = ANY(%s)",
                    (aid, prefix + "%", sorted(dates))).fetchall()
        candidates += conn.execute(
            "SELECT id FROM transactions WHERE account_id = ANY(%s)"
            " AND id = ANY(%s) AND removed=0", (acct_ids, void)).fetchall()
        stale = sorted({r["id"] for r in candidates} - pushed)
        if stale:
            conn.execute(
                "UPDATE transactions SET removed=1 WHERE id = ANY(%s)",
                (stale,))

    # The collector ran and was understood — balances alone are a real
    # push too. The stamp gives the Doctor a heartbeat to judge, so a
    # collector whose keys have expired does not look fine forever.
    from . import heartbeat
    heartbeat.stamp(conn, "coinbase", rows=len(txns), label="Coinbase")
    after = counts()
    bal = {r["id"]: r["balance_current"] for r in conn.execute(
        "SELECT id, balance_current FROM accounts WHERE id = ANY(%s)",
        (acct_ids,)).fetchall()}
    return {"ok": True, "pushed": len(txns), "stale_removed": len(stale),
            "accounts": {aid: {"before": before.get(aid, 0),
                               "after": after.get(aid, 0),
                               "balance": bal.get(aid)}
                         for aid in acct_ids}}
