"""What a person wrote on a transaction follows the charge, not the row id.

A transaction is retired (`removed = 1`) in several ways that are not the
pending→posted settlement: a removal delta after an Item re-link retires a
posted row while the same charge lives on under the new Item's id; a
stateless connector re-sends its window and a held charge vanishes; a
full-replace push restates an account. Every read hides removed rows, so a
category, a note, a receipt, a reimbursement pairing or a business tag left
on one is invisible from that moment, to every read and every export.
The settlement carry in `sync/base.py`
covers only the path where the aggregator names the predecessor.

This module is the general answer: for every removed row that still carries
something a person wrote, find the ONE live row that is the same charge —
same account, same amount, dated within a week, preferring the same name —
and move the children over, guarded so a child the live row already has is
never overwritten (notes are appended, exact duplicates dropped). Two
look-alikes is ambiguous and is left alone and counted; no look-alike is
counted too. Runs after every removal and once a night, and by hand as
`oikonome reanchor-stranded`.
"""
from __future__ import annotations

import contextlib
import logging
import re

from ..engine.categories import OVERRIDE_RANK

log = logging.getLogger(__name__)

# the tables that anchor a person's work to a transaction id
CHILD_TABLES = (
    ("manual_categories", "transaction_id"),
    ("transaction_notes", "txn_id"),
    ("business_flags", "txn_id"),
    ("business_txn_class", "txn_id"),
    ("reimburse_flags", "txn_id"),
    ("receipts", "txn_id"),
    ("amazon_matches", "transaction_id"),
    ("costco_matches", "transaction_id"),
    ("equity_movement", "txn_id"),
    ("transaction_splits", "txn_id"),
    # what a person said about the charge's payee (specs/payee-answers.md)
    ("payee_answers", "txn_id"),
)

# One row per transaction, with the columns that make two of them the SAME
# answer. A child that cannot move because the live row has its own stays on
# the retired row unless it is a copy of what is already there — losing a
# person's differing answer to a hidden row is not a tidy-up, it is a
# deletion.
ONE_PER_TXN = (
    ("manual_categories", "transaction_id",
     ("category", "bill_id", "link_prior")),
    ("business_flags", "txn_id", ()),
    ("business_txn_class", "txn_id",
     ("bucket", "sched_c_line", "note", "interest_amount")),
    ("reimburse_flags", "txn_id", ("partial", "expected")),
    ("amazon_matches", "transaction_id", ("dedup_key",)),
    ("costco_matches", "transaction_id", ("dedup_key",)),
    ("payee_answers", "txn_id",
     ("verdict", "payee_key", "bank_line", "feed_name")),
)

# The kinds of override a person's own outranks (categories.OVERRIDE_RANK)
_MACHINE_KINDS = [k for k in OVERRIDE_RANK if k != "user"]

# Letters and digits of any script: a household's merchants are not all
# spelled in ASCII, and a name that tokenises to nothing can never match.
_WORD = re.compile(r"[^\W_]+")


def _line(name: str | None) -> str:
    """A statement line reduced to what makes it the same line: case and
    runs of whitespace dropped, nothing else."""
    return " ".join((name or "").casefold().split())


def _tokens(name: str | None) -> list[str]:
    """The words of a statement line that carry identity.

    The line goes through the merchant canonicaliser first, so a payment
    processor's prefix ('PAYPAL *', 'SQ *'), a store number or a trailing
    city is not mistaken for the payee: two unrelated sellers paid through
    one processor share a prefix and nothing else. Pure numbers carry no
    identity either."""
    if not name:
        return []
    from ..engine.merchant_dedup import canonical_merchant
    label = canonical_merchant(name) or name
    return [w for w in _WORD.findall(label.casefold()) if not w.isdigit()]


