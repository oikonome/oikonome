"""Owner-equity movements + the reimbursement workflow.

Capital contributions, owner draws/distributions, and reimbursements are their
own classes — they hit the entity's capital account, never personal or business
spend/income. The capital balance = Σ contribution + cumulative net income − Σ (draw +
distribution) — an owner's capital account includes retained earnings, so a
profitable entity that distributes its profit does NOT read as negative
(the movements-only sub-total is still reported as
`movements_balance`). Reimbursements are the business settling a
member-fronted cost (tracked, but not part of the capital balance).

Reimbursement workflow for a business cost paid on a personal card:
  * contribute_expense — the member donates the cost as capital: the
    transaction becomes business AND a matching contribution is recorded
    (capital ↑).
  * reimburse_expense — the business owes the member back: the transaction
    becomes business AND a reimbursement is recorded (a settlement, not
    equity).
Both reconcile — same expense on the business books, different treatment of who
funded it.
"""
from __future__ import annotations

import logging
import math

import psycopg

from .budget import FEED_REMOVED_KEY as _FEED_REMOVED_KEY

log = logging.getLogger("oikonome.equity")

KINDS = ("contribution", "draw", "distribution", "reimbursement")

# The two ways a personally-paid business cost is explained. One expense
# takes exactly one of them, for exactly one entity.
FRONTED_KINDS = ("contribution", "reimbursement")

# The note a fronted booking writes on its movement. The booking door takes
# no note of its own, so this text is what tells a movement that once
# explained a charge from one entered by hand.
FRONTED_NOTES = {"contribution": "capitalized personally-paid expense",
                 "reimbursement": "reimbursement of personally-paid expense"}


# Which movements (alias `m`) the capital figures count. A movement
# sitting on a removed row stops counting: a fronted one explains a cost
# the books skip once the row is removed (a charge the bank feed
# withdrew, a stuck hold retired, a file row retired onto another
# source's copy), and a contribution, draw or distribution recorded from
# an owner transfer records money that, as far as the books can see, never
# moved. A row that comes back (a retirement is reversible) brings its
# movement back; one the bank re-numbered has its movement carried onto
# the twin, which is live. Only the fronted ones are ever deleted
# (release_withdrawn_fronted); a draw is kept, stopped, so a late twin
# brings it back.
#
# And a record that lost its link while its row was off the ledger
# (`stopped_at`, written by the trigger on a deleted row) stays stopped:
# deleting the evidence that money never moved must not count the money.
# It counts again only once it is linked again: paired with an owner
# transfer the person is asked, and "Same money" links it (the link
# clears the stop). Never through the pair alone, so no delete and no
# transfer arriving can move a figure before the person answers.
COUNTS_IN_CAPITAL = """NOT (m.kind IN ('contribution', 'reimbursement',
                                     'draw', 'distribution')
    AND EXISTS (SELECT 1 FROM transactions wt
                 WHERE wt.id = m.txn_id AND wt.removed <> 0))
    AND m.stopped_at IS NULL"""

# What a movement the capital figures leave out says for itself, on the
# web and the phone alike. Only a linked row the bank feed itself took
# back is said to be the bank's doing; a row a person retired gets the
# neutral words, and counts again when the row returns. A stopped record
# (its row is gone, and a restored or brought-back one never said why)
# says what would count it: the person's answer, asked beside a matching
# transfer now (ASKED) or once one returns (STOPPED). Nothing is
# promised of one answered "other money", nor of a cost's record.
NOT_COUNTED_WITHDRAWN = "Not counted: the bank withdrew this transfer."
NOT_COUNTED_STAYS_OUT = ("Not counted: its transfer is no longer on the "
                         "ledger.")
NOT_COUNTED_GONE = (NOT_COUNTED_STAYS_OUT
                    + " It counts again if the transfer returns.")
NOT_COUNTED_STOPPED = (NOT_COUNTED_STAYS_OUT
                       + " If the transfer returns you are asked whether "
                       "it is the same money, and it counts once you say "
                       "it is.")
NOT_COUNTED_ASKED = ("Not counted until you answer whether it is the same "
                     "money as the transfer that matches it.")


def _not_counted(r: dict) -> str | None:
    """The sentence for one movement row read with `counted`, `by_feed`
    and `asked` (list_movements)."""
    if r["counted"]:
        return None
    if r["txn_id"] and r["by_feed"]:
        return NOT_COUNTED_WITHDRAWN
    if r["asked"]:
        return NOT_COUNTED_ASKED
    # the record of a cost paid personally records no transfer that
    # could return; an unlinked record answered "other money" never
    # pairs. A linked answered record counts again with its row
    if (r["kind"] == "reimbursement"
            or r["note"] == FRONTED_NOTES["contribution"]
            or (not r["txn_id"] and r.get("stands_alone"))):
        return NOT_COUNTED_STAYS_OUT
    return NOT_COUNTED_GONE if r["txn_id"] else NOT_COUNTED_STOPPED


# A contribution (alias `m`) on a row (alias `t`) of money in: the record
# of an owner transfer into the business, as the button writes it. The
# releases that remove the record of a cost paid personally leave it: a
# fronted cost sits on money out. A contribution carrying the fronted
# booking's own note is that booking's whatever row it sits on (a charge
# whose sign changed under it), and is released as one.
RECORDS_A_TRANSFER_IN = (
    "(m.kind = 'contribution' AND t.amount < 0 AND m.note IS DISTINCT FROM '"
    + FRONTED_NOTES["contribution"] + "')")


