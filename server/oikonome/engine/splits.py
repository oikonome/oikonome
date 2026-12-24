"""A hand split of one ledger row across categories.

A single charge is often several things — the warehouse-club run that was
groceries and a lawn chair, the payment to a roommate that was rent and the power
bill. A receipt's line items describe a charge but never re-bucket it (see
specs/receipts.md); a split does: the parts written here are what every
per-category rollup sees in place of the row, and they must add up to it.

Rules, enforced here and nowhere else:

  * at least two parts, each a spend category (a Plaid spend primary or a
    custom name — never a transfer, income or loan payment: the whole-row
    spend test never joins the parts, so a flow part would make the
    category rollups and the totals disagree);
  * every part's amount is non-zero and carries the row's sign, to the
    cent; the parts sum to the row's amount to the cent;
  * no category twice — two parts under one category are one part.
  * only a row the spend rollups read can be split (budget.SPEND_ONLY_SQL:
    money out, not a transfer, not a card payment, not on a loan account);
    a split on any other row would be shown and counted nowhere.

The split is an overlay. The row's own category_override / category_primary
are untouched, so the sync, the bill pass and the store matchers need know
nothing; removing the split hands the row back to them whole.

Not every split is a person's. A store matcher writes the parts a matched
receipt's items name (source = 'amazon' / 'costco', see store_match) and
recomputes them on every run; a hand split (source = 'user') outranks them
and is never touched by that recompute. The door here always writes the
person's; a person removing a store's split pins the row's category, so the
next run reads the row as answered and leaves it whole.
"""
from __future__ import annotations

import math

from . import categories as _cats
from .budget import SPEND_ONLY_SQL
# far past any charge a household ledger holds, and far inside what a
# double rounds to exact cents
from .compat import MAX_AMOUNT

MAX_PARTS = 20
MAX_CATEGORY_LEN = 80


class SplitError(ValueError):
    """A split a person wrote that cannot be stored — the message says why,
    in words the client shows as-is."""


def _cents(x: float) -> int:
    return int(round(x * 100))


def _money(x) -> bool:
    """A number that can be a charge: JSON hands over NaN and infinity as
    floats and a 400-digit integer as an int, and rounding any of them to
    cents raises ValueError/OverflowError — an unhandled 500 at the door
    instead of a refusal that names the part."""
    try:
        f = float(x)
    except OverflowError:
        return False
    return math.isfinite(f) and abs(f) <= MAX_AMOUNT


def validate(row_amount: float, parts: list) -> list[dict]:
    """Check `parts` ([{category, amount}, …]) against the row's amount and
    return them normalised (stripped category, amount rounded to the cent,
    in the order given). Raises SplitError with the reason otherwise."""
    if not isinstance(parts, list):
        raise SplitError("parts must be a list")
    if len(parts) < 2:
        raise SplitError("a split needs at least two parts")
    if len(parts) > MAX_PARTS:
        raise SplitError(f"at most {MAX_PARTS} parts")
    if row_amount is None or not _money(row_amount) or _cents(row_amount) == 0:
        raise SplitError("a zero-amount row cannot be split")
    out: list[dict] = []
    seen: set[str] = set()
    sign = 1 if row_amount > 0 else -1
    total = 0
    for i, p in enumerate(parts, 1):
        if not isinstance(p, dict):
            raise SplitError(f"part {i} must be an object")
        cat = p.get("category")
        if not isinstance(cat, str) or not cat.strip():
            raise SplitError(f"part {i} needs a category")
        cat = cat.strip()
        if len(cat) > MAX_CATEGORY_LEN:
            raise SplitError(f"part {i}: category name too long")
        if cat.upper() in _cats.FLOW:
            raise SplitError(
                "a part must be a spending category — transfers, income and "
                "loan payments are decided for the whole row")
        if cat in seen:
            raise SplitError(f"{cat.replace('_', ' ')} appears twice")
        seen.add(cat)
        amt = p.get("amount")
        if (isinstance(amt, bool) or not isinstance(amt, (int, float))
                or not _money(amt)):
            raise SplitError(f"part {i} needs an amount")
        c = _cents(float(amt))
        if c == 0:
            raise SplitError(f"part {i} has no amount")
        if c * sign < 0:
            raise SplitError("every part must go the same way as the charge")
        total += c
        out.append({"category": cat, "amount": c / 100})
    if total != _cents(row_amount):
        diff = (_cents(row_amount) - total) / 100
        raise SplitError(
            f"the parts must add up to the charge — {abs(diff):.2f} "
            f"{'left over' if diff > 0 else 'too much'}")
    return out