def _same_payee(a: str | None, b: str | None) -> bool:
    """Do two statement lines name the same payee?

    The same charge re-numbered usually keeps its line verbatim, and that
    alone is evidence in any script. Beyond it, a hold that posts can gain
    or lose a store number or a processor prefix, so equality alone would
    refuse honest carries: the same identifying words, or one line's words
    contained in the other's, is evidence enough. A shared leading word is
    NOT — one brand sells unrelated things under one first word, and moving
    a receipt onto the wrong charge is worse than leaving it where it is.
    No words at all is no evidence and no match."""
    la, lb = _line(a), _line(b)
    if la and la == lb:
        return True
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    sa, sb = set(ta), set(tb)
    return sa <= sb or sb <= sa


def _names(row: dict) -> tuple:
    """Every string that can name this row's payee.

    The merchant name (else the bank line), the bank line itself, and an
    aggregator name the resolver moved OFF the row's key. The set-aside name
    is still evidence of what the charge was: a hold and its posted twin are
    often spelled differently by the bank ('CORNER DELI' settling as
    'CORNER DELI MKT 0001'), and the aggregator's one name for both
    is then the only string the two share. Leaving it out strands the
    person's note and receipt on a row no read will ever show again."""
    return (row["mname"], row["name"], row.get("aside"))


def _same_aside(row: dict, cand: dict) -> bool:
    """Do the two rows wear the same aggregator name, one of them with it
    set aside? Exact equality, as the other tie-breaks are: breaking a tie
    is about being SURE which look-alike is the charge, and a token subset
    is not sure."""
    a, b = row.get("aside"), cand.get("aside")
    return bool((a and a in (b, cand["mname"])) or (b and b == row["mname"]))


def _looks_like(row: dict, cand: dict) -> bool:
    """Any name the retired row wears against any the candidate wears — a
    re-link can restate the merchant name while the raw line stays put, and
    vice versa."""
    return any(_same_payee(x, y)
               for x in _names(row) for y in _names(cand))


# A row (alias t) that carries a child or an override of its own.
WORKED_ON_SQL = (
    "(t.category_override IS NOT NULL OR t.override_source IS NOT NULL"
    " OR t.owner_override IS NOT NULL OR t.people_override IS NOT NULL"
    " OR t.entity_id IS NOT NULL"
    + "".join(f" OR EXISTS (SELECT 1 FROM {t} c WHERE c.{col} = t.id)"
              for t, col in CHILD_TABLES)
    + " OR EXISTS (SELECT 1 FROM reimbursements r"
      " WHERE r.expense_id = t.id OR r.reimburse_id = t.id))")


def stranded(conn, ids: list[str] | None = None) -> list[dict]:
    """Removed rows that still carry a child or an override of their own.

    An override kind with no pin under it counts: a person's "use
    automatic" is an EMPTY pin wearing their kind, and on a row with no
    note or receipt it is the only thing there is to carry. Leave it and
    the twin arrives wearing no kind, which the store and bill passes read
    as a row nobody ever touched and stamp a category back onto.

    A row a PERSON retired by hand (`retired_at`) is excluded: they said
    that hold is not a charge, the retirement is meant to be reversible by
    flipping one column back, and when such a hold does post the aggregator
    names it as the predecessor — so the settlement carry moves the work
    with the link in hand instead of this module guessing at one. The
    twin dedup stamps the same column on the row it retires, after running
    this module's own move onto the survivor it chose: what that left
    behind is an answer the survivor refused, which no twin hunt can place
    either."""
    # A receipt a person took off this row is NOT a reason on its own: the
    # twin search guesses by amount and name, and a guess can land on a
    # different same-cents purchase and rewrite the refusal onto a charge
    # the person never refused. A hold settling hands its successor over
    # by name (the settlement carry), and the matcher already holds back
    # from a charge whose retired look-alike was refused; a row moved for
    # reasons of its own still takes the refusal along in `_move`.
    scope = "AND t.id = ANY(%s)" if ids is not None else ""
    return conn.execute(
        f"""SELECT t.id, t.account_id, t.date, t.amount, t.name,
                   COALESCE(t.merchant_name, t.name) AS mname,
                   t.merchant_name_set_aside AS aside,
                   t.category_override, t.owner_override, t.entity_id,
                   t.people_override, t.pending,
                   t.raw->>'transacted_at' AS transacted_at
              FROM transactions t
             WHERE t.removed <> 0 AND t.retired_at IS NULL {scope}
               AND {WORKED_ON_SQL}""",
        ((ids,) if ids is not None else ())).fetchall()