class FrontedExpenseConflict(ValueError):
    """The transaction is already explained by a different movement — the
    other kind, or the same kind for another entity."""


class PairingChanged(ValueError):
    """An answer about a pair that is no longer what the person saw.
    `pairing` is the hand movement's pair as it stands now, or None."""

    def __init__(self, msg: str, pairing: dict | None = None):
        super().__init__(msg)
        self.pairing = pairing


class TransferMayBeRecorded(FrontedExpenseConflict):
    """The button pressed on an owner transfer that a movement recorded by
    hand is taken to be. `pairing` is that movement's question."""

    def __init__(self, msg: str, pairing: dict | None = None):
        super().__init__(msg)
        self.pairing = pairing


def _row(r: dict) -> dict:
    return {"id": str(r["id"]), "entity_id": str(r["entity_id"]),
            "kind": r["kind"], "amount": float(r["amount"]),
            "date": r["date"].isoformat() if r["date"] else None,
            "member_id": str(r["member_id"]) if r["member_id"] else None,
            "txn_id": r["txn_id"], "form": r["form"], "note": r["note"],
            # read with .get: a row from an older schema (a restore's
            # upgrade) has no such column and was never marked
            "stands_alone": bool(r.get("stands_alone") or False)}


def check_movement(*, kind: str, amount, member_id=None) -> tuple:
    """(kind, amount, member_id) as the table takes them, or ValueError:
    the one judgement both doors that write a movement apply, the
    Business page's and a restore's archived row."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    try:
        amt = round(float(amount), 2)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("amount must be a number")
    # float() takes "NaN"/"Infinity" and JSON parsing does too; NaN slips
    # past both range checks below (every comparison is False) and a stored
    # NaN turns the capital SUM into NaN, which no JSON response can carry
    if not math.isfinite(amt):
        raise ValueError("amount must be a number")
    if amt <= 0:
        raise ValueError("amount must be positive")
    # NUMERIC(14,2) tops out below a trillion — past that psycopg raises
    # NumericValueOutOfRange, a 500 where the caller deserves the same 400
    # the "must be positive" check gives.
    if amt > 999_999_999_999.99:
        raise ValueError("amount is too large")
    # a malformed member_id is a bad request, not a DB error — mirrors the
    # _valid_uuid guard entities.get_entity already applies to entity_id
    if member_id is not None:
        from .entities import _valid_uuid
        if not _valid_uuid(member_id):
            raise ValueError("no such member")
    return kind, amt, member_id


def record_movement(conn, entity_id: str, *, kind: str, amount, date,
                    member_id=None, txn_id=None, form=None,
                    note=None) -> dict:
    kind, amt, member_id = check_movement(kind=kind, amount=amount,
                                          member_id=member_id)
    from .compat import req_date
    date = req_date(date)
    # One movement per (transaction, kind) — a partial unique index. A
    # double-submit from the Transactions category dropdown must not record
    # the same owner contribution twice and double owner equity. DO NOTHING
    # + a re-read means the second click is a no-op returning the first
    # movement, rather than an error the user has to interpret. Movements
    # with no txn_id are unconstrained.
    r = conn.execute(
        """INSERT INTO equity_movement
             (entity_id, kind, amount, date, member_id, txn_id, form, note)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING RETURNING *""",
        (entity_id, kind, amt, date, member_id, txn_id, form, note)).fetchone()
    if r is None and txn_id is not None:
        r = conn.execute(
            "SELECT * FROM equity_movement WHERE txn_id=%s AND kind=%s",
            (txn_id, kind)).fetchone()
        # the unique key carries no entity: the movement that won may belong
        # to another entity, and handing it back as this one's would report
        # success for a booking that never happened
        if r is not None and str(r["entity_id"]) != str(entity_id):
            raise FrontedExpenseConflict(
                f"that transaction already has a {kind} recorded for "
                "another business")
    if r is None:
        raise ValueError("could not record the movement")
    return _row(r)


def list_movements(conn, entity_id: str, rows=None) -> list[dict]:
    """The business's movements, each with `not_counted`: the sentence
    that says why the capital figures leave it out, or None when they
    count it. Decided by COUNTS_IN_CAPITAL itself, the rule
    counted_movements totals by, so the list and the figure cannot
    disagree. A movement left out only while a repeats pair waits
    (books.uncounted_movements) carries the pair's question instead and
    no sentence. `rows` is the business's whole history
    (books.entity_transactions), read when None."""
    from . import books
    if rows is None:
        rows = books.entity_transactions(conn, entity_id, None)
    got = conn.execute(
        f"""SELECT m.*, ({COUNTS_IN_CAPITAL}) AS counted,
                   EXISTS (SELECT 1 FROM transactions ft
                            WHERE ft.id = m.txn_id AND ft.removed <> 0
                              AND ft.raw ? '{_FEED_REMOVED_KEY}') AS by_feed
              FROM equity_movement m WHERE m.entity_id = %(eid)s
             ORDER BY m.date, m.created_at""",
        {"eid": entity_id}).fetchall()
    # a stopped record a transfer is taken to be: asked about, not counted
    asked = set(books.owner_pairing(rows))
    return [{**_row(r), "not_counted": _not_counted(
        {**r, "asked": str(r["id"]) in asked})} for r in got]


def delete_movement(conn, movement_id: str, entity_id: str) -> bool:
    # scope by entity too (not just tenant via RLS) so one entity's endpoint
    # can't delete another entity's row within the same tenant
    return conn.execute(
        "DELETE FROM equity_movement WHERE id = %s AND entity_id = %s",
        (movement_id, entity_id)).rowcount > 0


def counted_movements(conn, entity_id: str, *, as_of=None,
                      rows=None) -> list[dict]:
    """THE movements the capital figures count, as totals by kind and
    member: [{kind, member_id, amount}]. Every capital reader — the live
    capital account, the household member's share of it, the year-end
    sheet — reads its movements from here and writes no exclusion of its
    own (specs/business-books.md → The capital account). Left out: a
    movement on a removed row and a stopped one, paired or not
    (COUNTS_IN_CAPITAL), one dated after `as_of` when given, and the
    linked movement of a recorded transfer that a movement recorded by
    hand repeats while the person has not answered
    (books.uncounted_pairs) — unless that hand record is stopped: it
    counts nothing, so the transfer's record is the one that counts.
    `rows` is the business's whole history (books.entity_transactions),
    read when None."""
    from . import books
    if rows is None:
        rows = books.entity_transactions(conn, entity_id, None)
    pairs = books.uncounted_pairs(rows)
    return [{"kind": r["kind"],
             "member_id": str(r["member_id"]) if r["member_id"] else None,
             "amount": float(r["s"])}
            for r in conn.execute(
        f"""SELECT m.kind, m.member_id, COALESCE(SUM(m.amount), 0) AS s
              FROM equity_movement m
             WHERE m.entity_id = %(eid)s AND {COUNTS_IN_CAPITAL}
               AND (%(as_of)s::date IS NULL OR m.date <= %(as_of)s::date)
               AND NOT EXISTS (
                   SELECT 1 FROM unnest(%(skip)s::text[], %(hands)s::text[])
                                 AS p(left_out, hand)
                     JOIN equity_movement h ON h.id::text = p.hand
                    WHERE p.left_out = m.id::text AND h.stopped_at IS NULL)
             GROUP BY m.kind, m.member_id
             ORDER BY m.kind, m.member_id""",
        {"eid": entity_id, "as_of": as_of,
         "skip": [left for left, _ in pairs],
         "hands": [hand for _, hand in pairs]}).fetchall()]


# The records of owner money whose transfer the bank feed withdrew (alias
# `m`): a contribution, draw or distribution — not the record of a cost
# paid personally, which leaves with its charge — linked to a row the
# feed took back. Not counted (COUNTS_IN_CAPITAL), and linked, so no
# pairing asks about it: only the person can settle one, by deleting it
# or recording the money again when it arrives. A re-numbered twin
# carries the link and settles it by itself.
WITHDRAWN_RECORD = (
    "m.kind IN ('contribution', 'draw', 'distribution')"
    " AND m.note IS DISTINCT FROM '" + FRONTED_NOTES["contribution"] + "'"
    " AND EXISTS (SELECT 1 FROM transactions wt"
    " WHERE wt.id = m.txn_id AND wt.removed <> 0"
    " AND wt.raw ? '" + _FEED_REMOVED_KEY + "')")


def withdrawn_records(conn, entity_id: str) -> int:
    """How many of the business's records wait on a transfer the bank
    withdrew (WITHDRAWN_RECORD)."""
    return int(conn.execute(
        f"""SELECT COUNT(*) AS n FROM equity_movement m
             WHERE m.entity_id = %s AND {WITHDRAWN_RECORD}""",
        (entity_id,)).fetchone()["n"])


def withdrawn_note(n: int) -> str | None:
    """The sentence beside the capital figure, on the page and the phone,
    while records wait on a transfer the bank withdrew; None when none
    do."""
    if n <= 0:
        return None
    if n == 1:
        return ("1 record's transfer was withdrawn by the bank — delete "
                "it, or record the money again when it arrives.")
    return (f"{n} records' transfers were withdrawn by the bank — delete "
            "them, or record the money again when it arrives.")


def capital_summary(conn, entity_id: str, *, lifetime=None,
                    today=None) -> dict:
    """Totals by kind + the capital-account balance.

    The balance includes RETAINED EARNINGS, because that is what an owner's
    capital account is: contributions + cumulative net income − draws.
    Omitting net income makes a profitable pass-through that distributes
    its profit report a negative capital account, which is wrong — earned
    and distributed profit is not a loss. The movements-only figure is
    still reported as `movements_balance` — it is a real sub-total, it
    just isn't the capital account. `lifetime` is the entity's all-history
    transaction list (books.entity_transactions) when the caller has it;
    `today` the household's day (read from its settings when omitted),
    which says how much of the start-up allowance has been deducted.
    `questions` counts the owner transfers waiting for the person to say
    whether a movement recorded by hand is the same money; `withdrawn`
    the records left out because the bank withdrew their transfer, which
    no question asks about, and `withdrawn_note` says what to do."""
    from . import books
    try:
        if lifetime is None:
            lifetime = books.entity_transactions(conn, entity_id, None)
    except Exception:                                     # noqa: BLE001
        log.warning("capital summary: the books are unavailable",
                    exc_info=True)
        lifetime = None
    counted = counted_movements(conn, entity_id,
                                rows=lifetime if lifetime is not None
                                else [])
    by: dict = {}
    for c in counted:
        by[c["kind"]] = by.get(c["kind"], 0.0) + c["amount"]
    draws = by.get("draw", 0.0) + by.get("distribution", 0.0)
    net_income = 0.0
    paid = 0.0
    principal_note = None
    try:
        if lifetime is not None:
            # a business cost paid on a personal card is money the owner
            # put in (specs/business-books.md → The capital account):
            # counted as a contribution on every read, never written
            paid = books.personally_paid(lifetime)
    except Exception:                                     # noqa: BLE001
        log.warning("capital summary: costs paid personally unavailable",
                    exc_info=True)
    contrib = by.get("contribution", 0.0) + paid
    try:
        # cumulative, all years: net income is what accrues to the owner,
        # and it takes the start-up allowance deducted so far as well as
        # operating costs. Guarded — equity must render even if the books
        # read fails.
        if today is None:
            from .. import localtime
            from . import budget
            today = localtime.now_local(budget.load_config(conn)).date()
        net_income = books.net_income_through(conn, entity_id, today.year,
                                              lifetime, lifetime)
        if lifetime is not None:
            principal_note = books.capital_principal_note(
                conn, entity_id, today.year, lifetime, lifetime)
    except Exception:                                     # noqa: BLE001
        log.warning("capital summary: net income unavailable", exc_info=True)
    balance = round(contrib + net_income - draws, 2)
    withdrawn = withdrawn_records(conn, entity_id)
    household_capital, pct = _household_capital(conn, entity_id,
                                                net_income + paid, counted)
    return {"contributions": round(contrib, 2),
            "paid_personally": round(paid, 2),
            "draws": round(by.get("draw", 0.0), 2),
            "distributions": round(by.get("distribution", 0.0), 2),
            "reimbursements": round(by.get("reimbursement", 0.0), 2),
            "net_income": round(net_income, 2),
            "movements_balance": round(contrib - draws, 2),
            "capital_balance": balance,
            "household_share_pct": pct,
            "household_capital": household_capital,
            "questions": (books.pairing_questions(lifetime)
                          if lifetime is not None else 0),
            "withdrawn": withdrawn,
            "withdrawn_note": withdrawn_note(withdrawn),
            # the net income above counts loan payments whole
            "principal_note": principal_note}


def _household_capital(conn, entity_id: str, net_income: float,
                       counted: list[dict]):
    # `net_income` here is everything the movements do not name a member
    # for: the net income and the costs paid personally (whose card paid
    # one is not recorded, so it splits by ownership like the income)
    """The household member's own capital account, and their ownership %.

    Each member of a multi-member business has their own capital account:
    what THEY put in, less what THEY took out, plus their ownership share of
    the net income. A movement naming the household member is wholly
    theirs; one naming another member of this business is wholly that
    member's; one naming nobody (or someone who is not a member here) is
    split by ownership, like the net income. A business whose movements
    name no one — and every sole owner — gets ownership % x the whole
    account. (None, None) when no member is the household or its share is
    not set. `counted` is counted_movements' list."""
    members = conn.execute(
        "SELECT id::text AS id, ownership_pct, is_household"
        " FROM entity_membership WHERE entity_id = %s"
        " ORDER BY created_at, id", (entity_id,)).fetchall()
    ours = next((m for m in members if m["is_household"]), None)
    if not ours or ours["ownership_pct"] is None:
        return None, None
    pct = float(ours["ownership_pct"])
    here = {m["id"] for m in members}
    by: dict = {}
    for c in counted:
        sign = (1 if c["kind"] == "contribution"
                else -1 if c["kind"] in ("draw", "distribution") else 0)
        whose = ("ours" if c["member_id"] == ours["id"]
                 else "theirs" if c["member_id"] in here else "shared")
        by[whose] = by.get(whose, 0.0) + sign * c["amount"]
    capital = (by.get("ours", 0.0)
               + (by.get("shared", 0.0) + net_income) * pct / 100.0)
    return round(capital, 2), pct