def for_txn(conn, txn_id: str) -> list[dict]:
    return [{"category": r["category"], "amount": r["amount"]}
            for r in conn.execute(
                "SELECT category, amount FROM transaction_splits "
                "WHERE txn_id = %s ORDER BY line", (txn_id,)).fetchall()]


# The spend test the rollups apply to a row, as SQL on `t`: a split
# re-buckets spending, so a row no spend rollup reads — a refund, a
# transfer, a card payment, the loan side of a payment — would carry parts
# nobody counts. Exactly budget.SPEND_ONLY_SQL (the predicate _spend_rows
# and reporting.SPEND_WHERE share) and nothing stricter: a row the rollups
# count is a row a person may split, whatever category it wears — the
# parts themselves refuse flow categories. Deliberately not `removed`: a
# retired row's split is waiting to follow its charge. The ledger row
# carries it as `splittable`, so the clients offer Split where this does.
SPLITTABLE_SQL = f"TRUE {SPEND_ONLY_SQL}"


def splittable(conn, txn_id: str) -> bool:
    """Would the split door take this row? False for a row that does not
    exist."""
    row = conn.execute(
        f"SELECT ({SPLITTABLE_SQL}) AS ok FROM transactions t WHERE t.id = %s",
        (txn_id,)).fetchone()
    return bool(row and row["ok"])


def set_split(conn, txn_id: str, parts: list, *,
              dry_run: bool = False) -> list[dict]:
    """Replace the row's split with `parts` (validated against the row's
    current amount). Returns the stored parts. Raises SplitError, or
    LookupError when the row does not exist.

    The amount is read under a row lock in the same transaction as the
    write: read before it, a sync posting a new amount in between would
    leave parts adding up to a total the bank never charged, written after
    the stale sweep had already looked.

    A save keeps or drops each old line's people, so it holds the people
    lock before the row (unbounded here; a request door takes it bounded
    first, and this re-take is free). A dry run writes nothing and takes
    none."""
    with conn.transaction():
        if not dry_run:
            from . import people as _people
            _people._lock(conn)
        row = conn.execute(
            f"""SELECT t.amount, ({SPLITTABLE_SQL}) AS spend
                  FROM transactions t
                 WHERE t.id = %s AND t.removed = 0 FOR UPDATE OF t""",
            (txn_id,)).fetchone()
        if not row:
            raise LookupError(txn_id)
        if not row["spend"]:
            raise SplitError(
                "only spending can be split — refunds, transfers and card "
                "payments count as one whole row")
        clean = validate(row["amount"], parts)
        if dry_run:
            return clean
        # whose each of the person's own lines was: a line that survives
        # the re-split unchanged (same category, same amount) keeps it; a
        # store's lines carry none (specs/person-attribution.md)
        kept = kept_people(conn, txn_id, clean)
        conn.execute("DELETE FROM transaction_splits WHERE txn_id = %s",
                     (txn_id,))
        for i, p in enumerate(clean, 1):
            conn.execute(
                "INSERT INTO transaction_splits (txn_id, line, category, amount,"
                " source, people) VALUES (%s, %s, %s, %s, 'user', %s)",
                (txn_id, i, p["category"], p["amount"], kept[i - 1]))
    return clean