def find_twin(conn, row: dict) -> tuple[str | None, str]:
    """(live id, verdict): the one live row that is the same charge.

    Same account and amount, inside a week of the retired row, and wearing
    the same payee. Several candidates narrow to the ones wearing the same
    name exactly; still several is 'ambiguous' and nothing moves — a
    repeated coffee is not a re-numbered charge.

    The window stops SHORT of seven days on either side and one candidate
    still has to look like the same payee: a charge of the same amount
    exactly a week away is what a weekly subscription looks like, and a
    lone same-amount stranger is a different purchase that happened to cost
    the same. Either would take the person's note and receipts onto a
    charge they never wrote them about.

    A retired HOLD looks forward only. Its own charge posts on its day or
    after, so a row dated before it is an earlier purchase, most often
    yesterday's of the same thing; matched, a hold that was cancelled, or
    dropped a sync before it posts, would leave its note there for good.
    The one feed that can date a charge before its hold is the one that
    dates a hold by the clock, on the UTC calendar: an evening purchase's
    hold reads a day late. Both rows then carry the same instant, and a
    row a day earlier counts only with that. A hold with nothing after it
    keeps its work and is looked at again.

    A posted row that names the retired one as its pending authorization
    is its twin whatever it settled at: a tip, a fuel pre-auth posting at
    the pump total. The feed stored that link at settlement, so no amount
    or name has to vouch for it — but it must still be on the same account,
    as the settlement itself requires."""
    linked = conn.execute(
        """SELECT id FROM transactions
            WHERE removed = 0 AND id <> %s AND account_id = %s
              -- the column where the settlement wrote it (restore and adopt
              -- re-key only the column), else the feed's raw field
              AND (pending_transaction_id = %s
                   OR (pending_transaction_id IS NULL
                       AND raw->>'pending_transaction_id' = %s))
            ORDER BY id""",
        (row["id"], row["account_id"], row["id"], row["id"])).fetchall()
    if len(linked) == 1:
        return linked[0]["id"], "matched"
    cands = conn.execute(
        """SELECT id, COALESCE(merchant_name, name) AS mname, name,
                  merchant_name_set_aside AS aside, date
             FROM transactions
            WHERE removed = 0 AND id <> %s AND account_id = %s
              AND abs(amount - %s) < 0.005
              AND date > %s - 7 AND date < %s + 7
              AND (NOT %s OR date >= %s
                   OR (date = %s - 1 AND raw->>'transacted_at' = %s))
            ORDER BY abs(date - %s), id""",
        (row["id"], row["account_id"], row["amount"], row["date"],
         row["date"], bool(row["pending"]), row["date"], row["date"],
         row["transacted_at"], row["date"])).fetchall()
    if not cands:
        return None, "no_twin"
    if len(cands) > 1:
        same = [c for c in cands if c["mname"] == row["mname"] or c["name"] == row["name"]]
        if len(same) != 1:
            # the set-aside name gets a say only where the strings the ledger
            # shows leave a tie, so a candidate wearing the retired row's own
            # bank line is never passed over for one wearing a name that was
            # moved off a key
            picked = {c["id"] for c in same}
            same = same + [c for c in cands
                           if c["id"] not in picked and _same_aside(row, c)]
        if len(same) == 1:
            return same[0]["id"], "matched"
        return None, "ambiguous"
    if not _looks_like(row, cands[0]):
        return None, "no_twin"
    return cands[0]["id"], "matched"