def _txn_row(conn, txn_id: str) -> tuple:
    """The expense (amount, date) for a fronted business cost — ONE query.
    positive = money out (an expense); contribute/reimburse only make sense for
    an expense, so a deposit/revenue row is rejected.

    A fronted cost is one a member paid PERSONALLY. A charge on an account
    a business owns was paid by that business, so booking it as a member's
    contribution (or as money the business owes the member) would raise a
    capital account with money that came out of a business's bank, and
    move the cost off the paying business's books. A personal charge
    already booked to a business by hand stays allowed: the account, not
    the override, says who paid."""
    r = conn.execute(
        """SELECT t.amount, t.date, a.entity_id AS account_entity
             FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id
            WHERE t.id = %s FOR UPDATE OF t""", (txn_id,)).fetchone()
    if not r:
        raise ValueError("no such transaction")
    if r["account_entity"] is not None:
        raise FrontedExpenseConflict(
            "that charge was paid from a business account, not personally: "
            "only a cost a member paid can be capitalized or reimbursed")
    if r["amount"] is None:
        raise ValueError("that transaction has no amount")
    amt = float(r["amount"])
    if amt <= 0:
        raise ValueError("that transaction is money IN, not a business expense")
    return round(amt, 2), r["date"]


def _assign(conn, txn_id: str, entity_id: str) -> None:
    from . import entities
    if not entities.assign_transaction(conn, txn_id, entity_id):
        raise ValueError("no such transaction")