def _match_people(conn, txn_id: str, clean: list) -> tuple[list, list]:
    """The ONE keep rule of a re-split: each new part takes the people of
    an old hand-made line with the same category and amount (each old line
    used once). Returns (each new part's people or None, the old lines
    with people that no new part keeps)."""
    old = [dict(r) for r in conn.execute(
        "SELECT line, category, amount, people FROM transaction_splits "
        "WHERE txn_id = %s AND source = 'user' AND people IS NOT NULL "
        "ORDER BY line", (txn_id,))]
    out = []
    for p in clean:
        hit = next((o for o in old if o["category"] == p["category"]
                    and _cents(o["amount"]) == _cents(p["amount"])), None)
        if hit is not None:
            old.remove(hit)
        out.append(hit["people"] if hit else None)
    return out, old


def kept_people(conn, txn_id: str, clean: list) -> list:
    """For each new part, the people the re-split keeps for it (jsonb or
    None) — `_match_people`'s first half."""
    from .compat import jsonb
    return [jsonb(p) if p is not None else None
            for p in _match_people(conn, txn_id, clean)[0]]


def dropped_people(conn, txn_id: str, clean: list) -> list[dict]:
    """The old hand-made lines whose people a re-split into `clean` would
    lose — `_match_people`'s second half, what the save itself does."""
    return _match_people(conn, txn_id, clean)[1]


def source_of(conn, txn_id: str) -> str | None:
    """Who wrote the row's split: 'user', a store's kind, or None when the
    row is not split. Every part of one split carries the same source."""
    row = conn.execute(
        "SELECT source FROM transaction_splits WHERE txn_id = %s "
        "ORDER BY line LIMIT 1", (txn_id,)).fetchone()
    return row["source"] if row else None


def clear_split(conn, txn_id: str) -> str | None:
    """Drop the row's split. Returns the source of the split that was there,
    None when the row had none — the caller decides whether a person
    removing a machine's parts also has to pin the row (api.clear_split).

    The charge's row is locked first, as set_split and the store matcher
    lock it before they write parts: taking the parts first would hold the
    two in the opposite order, and a removal racing one of them could
    deadlock instead of waiting its turn."""
    with conn.transaction():
        conn.execute("SELECT 1 FROM transactions WHERE id = %s FOR UPDATE",
                     (txn_id,))
        src = source_of(conn, txn_id)
        conn.execute("DELETE FROM transaction_splits WHERE txn_id = %s",
                     (txn_id,))
    return src


def _same_parts(conn, a: str, b: str) -> bool:
    """Whether two rows are split into the same categories and amounts."""
    got = {a: [], b: []}
    for r in conn.execute(
            "SELECT txn_id, category, amount FROM transaction_splits "
            "WHERE txn_id = ANY(%s)", ([a, b],)):
        got[r["txn_id"]].append((r["category"], _cents(r["amount"])))
    return sorted(got[a]) == sorted(got[b])


def move_split(conn, old_id: str, new_id: str) -> int:
    """Hand `old_id`'s split to `new_id` — the same charge under the id it
    lives on — when the row it hangs on is retired. Returns the parts moved.

    All or nothing: a split is several rows that only mean anything
    together, so it never lands beside, or over, parts `new_id` already
    has. What stays on `old_id` is deleted only when it is exactly the
    split `new_id` holds; a differing one is somebody's answer and stays
    put, people and all, for the re-anchor sweep to count, not to destroy.
    The people a person named on a part are part of that answer: between
    two rows split the same way they move onto the live row's own part
    where nobody has said whose it is there (on the part or on the
    charge), and otherwise stay. A move onto a row of another amount is
    left to `drop_stale`, which judges the parts against the row that
    counts.

    Rank decides first: a person's split (source 'user') outranks a
    store's, which is only its matcher's reading of a receipt and is
    recomputed on every run. When the retired row carries the person's
    parts, the live row's store parts give way to them — left blocking,
    the person's answer would stay stranded on a row no rollup reads.
    A store's parts never displace a person's, and two splits of the same
    rank are never mixed. Callers lock the rows (`transactions`) before
    reaching here, the order every split writer keeps."""
    conn.execute(
        """DELETE FROM transaction_splits
            WHERE txn_id = %s AND source <> 'user' AND EXISTS
                  (SELECT 1 FROM transaction_splits
                    WHERE txn_id = %s AND source = 'user')""",
        (new_id, old_id))
    n = conn.execute(
        """UPDATE transaction_splits SET txn_id = %s
            WHERE txn_id = %s AND NOT EXISTS
                  (SELECT 1 FROM transaction_splits WHERE txn_id = %s)""",
        (new_id, old_id, new_id)).rowcount
    if _same_parts(conn, old_id, new_id):
        # each part's people move to its twin and leave the retired part:
        # left behind, the next sweep would hand them over again after a
        # person cleared the live line
        conn.execute(
            """UPDATE transaction_splits s SET people = o.people
                 FROM transaction_splits o, transactions tn, transactions told
                WHERE s.txn_id = %s AND o.txn_id = %s
                  AND o.category = s.category AND o.amount = s.amount
                  AND s.source = 'user' AND o.source = 'user'
                  AND s.people IS NULL AND o.people IS NOT NULL
                  AND tn.id = s.txn_id AND told.id = o.txn_id
                  AND (tn.people_override IS NULL
                       OR tn.people_override = told.people_override)""",
            (new_id, old_id))
        conn.execute(
            """UPDATE transaction_splits o SET people = NULL
                 FROM transaction_splits s
                WHERE o.txn_id = %s AND s.txn_id = %s
                  AND s.category = o.category AND s.amount = o.amount
                  AND s.people = o.people""",
            (old_id, new_id))
        conn.execute(
            """DELETE FROM transaction_splits
                WHERE txn_id = %s AND NOT EXISTS (
                      SELECT 1 FROM transaction_splits
                       WHERE txn_id = %s AND people IS NOT NULL)""",
            (old_id, old_id))
    return n