def carry(conn, old_id: str, new_id: str) -> dict | None:
    """Move everything a person wrote on `old_id` onto `new_id`, never
    overwriting what `new_id` already has. Returns rows moved per table, or
    None when the pair no longer qualifies.

    The whole move is one transaction and it starts by locking both rows
    and reading their state again. The scan that chose this pair ran
    earlier, and a full-replace pull restating an account in the meantime
    un-retires the source row (or retires the twin) — carrying then empties
    a row that is live again, in front of the person reading it. Both ids
    are locked in one ordered statement so two sweeps meeting on the same
    pair queue instead of deadlocking."""
    with conn.transaction():
        return _move(conn, old_id, new_id)


def hold_pairing_lock(conn) -> None:
    """Take the lock every reimbursement pairing write takes, for the rest
    of the enclosing transaction.

    Every writer that retires a row calls this BEFORE it touches any
    transaction row. A link being made on a row meanwhile then either
    commits first — its pair is there for whatever carries the row's
    children — or waits and finds the row retired. Unlocked, a link that
    read the row as live could commit its pair after the retire, onto a row
    no list shows and nobody can unlink. Taking it before any row write
    keeps one lock order everywhere (pairing lock, then rows), so a link
    holding the lock and a retire holding a row can never wait on each
    other.

    It is a Postgres transaction-scoped advisory lock: a session that
    already holds it gets it again at once, so a retire nested inside
    another locked write cannot deadlock on itself. Outside a transaction
    it would release the instant the statement returned, so callers hold
    one open around it. Imported lazily, as the settlement in base.py
    does, so the sync package carries no load-time dependency on the web
    layer."""
    from ..web.data import _REIMB_LOCK
    conn.execute(_REIMB_LOCK)


def hold_pairing_and_people_locks(conn) -> None:
    """`hold_pairing_lock`, then the household's people lock, for a step
    that moves a charge or an account with whatever names its person (a
    twin's or a hold's people, a re-id's copy, a relink's or a merge's
    account person): the people lock straight after pairing, before any
    row and before the settings row, the one order every holder keeps
    (specs/person-attribution.md, "Locks"), so a person's removal never
    reads the id between its old place and its new one. Unbounded: a
    sync, a worker or the CLI waits; a person's door holds neither for
    longer than its own short write."""
    hold_pairing_lock(conn)
    from ..engine import people as _people
    _people._lock(conn)


# How long a person's request waits for a household lock (pairing,
# storage, identity) before it answers "busy, try again".
REQUEST_LOCK_WAIT_MS = 5 * 1000


@contextlib.contextmanager
def bounded_lock_wait(conn, ms: int = REQUEST_LOCK_WAIT_MS):
    """Inside the caller's transaction: every lock asked for in the body
    waits at most `ms`, then fails with LockNotAvailable — which the web
    layer answers 503 "busy, try again" — instead of waiting as long as
    the holder runs.

    For request doors only. A restore holds the household's locks for
    its whole transaction, minutes on a large archive; a person's edit
    that queued behind it would pin one of the instance's few pooled
    connections for all that time, and a handful of them take the pool
    from every other household. Workers, syncs and the restore itself
    keep the unbounded wait: they have no one waiting on an answer and
    would only fail work that would have gone through.

    The previous wait is put back after the body, so the bound covers the
    locks the body takes and nothing after it; a shorter wait already in
    force is kept. A body that fails leaves the transaction aborted, and
    the transaction-local setting goes with it on rollback."""
    prior = conn.execute(
        "SELECT current_setting('lock_timeout') AS t").fetchone()["t"]
    conn.execute(
        "SELECT set_config('lock_timeout', CASE WHEN %(p)s <> '0' AND"
        " %(p)s::interval <= make_interval(secs => %(ms)s / 1000.0)"
        " THEN %(p)s ELSE %(ms)s || 'ms' END, true)",
        {"p": prior, "ms": int(ms)})
    yield
    conn.execute("SELECT set_config('lock_timeout', %s, true)", (prior,))