def _front_expense(conn, entity_id: str, txn_id: str, *, kind: str,
                   member_id, date, note) -> dict:
    """Assign a personally-paid business cost to the entity AND record the
    movement that explains it — as ONE unit.

    The pair is atomic on purpose. Engine connections are autocommit, so
    outside a transaction the reassignment would land the moment it ran,
    before record_movement had validated anything (member_id shape, the
    amount ceiling). A rejected movement would then return a 400 while the
    transaction stayed booked to the business with nothing recording why —
    the P&L and capital summary silently wrong, and no 'unassign' in the UI
    to undo it. Either both halves happen or neither does."""
    from . import entities
    with conn.transaction():
        # Under the transaction's row lock, so two picks for one expense
        # serialize: the expense is capitalized OR reimbursed, to ONE
        # entity. A second pick naming another entity would otherwise move
        # the row while the first entity keeps the contribution (one capital
        # account overstated, the other understated), and capitalize-then-
        # reimburse would count one cost twice. Repeating the same pick is
        # a no-op; changing it means deleting the first movement.
        # A pending hold that has posted is fronted as its posted row, at the
        # posted amount (entities.live_txn_id).
        txn_id = entities.live_txn_id(conn, txn_id)
        if txn_id is None:
            raise ValueError("no such transaction")
        amt, txn_date = _txn_row(conn, txn_id)
        # the entity is checked under this transaction, after the row lock
        # (the order entities.delete_forever takes them in), so an archive
        # cannot land between the check and the movement
        entities.require_active(conn, entity_id)
        prior = conn.execute(
            """SELECT m.*, e.name AS entity_name FROM equity_movement m
               LEFT JOIN business_entity e ON e.id = m.entity_id
               WHERE m.txn_id = %s AND m.kind = ANY(%s)
               ORDER BY m.created_at, m.id""",
            (txn_id, list(FRONTED_KINDS))).fetchall()
        for p in prior:
            if str(p["entity_id"]) == str(entity_id) and p["kind"] == kind:
                return _row(p)
        if prior:
            p = prior[0]
            how = ("capitalized" if p["kind"] == "contribution"
                   else "marked reimbursable")
            raise FrontedExpenseConflict(
                f"that expense is already {how} for "
                f"{p['entity_name'] or 'another business'}: delete that "
                "movement first")
        _assign(conn, txn_id, entity_id)
        return record_movement(conn, entity_id, kind=kind, amount=amt,
                               date=date or txn_date, member_id=member_id,
                               txn_id=txn_id, note=note)