def _stale_sql(sp: str) -> str:
    """True when the split on `{sp}.txn_id` no longer holds against its row
    `t`, read as of the statement running it."""
    return (f"""(ROUND((SELECT SUM(x.amount) FROM transaction_splits x
                        WHERE x.txn_id = {sp}.txn_id)::numeric, 2)
                 <> ROUND(t.amount::numeric, 2)
                 OR NOT ({SPLITTABLE_SQL}))""")


def stale(conn) -> list[str]:
    """Rows whose split no longer holds: the amount moved out from under
    it (a pending charge that posted for a different total), so a rollup
    would count the parts' sum, not the row; or the row stopped passing
    the spend test (a person made it a transfer, say), so no rollup reads
    the parts while the ledger still shows them. A category a machine pass
    stamps is judged only through that same test, never on its own. The
    sync path calls this to drop those splits rather than carry a lie."""
    return [r["txn_id"] for r in conn.execute(
        f"""SELECT DISTINCT sp.txn_id
             FROM transaction_splits sp
             JOIN transactions t ON t.tenant_id = sp.tenant_id AND t.id = sp.txn_id
            WHERE {_stale_sql("sp")}
            ORDER BY sp.txn_id"""
    ).fetchall()]


def drop_stale(conn) -> int:
    """Delete the stale splits. The condition is judged again inside the
    DELETE: a person re-splitting a row between the listing and the
    delete wrote parts that hold, and deleting by id alone would throw
    them away with the stale ones."""
    # the person's word on whose each line is outlives the lines: kept on
    # the charge and the lines dropped in one transaction, under the
    # people lock taken before anything is read (unbounded: a worker)
    from . import people as _people
    with conn.transaction():
        _people._lock(conn)
        ids = stale(conn)
        if not ids:
            return 0
        return _drop_stale(conn, ids)


def _drop_stale(conn, ids) -> int:
    from . import attribution
    attribution.keep_lines_as_charge(conn, [
        r["txn_id"] for r in conn.execute(
            f"""SELECT DISTINCT sp.txn_id FROM transaction_splits sp
                  JOIN transactions t ON t.tenant_id = sp.tenant_id
                                     AND t.id = sp.txn_id
                 WHERE sp.txn_id = ANY(%s) AND {_stale_sql("sp")}""",
            (ids,))])
    return conn.execute(
        f"""DELETE FROM transaction_splits sp USING transactions t
             WHERE sp.txn_id = ANY(%s)
               AND t.tenant_id = sp.tenant_id AND t.id = sp.txn_id
               AND {_stale_sql("sp")}""", (ids,)).rowcount