def hold_pairing_lock_for_request(conn) -> None:
    """`hold_pairing_lock` for a person's request: the same lock, waited
    on at most REQUEST_LOCK_WAIT_MS (`bounded_lock_wait`)."""
    with bounded_lock_wait(conn):
        hold_pairing_lock(conn)


def let_go_of_taken(conn, new_ids: list[str], old_ids: list[str]) -> None:
    """Each retired row (`old_ids`, beside the live row that carries its
    charge on) lets go of exactly what the live row took from it: its own
    overrides, and a note whose words are on the live row.

    Left behind, a copy reads as an answer the live row has yet to be given,
    and what a person later clears there comes back. An answer the live row
    refused stays: nulling that one would destroy it, not tidy up. A row
    that is not retired is not touched."""
    pairs = "unnest(%s::text[], %s::text[]) AS v(new_id, old_id)"
    conn.execute(
        f"""DELETE FROM transaction_notes l
             USING {pairs}, transaction_notes k, transactions t
            WHERE l.txn_id = v.old_id AND k.txn_id = v.new_id
              AND t.id = v.old_id AND t.removed <> 0
              AND position(l.note in k.note) > 0""", (new_ids, old_ids))
    gone = ("k.category_override IS NOT DISTINCT FROM l.category_override"
            " AND k.override_source IS NOT DISTINCT FROM l.override_source")
    conn.execute(
        f"""UPDATE transactions l SET
               category_override = CASE WHEN {gone}
                    THEN NULL ELSE l.category_override END,
               override_source   = CASE WHEN {gone}
                    THEN NULL ELSE l.override_source END,
               owner_override = CASE
                    WHEN k.owner_override IS NOT DISTINCT FROM l.owner_override
                    THEN NULL ELSE l.owner_override END,
               people_override = CASE
                    WHEN k.people_override IS NOT DISTINCT FROM l.people_override
                    THEN NULL ELSE l.people_override END,
               entity_id = CASE
                    WHEN k.entity_id IS NOT DISTINCT FROM l.entity_id
                    THEN NULL ELSE l.entity_id END
           FROM {pairs}
           JOIN transactions k ON k.id = v.new_id
          WHERE l.id = v.old_id AND l.removed <> 0""", (new_ids, old_ids))


def _yield_to_the_persons_category(conn, old_id: str, new_id: str) -> None:
    """A bill's or a store's stamp on the live row gives way when the
    retired row carries a person's own category (or their "use automatic"),
    so the move that follows finds the place free.

    Those passes run hourly and reach a renumbered charge before the
    re-anchor does; their stamp is no answer the live row has been given.
    The rank is `categories.override_outranks`: only the kinds a person
    outranks yield, and an override of no recorded kind is kept, since a
    person may have set it. What goes with the stamp is what goes when a
    person picks a category on the row itself (web.data.set_category): the
    bill's mark and the store's split parts. The item match stays, as it
    does there."""
    gives_way = conn.execute(
        """UPDATE transactions k
              SET category_override = NULL, override_source = NULL
             FROM transactions l
            WHERE k.id = %s AND l.id = %s
              AND l.override_source = 'user'
              AND k.override_source = ANY(%s)
              AND NOT EXISTS (SELECT 1 FROM manual_categories m
                               WHERE m.transaction_id = k.id
                                 AND m.bill_id IS NULL)""",
        (new_id, old_id, _MACHINE_KINDS)).rowcount
    if gives_way:
        conn.execute("DELETE FROM manual_categories WHERE transaction_id = %s",
                     (new_id,))
        conn.execute("DELETE FROM transaction_splits"
                     " WHERE txn_id = %s AND source <> 'user'", (new_id,))