def record_by_hand(conn, entity_id: str, *, request: bool = False,
                   **movement) -> dict:
    """A movement a person records under Owner equity
    (`record_movement`'s fields), with the lock `record_owner_transfer`
    holds while it asks whether a movement recorded by hand may be the
    transfer's record (books.cover_owner_transfers): the household's
    pairing lock, taken first, then the business row held FOR SHARE by
    the active check — the order every pairing writer uses (pairing
    lock, then rows). The two writers then exclude each other: a transfer
    pressed while a matching hand record is being written waits for it
    and then refuses, so one transfer never gets two contributions.
    `request` bounds the wait (a person's door).

    Never refused for a nearby transfer of the same amount: the movement
    is written, and comes back with `pairing`, the question its pair asks
    (owner_pairing's value), or None: decided after the write, in the
    same transaction, over the history read before the lock was taken
    (books.refresh_owner_pairs re-reads only the movements), so the lock
    is never held across a read of the whole history."""
    from ..sync.reanchor import hold_pairing_lock, \
        hold_pairing_lock_for_request
    from . import books, entities
    rows = books.entity_transactions(conn, entity_id, None)
    with conn.transaction():
        (hold_pairing_lock_for_request if request
         else hold_pairing_lock)(conn)
        entities.require_active(conn, entity_id)
        row = record_movement(conn, entity_id, **movement)
        books.refresh_owner_pairs(conn, entity_id, rows)
        row["pairing"] = movement_pairing(conn, entity_id, row["id"], rows)
        return row


def movement_pairing(conn, entity_id: str, movement_id: str,
                     rows=None) -> dict | None:
    """The question a movement's pair asks (books.owner_pairing), with the
    movement's id, or None. `rows` is the business's whole history when
    the caller has it."""
    from . import books
    if rows is None:
        rows = books.entity_transactions(conn, entity_id, None)
    got = books.owner_pairing(rows).get(str(movement_id))
    return {**got, "movement_id": str(movement_id)} if got else None


def pairings(rows: list[dict]) -> dict:
    """Every movement's question (movement_pairing) at once, by id."""
    from . import books
    return {mid: {**p, "movement_id": mid}
            for mid, p in books.owner_pairing(rows).items()}


_STALE = "This changed since the page was loaded — reload to see it."


def _said(m: dict) -> str:
    from . import activity
    return (f"the {m['kind']} of {activity.money(m['amount'])} for "
            f"{activity._mmddyy(m['date'])}")