def _move(conn, old_id: str, new_id: str) -> dict | None:
    """The move itself; `carry` holds the transaction around it."""
    # before the row locks below, in the one order every pairing writer
    # uses; the people lock next, as the move carries the charge's people
    hold_pairing_and_people_locks(conn)
    state = {r["id"]: r["removed"] for r in conn.execute(
        "SELECT id, removed FROM transactions WHERE id = ANY(%s) "
        "ORDER BY id FOR UPDATE", ([old_id, new_id],)).fetchall()}
    if not state.get(old_id) or state.get(new_id) != 0:
        return None
    moved: dict[str, int] = {}
    _yield_to_the_persons_category(conn, old_id, new_id)
    # The row's own overrides: the live row keeps its own answer if it has
    # one, and the pin travels WITH the kind that wrote it. A carried pin
    # whose kind was left behind reads as one nobody set, which the store
    # and bill passes are free to overwrite; and a person's "use automatic"
    # is an EMPTY pin with their kind on it, so a live row holding one has
    # its own answer even though the pin itself is null.
    took = "k.category_override IS NULL AND k.override_source IS NULL"
    conn.execute(
        f"""UPDATE transactions k SET
               category_override = CASE WHEN {took}
                    THEN l.category_override ELSE k.category_override END,
               override_source   = CASE WHEN {took}
                    THEN l.override_source ELSE k.override_source END,
               owner_override    = COALESCE(k.owner_override, l.owner_override),
               people_override   = COALESCE(k.people_override, l.people_override),
               -- who used the card: a fact the feed sent, kept when the
               -- survivor's copy did not say
               card_user         = COALESCE(k.card_user,      l.card_user),
               entity_id         = COALESCE(k.entity_id,      l.entity_id)
           FROM transactions l WHERE k.id = %s AND l.id = %s""",
        (new_id, old_id))
    # notes: one per row — the live row's own note keeps the retired one's
    # words appended rather than losing them
    conn.execute(
        """UPDATE transaction_notes k
              SET note = k.note || E'\\n' || l.note, updated_at = now()
             FROM transaction_notes l
            WHERE k.txn_id = %s AND l.txn_id = %s AND l.note <> ''
              AND position(l.note in k.note) = 0""",
        (new_id, old_id))
    n = conn.execute(
        """UPDATE transaction_notes SET txn_id = %s
            WHERE txn_id = %s AND NOT EXISTS
                  (SELECT 1 FROM transaction_notes WHERE txn_id = %s)""",
        (new_id, old_id, new_id)).rowcount
    moved["transaction_notes"] = n
    # a reimbursement link's pin remembers the category it set aside
    # (web.data._stamp_link_category). Where both rows were linked and only
    # one remembers, both do: the copy then goes as the copy it is, and
    # undoing the link on the live row still puts the person's choice back.
    conn.execute(
        """UPDATE manual_categories m SET link_prior = o.link_prior
             FROM manual_categories o
            WHERE m.transaction_id = ANY(%s) AND o.transaction_id = ANY(%s)
              AND m.transaction_id <> o.transaction_id
              AND m.category = o.category
              AND m.link_made AND o.link_made
              AND m.link_prior IS NULL AND o.link_prior IS NOT NULL""",
        ([old_id, new_id], [old_id, new_id]))
    # one-row-per-transaction tables: move unless the live row has its own.
    # Two retired rows can point at one live row — the first moves, and the
    # second must not have its answers deleted for arriving late — so what
    # stays is deleted only when it is a copy of what the live row holds.
    for table, col, cols in ONE_PER_TXN:
        n = conn.execute(
            f"""UPDATE {table} SET {col} = %s
                 WHERE {col} = %s AND NOT EXISTS
                       (SELECT 1 FROM {table} WHERE {col} = %s)""",
            (new_id, old_id, new_id)).rowcount
        moved[table] = n
        same = " AND ".join(f"l.{c} IS NOT DISTINCT FROM k.{c}" for c in cols)
        conn.execute(
            f"""DELETE FROM {table} l USING {table} k
                 WHERE l.{col} = %s AND k.{col} = %s
                   {"AND " + same if same else ""}""",
            (old_id, new_id))
    # a hand split is several rows that only mean anything together: all
    # of them move or none, and a live row's own split is never mixed with
    # or replaced by the retired row's
    from ..engine.splits import move_split
    moved["transaction_splits"] = move_split(conn, old_id, new_id)
    # receipts are many per row: all of them follow
    moved["receipts"] = conn.execute(
        "UPDATE receipts SET txn_id = %s WHERE txn_id = %s",
        (new_id, old_id)).rowcount
    # and so does a person's "not this charge": the matcher knows the
    # charge only by id, and would otherwise pair a receipt they took off
    # the retired row straight back onto its twin
    from .base import carry_unmatch_memory
    n = carry_unmatch_memory(conn, [old_id], [new_id])
    if n:
        moved["unmatched_receipts"] = n
    # the twin's own contribution or reimbursement already answers the one
    # fronted question a transaction has (see base.SAME_EQUITY_ANSWER)
    from .base import SAME_EQUITY_ANSWER
    moved["equity_movement"] = conn.execute(
        f"""UPDATE equity_movement e SET txn_id = %s
            WHERE e.txn_id = %s AND NOT EXISTS
                  (SELECT 1 FROM equity_movement k
                    WHERE k.txn_id = %s AND {SAME_EQUITY_ANSWER})""",
        (new_id, old_id, new_id)).rowcount
    # a reimbursement pairing names two rows; either side may be the one
    carried = conn.execute(
        """UPDATE reimbursements r SET expense_id = %s
            WHERE r.expense_id = %s AND NOT EXISTS
                  (SELECT 1 FROM reimbursements x
                    WHERE x.expense_id = %s AND x.reimburse_id = r.reimburse_id)
            RETURNING r.expense_id, r.reimburse_id""",
        (new_id, old_id, new_id)).fetchall()
    carried += conn.execute(
        """UPDATE reimbursements r SET reimburse_id = %s
            WHERE r.reimburse_id = %s AND NOT EXISTS
                  (SELECT 1 FROM reimbursements x
                    WHERE x.reimburse_id = %s AND x.expense_id = r.expense_id)
            RETURNING r.expense_id, r.reimburse_id""",
        (new_id, old_id, new_id)).fetchall()
    moved["reimbursements"] = len(carried)
    # a pairing that stayed is one the live row already has to the same
    # counterpart; any other pairing is this row's own and keeps its place
    conn.execute(
        """DELETE FROM reimbursements r
            WHERE (r.expense_id = %s AND EXISTS
                     (SELECT 1 FROM reimbursements x WHERE x.expense_id = %s
                       AND x.reimburse_id = r.reimburse_id))
               OR (r.reimburse_id = %s AND EXISTS
                     (SELECT 1 FROM reimbursements x WHERE x.reimburse_id = %s
                       AND x.expense_id = r.expense_id))""",
        (old_id, new_id, old_id, new_id))
    let_go_of_taken(conn, [new_id], [old_id])
    if carried:
        # the carried links come back to the ledger on the twin: they take
        # only the room the other side has left, and a link that gave way
        # takes the twin's transfer stamp with it (web.data.settle_pairs;
        # the pairing lock is held above). Last, once the retired row has
        # let go of what the twin took, so nothing of it is left behind.
        from ..web.data import _settle_pairs_locked
        _settle_pairs_locked(
            conn, [new_id], returning=True,
            only={(p["expense_id"], p["reimburse_id"]) for p in carried})
    return {k: v for k, v in moved.items() if v}


def _apply_payee_answers(conn, twins: list[str]) -> None:
    """File the rows a payee answer has just arrived on under the payee it
    names (engine.payee_check.apply).

    Only when no transaction is open. The move above holds the people
    lock to the end of its transaction, and the household's identity
    lock, which the pin is written under, is taken BEFORE that one
    everywhere: asking for it inside a caller's transaction would be the
    one inversion that can deadlock against a merchant rename. Inside a
    caller's transaction the answer has still moved, and the pass that
    follows the sync opens by making the row agree
    (payee_check.apply_answered)."""
    from psycopg.pq import TransactionStatus
    if conn.info.transaction_status != TransactionStatus.IDLE:
        return
    try:
        from ..engine import payee_check
        payee_check.apply(conn, txn_ids=twins)
    except Exception:                                     # noqa: BLE001
        log.warning("payee answers not applied after a re-anchor",
                    exc_info=True)


def reanchor_stranded(conn, ids: list[str] | None = None, *,
                      release_after_days: int | None = None) -> dict:
    """Re-anchor every stranded removed row (or just `ids`) onto its live
    twin. Returns {"moved", "ambiguous", "no_twin", "left", "raced",
    "released", "tables"}; the log line names the counts, so a sweep that
    finds nothing is silent.

    `release_after_days`: the sweep's second job. A reimbursement pair on a
    row the bank feed withdrew more than that many days ago, which this
    pass's twin search still found no twin for, is released the way an
    unlink is, so the surviving charge (or deposit) gets back the category
    the full pair's transfer stamp set aside. Only after the wait: a
    re-numbered twin can arrive pages, syncs or a re-link later, and a pair
    released before then is a person's hand-made pairing lost for good. An
    "ambiguous" row is never released — something there may be its twin.

    A carried row ends up in exactly one of two counts: "moved" when
    nothing is left on it, "left" when the live twin had its own answer and
    the retired row keeps hers. A left row is found again by every later
    sweep, which is the honest state — nothing can move it automatically
    without overwriting somebody's work."""
    out: dict = {"moved": 0, "ambiguous": 0, "no_twin": 0, "left": 0,
                 "raced": 0, "released": 0, "fronted_released": 0,
                 "tables": {}}
    orphans: list[str] = []
    answered: list[str] = []
    for row in stranded(conn, ids):
        twin, verdict = find_twin(conn, row)
        if twin is None:
            out[verdict] += 1
            if verdict == "no_twin":
                orphans.append(row["id"])
            continue
        try:
            with conn.transaction():
                tables = carry(conn, row["id"], twin)
                if tables is None:
                    out["raced"] += 1
                    continue
                for t, n in tables.items():
                    out["tables"][t] = out["tables"].get(t, 0) + n
                if tables.get("payee_answers"):
                    answered.append(twin)
                left = bool(stranded(conn, [row["id"]]))
        except Exception:                                 # noqa: BLE001
            # one row's carry must not stop the rest; the next run retries
            log.warning("re-anchor of %s onto %s failed", row["id"], twin,
                        exc_info=True)
            continue
        out["left" if left else "moved"] += 1
    if answered:
        _apply_payee_answers(conn, answered)
    if release_after_days is not None and orphans:
        from ..engine import budget
        try:
            out["released"] = budget.release_withdrawn_pairs(
                conn, orphans, older_than_days=release_after_days)
        except Exception:                                 # noqa: BLE001
            log.warning("releasing withdrawn pairs failed", exc_info=True)
        # the same wait and the same rows for a capitalized or reimbursable
        # cost: the books stop counting the withdrawn charge, and the
        # movement explaining who paid for it must leave with it. Its own
        # guard, so a failure on one kind still releases the other.
        from ..engine import equity
        try:
            out["fronted_released"] = equity.release_withdrawn_fronted(
                conn, orphans, older_than_days=release_after_days)
        except Exception:                                 # noqa: BLE001
            log.warning("releasing withdrawn fronted movements failed",
                        exc_info=True)
    if (out["moved"] or out["ambiguous"] or out["left"] or out["released"]
            or out["fronted_released"]):
        log.info("re-anchored %d stranded row(s) onto their live twins "
                 "(%d ambiguous, %d without a twin, %d left on the retired "
                 "row, %d overtaken by a pull, %d withdrawn pair(s) and %d "
                 "fronted movement(s) released): %s",
                 out["moved"], out["ambiguous"], out["no_twin"], out["left"],
                 out["raced"], out["released"], out["fronted_released"],
                 out["tables"])
    return out