def answer_owner_pairing(conn, entity_id: str, movement_id: str,
                         txn_id: str, expect: str, answer: str, *,
                         actor="someone", request: bool = False,
                         recorded_id: str | None = None) -> dict:
    """The person's answer to a pair's question (specs/business-books.md,
    "A contribution recorded by hand and the transfer it may be"):
    whether the movement they recorded by hand is the same money as the
    owner transfer `txn_id`. `expect` is the state they were shown —
    "covers" (the transfer is open) or "repeats" (it is already recorded
    by another movement) — and `answer` "same" or "separate".

    "same" makes the hand movement the transfer's record, keeping its own
    amount, date, kind, member, form and note: it is linked to the
    transfer, and in a repeats pair the movement recorded from the
    transfer is deleted first (it is in the activity log line's detail).
    "separate" marks the hand movement as standing alone, so it never
    pairs again; an open transfer is then recorded at once, as the button
    records it — unless another hand movement is now taken to be it, and
    then that question comes back instead.

    One transaction, in record_by_hand's lock order: the pairing lock,
    the business row FOR SHARE, the movements FOR UPDATE, the transfer.
    Raises PairingChanged, writing nothing, when the pair is no longer
    exactly what the person saw: `recorded_id`, when the client sends it,
    is the record of the transfer the person was shown in a repeats pair,
    so a page that saw another record (the one it showed deleted, a
    confirmed answer standing in its place) changes nothing. An older
    client sends none and is answered against the record there now; a
    confirmed record is never the one removed either way."""
    from ..sync.reanchor import hold_pairing_lock, \
        hold_pairing_lock_for_request
    from . import activity, books, entities
    if expect not in ("covers", "repeats"):
        raise ValueError("expect must be covers or repeats")
    if answer not in ("same", "separate"):
        raise ValueError("answer must be same or separate")
    if not entities._valid_uuid(movement_id):
        raise ValueError("no such movement")
    # the history is read before the lock; under it only the movements
    # are re-read (books.refresh_owner_pairs), and the transfer itself is
    # row-locked and checked against what was read
    rows = books.entity_transactions(conn, entity_id, None)
    with conn.transaction():
        (hold_pairing_lock_for_request if request
         else hold_pairing_lock)(conn)
        entities.require_active(conn, entity_id)
        hand = conn.execute(
            "SELECT * FROM equity_movement WHERE id = %s AND entity_id = %s"
            " FOR UPDATE", (movement_id, entity_id)).fetchone()
        if hand is None:
            raise PairingChanged(_STALE, None)
        live = entities.live_txn_id(conn, txn_id) if txn_id else None
        books.refresh_owner_pairs(conn, entity_id, rows)
        now = movement_pairing(conn, entity_id, movement_id, rows)
        trow = next((t for t in rows if t["id"] == live), None)
        cur = live and conn.execute(
            "SELECT amount, date, account_id FROM transactions WHERE id = %s",
            (live,)).fetchone()
        if (trow is None or not cur
                or float(cur["amount"] or 0) != trow["amount"]
                or (cur["date"].isoformat() if cur["date"] else None)
                != trow["date"] or cur["account_id"] != trow["account_id"]):
            # the transfer moved since the history was read
            raise PairingChanged(_STALE, now)
        if books.transfer_role_now(conn, entity_id, live) != trow["role"]:
            # re-filed meanwhile (a refund, a cost): no longer an owner
            # transfer of this direction, whatever the history said
            raise PairingChanged(_STALE, None)
        if (now is None or live is None or hand["txn_id"] is not None
                or hand.get("stands_alone") or now["state"] != expect
                or now["txn_id"] != live):
            raise PairingChanged(_STALE, now)
        pressed = None
        if expect == "repeats":
            rec_id = next((t["owner_repeated"]["recorded_id"] for t in rows
                           if t["id"] == live and t.get("owner_repeated")),
                          None)
            pressed = rec_id and conn.execute(
                "SELECT * FROM equity_movement WHERE id = %s"
                " AND entity_id = %s AND txn_id = %s FOR UPDATE",
                (rec_id, entity_id, live)).fetchone()
            if (not pressed or str(pressed["id"]) == str(hand["id"])
                    or (recorded_id is not None
                        and str(pressed["id"]) != str(recorded_id))):
                raise PairingChanged(_STALE, now)
        elif recorded_id is not None:
            # a covers pair has no record to have seen
            raise PairingChanged(_STALE, now)
        tlabel = activity._mmddyy(now["date"])
        out: dict = {}
        if pressed is not None and pressed.get("stands_alone"):
            # the transfer's record is the person's own earlier answer: it
            # never moves. "Same" removes the new hand record; "other
            # money" keeps both
            if answer == "same":
                conn.execute("DELETE FROM equity_movement WHERE id = %s",
                             (hand["id"],))
                activity.record(
                    conn, actor, "business", "removed_repeat",
                    target=live,
                    label=f"{_said(hand)} (the transfer of {tlabel})",
                    detail={"removed": _row(hand)})
                return {"movement": _row(pressed),
                        "removed": str(hand["id"])}
            r = conn.execute(
                "UPDATE equity_movement SET stands_alone = true WHERE id = %s"
                " RETURNING *", (hand["id"],)).fetchone()
            activity.record(conn, actor, "business", "kept_apart",
                            target=live, label=_said(hand))
            return {"movement": _row(r)}
        if answer == "same":
            if pressed is not None:
                conn.execute("DELETE FROM equity_movement WHERE id = %s",
                             (pressed["id"],))
                out["removed"] = str(pressed["id"])
            # linked AND answered: this record never moves, and a hand
            # record of the same money typed later is asked about beside
            # it as the one to remove (books.settled_transfers)
            try:
                with conn.transaction():
                    r = conn.execute(
                        "UPDATE equity_movement SET txn_id = %s,"
                        " stands_alone = true WHERE id = %s RETURNING *",
                        (live, hand["id"])).fetchone()
            except psycopg.errors.UniqueViolation:
                # a movement of another business on the transfer, met
                # under the lock (the pairing leaves such a transfer out)
                raise FrontedExpenseConflict(
                    f"that transaction already has a {hand['kind']} "
                    "recorded for another business")
            out["movement"] = _row(r)
            if pressed is not None:
                activity.record(
                    conn, actor, "business", "kept_as_record",
                    target=live,
                    label=f"{_said(hand)} (the transfer of {tlabel})",
                    detail={"removed": _row(pressed)})
            else:
                activity.record(
                    conn, actor, "business", "matched_transfer",
                    target=live,
                    label=f"{_said(hand)} to the transfer of {tlabel}")
            return out
        r = conn.execute(
            "UPDATE equity_movement SET stands_alone = true WHERE id = %s"
            " RETURNING *", (hand["id"],)).fetchone()
        out["movement"] = _row(r)
        activity.record(conn, actor, "business", "kept_apart",
                        target=live, label=_said(hand))
        if expect == "covers":
            # the transfer is recorded as the button records it, unless
            # another hand record is now taken to be it
            out["recorded"] = None
            out["pairing"] = None
            books.refresh_owner_pairs(conn, entity_id, rows)
            cov = trow.get("owner_covered")
            if cov and cov.get("movement_id"):
                out["pairing"] = movement_pairing(
                    conn, entity_id, cov["movement_id"], rows)
            else:
                try:
                    with conn.transaction():
                        out["recorded"] = _record_transfer_row(
                            conn, entity_id, trow, live)
                except (FrontedExpenseConflict,
                        psycopg.errors.UniqueViolation):
                    pass
        return out


def _record_transfer_row(conn, entity_id: str, row: dict, live: str) -> dict:
    """The movement the button writes for an owner transfer: money in as
    a contribution, money out as a draw, at the row's own amount and
    date."""
    kind = "contribution" if row["role"] == "owner_in" else "draw"
    return record_movement(conn, entity_id, kind=kind,
                           amount=abs(row["amount"]), date=row["date"],
                           txn_id=live,
                           note=("owner transfer into the business"
                                 if kind == "contribution"
                                 else "owner transfer out of the business"))


def record_owner_transfer(conn, entity_id: str, txn_id: str) -> dict:
    """Record an owner transfer on the business's books as what it is:
    money in as a contribution, money out as a draw, at the row's own
    amount and date (specs/business-books.md → What a row is). Refuses a
    row that is not an owner transfer of this business (books.row_roles);
    a second call returns the movement already recorded."""
    from . import books, entities
    # the roles read the business's whole history: computed before the
    # pairing lock, so the sync's settlement is not held up behind them,
    # and recomputed under it only when the locked row no longer matches
    # what was read
    snapshot = {t["id"]: t
                for t in books.entity_transactions(conn, entity_id, None)}
    with conn.transaction():
        live = entities.live_txn_id(conn, txn_id)
        if live is None:
            raise ValueError("no such transaction")
        entities.require_active(conn, entity_id)
        row = snapshot.get(live)
        now = conn.execute(
            """SELECT t.amount, t.date, t.account_id,
                      (SELECT m.kind FROM equity_movement m
                        WHERE m.txn_id = t.id AND m.entity_id = %s
                        ORDER BY m.created_at, m.id LIMIT 1) AS recorded
                 FROM transactions t WHERE t.id = %s""",
            (entity_id, live)).fetchone()
        if (row is None or now is None
                or float(now["amount"] or 0) != row["amount"]
                or (now["date"].isoformat() if now["date"] else None)
                != row["date"]
                or now["account_id"] != row["account_id"]):
            row = next((t for t in books.entity_transactions(
                conn, entity_id, None) if t["id"] == live), None)
        elif now["recorded"] != row.get("owner_recorded"):
            # what is already recorded is read under the lock
            row = {**row, "owner_recorded": now["recorded"]}
        if row is None:
            raise ValueError("no such transaction")
        if row["role"] not in ("owner_in", "owner_out"):
            raise ValueError("only money the owner moved into or out of the "
                             "business can be recorded this way")
        kind = "contribution" if row["role"] == "owner_in" else "draw"
        if row.get("owner_recorded") not in (None, kind):
            raise FrontedExpenseConflict(
                f"that transfer is already recorded as a "
                f"{row['owner_recorded']}: delete that movement first")
        if not row.get("owner_recorded"):
            # a movement recorded by hand may already be its record
            # (books.cover_owner_transfers); read under the lock, so one
            # recorded since the list was read is seen
            books.refresh_owner_pairs(conn, entity_id,
                                      list(snapshot.values()))
            covered = (snapshot[live] if live in snapshot
                       else row).get("owner_covered")
            if covered:
                from . import activity
                raise TransferMayBeRecorded(
                    f"That transfer may already be recorded: the "
                    f"{covered['kind']} of "
                    f"{activity.money(covered.get('amount') or abs(row['amount']))}"
                    f" for {activity._mmddyy(covered['date'])}. Update the "
                    "app to answer, or delete that one first.",
                    movement_pairing(conn, entity_id,
                                     covered["movement_id"],
                                     list(snapshot.values()))
                    if covered.get("movement_id") else None)
        return _record_transfer_row(conn, entity_id, row, live)


def contribute_expense(conn, entity_id: str, txn_id: str, *,
                       member_id=None, date=None, note=None) -> dict:
    """A personally-paid business cost the member donates as capital: assign the
    transaction to the entity and record a matching contribution."""
    return _front_expense(
        conn, entity_id, txn_id, kind="contribution", member_id=member_id,
        date=date, note=note or FRONTED_NOTES["contribution"])


def reimburse_expense(conn, entity_id: str, txn_id: str, *,
                      member_id=None, date=None, note=None) -> dict:
    """The business owes the member back for a fronted cost: assign the
    transaction to the entity and record a reimbursement (a settlement)."""
    return _front_expense(
        conn, entity_id, txn_id, kind="reimbursement", member_id=member_id,
        date=date, note=note or FRONTED_NOTES["reimbursement"])


def release_withdrawn_fronted(conn, txn_ids: list[str], *,
                              older_than_days: int | None = None) -> int:
    """Remove the fronted movements (a capitalized cost or one marked
    reimbursable) still on charges the bank feed withdrew, once their
    twin wait is over, on a business still active (an archived one's
    records are kept as they are; FOR SHARE orders this against an archive
    committing at the same moment). Returns how many were removed.

    The books stop counting a withdrawn charge, so the cost leaves the
    entity's P&L; the movement explaining who funded it would otherwise
    stay on the capital account (or as money the business owes the
    member) for a payment that never happened. The nightly re-anchor sweep
    calls this beside budget.release_withdrawn_pairs with the same row ids
    — those its twin search found no re-numbered twin for — and the same
    `older_than_days`: a row withdrawn more recently can still be carried
    onto its twin, and the movement with it. Only posted rows the feed
    itself withdrew qualify (see release_withdrawn_pairs). A contribution
    typed by hand and confirmed as the record of an owner transfer
    (`stands_alone`, linked) is the person's own entry, not a fronted
    cost: it is kept, stopped, as a draw is (COUNTS_IN_CAPITAL). So is a
    contribution on a row of money IN: that row is an owner transfer and
    the contribution its record (the button's), never the mirror of a
    cost, which is money out. Each removal is
    written to the activity log with what it was, so it is never silent."""
    from . import activity
    ids = [i for i in dict.fromkeys(txn_ids or []) if i]
    if not ids:
        return 0
    age = ""
    params: list = [ids, list(FRONTED_KINDS)]
    if older_than_days is not None:
        from .budget import (FEED_REMOVED_OLDER_SQL,
                             log_unstamped_removed_rows)
        age = FEED_REMOVED_OLDER_SQL
        params.append(int(older_than_days))
        log_unstamped_removed_rows(conn, ids, "release_withdrawn_fronted")
    removed = 0
    with conn.transaction():
        rows = conn.execute(
            f"""SELECT m.*, e.name AS entity_name, t.name AS txn_name
                  FROM equity_movement m
                  JOIN transactions t ON t.id = m.txn_id
                  JOIN business_entity e ON e.id = m.entity_id
                 WHERE m.txn_id = ANY(%s) AND m.kind = ANY(%s)
                   AND NOT m.stands_alone
                   AND NOT {RECORDS_A_TRANSFER_IN}
                   AND t.removed = 1 AND t.pending = 0
                   AND t.raw ? '{_FEED_REMOVED_KEY}'{age}
                   AND e.status = 'active'
                   FOR UPDATE OF m FOR SHARE OF e""", params).fetchall()
        for r in rows:
            conn.execute("DELETE FROM equity_movement WHERE id = %s",
                         (r["id"],))
            removed += 1
            activity.record(
                conn, "the bank feed", "business", "released",
                target=r["txn_id"],
                label=(f"{r['kind']} of {activity.money(r['amount'])} for "
                       f"{r['entity_name'] or 'a business'} on "
                       f"{r['txn_name'] or 'a charge'} the bank withdrew"),
                detail={"movement": _row(r)})
    return removed


# A fronted booking whose charge was hard-deleted before deletes took the
# movement with them: the foreign key's SET NULL kept it, unlinked, still
# counted on the capital account. Nothing removes these on its own — some
# may be right — so the owner reviews them one by one.
_UNLINKED_FRONTED = """m.txn_id IS NULL
    AND ((m.kind = 'contribution' AND m.note = %s)
         OR (m.kind = 'reimbursement' AND m.note = %s))"""


def _unlinked_params() -> tuple:
    return (FRONTED_NOTES["contribution"], FRONTED_NOTES["reimbursement"])


def unlinked_fronted(conn) -> list[dict]:
    """Fronted movements whose charge no longer exists, newest first, on
    businesses that are not archived (an archived business's records are
    kept as they are). A stopped one is not listed: this is a review of
    records still counted on capital, and that one counts nothing. Each
    row is the movement plus its business name."""
    rows = conn.execute(
        f"""SELECT m.*, e.name AS entity_name
              FROM equity_movement m
              JOIN business_entity e ON e.id = m.entity_id
             WHERE {_UNLINKED_FRONTED}
               AND m.stopped_at IS NULL
               AND e.status IS DISTINCT FROM 'archived'
             ORDER BY m.date DESC, m.created_at DESC""",
        _unlinked_params()).fetchall()
    return [{**_row(r), "entity_name": r["entity_name"]} for r in rows]


def delete_unlinked_fronted(conn, movement_id: str) -> dict | None:
    """Remove one movement listed by unlinked_fronted. A movement still
    linked to its charge, one entered by hand, a stopped one (not on the
    list: it counts nothing) or one on an archived business is not
    removed. Returns the removed row, or None."""
    from .entities import _valid_uuid, require_active
    if not _valid_uuid(movement_id):
        return None
    with conn.transaction():
        r = conn.execute(
            f"""SELECT m.*, e.name AS entity_name
                  FROM equity_movement m
                  JOIN business_entity e ON e.id = m.entity_id
                 WHERE m.id = %s AND {_UNLINKED_FRONTED}
                   AND m.stopped_at IS NULL""",
            (movement_id, *_unlinked_params())).fetchone()
        if r is None:
            return None
        # the business row held FOR SHARE, so an archive waits for this
        try:
            require_active(conn, str(r["entity_id"]))
        except ValueError:
            return None
        gone = conn.execute(
            f"""DELETE FROM equity_movement m
                 WHERE m.id = %s AND {_UNLINKED_FRONTED}
                   AND m.stopped_at IS NULL""",
            (movement_id, *_unlinked_params())).rowcount
        if not gone:
            return None
    return {**_row(r), "entity_name": r["entity_name"]}
