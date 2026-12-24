"""The Amazon-orders push door. A host-side script scrapes
order history (order numbers, item titles, per-order totals, refunds)
and POSTs it here with a script token, like the plan-CSV/Coinbase
endpoints. This is the product-side half: upsert into amazon_orders
(date-drift refresh, items-json patch), then run the app's own
order↔transaction matcher.

Payload: {orders: [{dedup_key, account?, date, amount, payee?, seller?,
memo?, category?, order_number?, is_refund?,
payment_method?, items?}]}

A push that says `by_order` takes the second path below, `import_by_order`:
it only ever adds rows, order by order, and never changes or removes a
stored one (specs/store-orders-by-order.md).
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right, insort

from ..engine.compat import (MAX_AMOUNT, as_date, jsonb, key_fits,
                             strip_nul)
from ..engine.people import AMAZON_KIND, amazon_label
from ..engine.store_match import BALANCE_METHODS

MAX_ORDERS = 10_000

# the order's text fields; each is stored in a text column
_TEXT_FIELDS = ("dedup_key", "account", "payee", "seller", "memo",
                "category", "order_number", "payment_method")


def _texts_ok(r: dict) -> bool:
    """Every text field a string (a number is read as its digits) or
    absent. An object or a list would reach the INSERT as a value psycopg
    cannot store, and one such row would fail the whole push as a server
    error; like a bad date or amount, it skips its own row instead."""
    return all(r.get(k) is None
               or (isinstance(r.get(k), (str, int, float))
                   and not isinstance(r.get(k), bool))
               for k in _TEXT_FIELDS)


def _clean(r: dict) -> dict:
    return {**r, **{k: str(r[k]) for k in _TEXT_FIELDS
                    if r.get(k) is not None}}


def _household_lock(conn) -> None:
    """One orders push at a time per household, until the transaction
    ends. Both paths decide from what is stored and then write; two pushes
    deciding at once would each write what the other just wrote."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                 ("oikonome:amazon-import:" + str(conn.execute(
                     "SELECT current_setting('app.tenant_id', true) AS t"
                 ).fetchone()["t"]),))


def _insert_order(conn, r: dict, rdate, amount: float, items: list):
    """Store one cleaned row under its key, unless the key is taken."""
    return conn.execute(
        """INSERT INTO amazon_orders (dedup_key, account, date,
               amount, payee, seller, memo, category,
               category_source, order_number, is_refund,
               payment_method, items_json, inserted_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'rules',%s,%s,%s,%s,now())
           ON CONFLICT (tenant_id, dedup_key) DO NOTHING""",
        (r["dedup_key"], amazon_label(r.get("account"), "main"),
         rdate, amount,
         r.get("payee") or "Amazon", r.get("seller") or "",
         r.get("memo") or "", r.get("category") or "",
         r.get("order_number") or "",
         int(bool(r.get("is_refund"))),
         r.get("payment_method") or "", jsonb(items)))


# how far apart two dates of one re-dated order may be
_REDATE_DAYS = 10


class _Redates:
    """The stored rows a push may re-date: those of its order numbers whose
    own key it does not send. Read once for the push and looked up by day
    and amount, because a push carries thousands of rows and may hold as
    many of one order. Nothing the push writes joins them: a row it adds or
    re-dates carries a key it sent."""

    def __init__(self, conn, orders: list[dict]):
        pushed = {r["dedup_key"] for r in orders if r.get("dedup_key")}
        numbers = {str(r.get("order_number") or "") for r in orders} - {""}
        self.days: dict[tuple, list[tuple[float, str]]] = {}
        for s in conn.execute(
                """SELECT dedup_key, account, order_number, is_refund, date,
                          amount
                   FROM amazon_orders WHERE order_number = ANY(%s)""",
                (sorted(numbers),)) if numbers else ():
            if s["dedup_key"] not in pushed and math.isfinite(s["amount"]):
                self.days.setdefault(
                    (s["account"], s["order_number"], s["is_refund"],
                     s["date"].toordinal()), []).append(
                    (s["amount"], s["dedup_key"]))
        for rows in self.days.values():
            rows.sort()

    def take(self, account: str, number: str, refund: int, day,
             amount: float) -> str | None:
        """The key of the one row that is this charge under another date,
        no longer offered to the push's other rows; None when no row
        qualifies, or more than one."""
        found = []
        on = day.toordinal()
        for d in range(on - _REDATE_DAYS, on + _REDATE_DAYS + 1):
            rows = self.days.get((account, number, refund, d))
            if not rows or d == on:
                continue
            i = bisect_right(rows, -0.005, key=lambda s: s[0] - amount)
            for s in rows[i:i + 2]:
                if s[0] - amount < 0.005:
                    found.append((rows, s))
            if len(found) > 1:
                return None
        if not found:
            return None
        rows, s = found[0]
        del rows[bisect_left(rows, s)]
        return s[1]


def import_orders(conn, orders: list[dict]) -> dict:
    if not isinstance(orders, list) or not orders:
        raise ValueError("payload needs a non-empty orders list")
    if len(orders) > MAX_ORDERS:
        raise ValueError(f"too many orders (max {MAX_ORDERS})")
    # a collector relays the portal's text; U+0000 cannot be stored
    orders = strip_nul(orders)

    def count():
        return conn.execute(
            "SELECT count(*) n FROM amazon_orders").fetchone()["n"]

    before = count()
    drifted = patched = accepted = 0
    orders = [_clean(r) for r in orders
              if isinstance(r, dict) and _texts_ok(r)]
    with conn.transaction():
        # one push at a time per tenant: the drift re-date is a read
        # (no row under the new key, one candidate under the old) followed
        # by a rename, and a concurrent push still carrying the OLD key
        # could insert it back between the two — the same order twice
        _household_lock(conn)
        # rows in THIS push are never re-dates of each other: a re-date
        # sends the new key in place of the old one, while a split shipment
        # charged twice sends both keys side by side
        redates = _Redates(conn, orders)
        renamed: list[tuple[str, str]] = []
        for r in orders:
            if not isinstance(r, dict):
                continue
            if not r.get("dedup_key") or not r.get("date"):
                continue
            if not key_fits(r.get("dedup_key")):
                continue
            # parse once, skip junk here: an unparsed string riding into
            # the ::date cast below turns a malformed date from the push
            # door (reachable with a script token) into a Postgres
            # InvalidDatetimeFormat no handler catches — a bare 500 for one
            # bad row in a nightly batch. Skip the row, keep the push.
            try:
                rdate = as_date(r["date"])
            except (ValueError, TypeError):
                continue
            if rdate is None:
                continue
            items = r.get("items") or []
            if not isinstance(items, list):
                # the column is a list and every reader treats it as one;
                # an object or a number here would be stored verbatim and
                # detonate the ledger search for the whole household
                items = []
            # a row without a usable amount is skipped like a row without
            # a usable date — one bad row must not 400 the whole push
            try:
                # a JSON boolean is not a dollar amount — float(True) is
                # 1.0, so it has to be refused by type, not by parsing
                if isinstance(r.get("amount"), bool):
                    raise TypeError
                amount = float(r["amount"])
            except (KeyError, TypeError, ValueError, OverflowError):
                # OverflowError: a JSON integer too wide for a double
                continue
            # finite is not enough: the matchers work in cents, and an
            # amount past any real charge overflows on the way there
            if not math.isfinite(amount) or abs(amount) > MAX_AMOUNT:
                continue
            order_number = str(r.get("order_number") or "")
            accepted += 1
            # Amazon sometimes re-dates an order a few days later (ship vs
            # order date) — refresh the existing row instead of duplicating.
            # ONLY when the order number identifies the order (a blank one
            # would match every same-amount charge in a ten-day window and
            # merge distinct orders), only when exactly one row qualifies
            # (a split shipment charged twice is two real rows), and never
            # when the incoming key already has a row of its own (the
            # rename would collide with it).
            drift = None
            if order_number and not conn.execute(
                    "SELECT 1 FROM amazon_orders WHERE dedup_key=%s",
                    (r["dedup_key"],)).fetchone():
                drift = redates.take(
                    amazon_label(r.get("account"), "main"), order_number,
                    int(bool(r.get("is_refund"))), rdate, amount)
            # a candidate gone since it was read (its household is being
            # reset) is no row to re-date: the order is stored as new
            if drift and conn.execute(
                    "UPDATE amazon_orders SET date=%s, dedup_key=%s "
                    "WHERE dedup_key=%s",
                    (rdate, r["dedup_key"], drift)).rowcount:
                renamed.append((drift, r["dedup_key"]))
                drifted += 1
                continue
            cur = _insert_order(conn, r, rdate, amount, items)
            if cur.rowcount == 0 and items:
                # an earlier itemless push learned its line items later
                patched += conn.execute(
                    """UPDATE amazon_orders SET items_json=%s, memo=%s,
                           category=CASE WHEN category_source='llm'
                                         THEN category ELSE %s END
                       WHERE dedup_key=%s AND items_json='[]'::jsonb""",
                    (jsonb(items), r.get("memo") or "",
                     r.get("category") or "", r["dedup_key"])).rowcount
        # what hangs off a re-dated order follows its key, in one statement
        # each: a match has no index by order
        for table in ("amazon_matches", "amazon_summaries") if renamed else ():
            conn.execute(
                f"""UPDATE {table} t SET dedup_key = k.new
                    FROM unnest(%s::text[], %s::text[]) AS k(old, new)
                    WHERE t.dedup_key = k.old""",
                ([o for o, _ in renamed], [n for _, n in renamed]))

    # the order↔txn matcher is a full-table pass — skip it when
    # this push changed nothing (a nightly collector mostly re-pushes the
    # same window). Late-arriving TRANSACTIONS still get matched by the
    # nightly worker sweep, which runs run_match unconditionally.
    after = count()
    changed = (after - before) or drifted or patched
    if changed:
        from ..engine import amazon_match, llm_categorize
        # run_match rebuilds amazon_matches with a DELETE-then-reinsert from
        # a snapshot it read earlier, so two chains running at once overwrite
        # each other with stale matches (and their two full-table writes can
        # deadlock). The nightly sweep and the hourly sync already serialize
        # on this per-tenant lock; this push is the third door into the same
        # chain and takes it too.
        #
        # try-lock, not wait: this is the synchronous body of a collector's
        # HTTP request, and the pass it would be waiting on is a full-table
        # sweep — blocking a request thread for minutes is worse than not
        # matching now. Nothing is lost by skipping, for the same reason the
        # "no order changes" branch below is safe: the nightly sweep runs
        # run_match unconditionally, and the response says which happened.
        with llm_categorize.amazon_chain_lock(conn) as got:
            match = amazon_match.run_match(conn) if got else {
                "skipped": "the Amazon match chain is already running; "
                           "the next sweep matches these orders"}
    else:
        match = {"skipped": "no order changes in this push"}

    # the heartbeat says the collector RAN AND WAS UNDERSTOOD: a push whose
    # every row was rejected must not read as fresh, or a broken scraper
    # looks healthy on the Doctor page for as long as it keeps posting
    # junk. An honestly empty push (nothing new to report) still counts.
    from . import heartbeat
    if not orders or accepted:
        heartbeat.stamp(conn, "amazon-orders", rows=accepted,
                        label="Amazon orders")

    return {"ok": True, "pushed": len(orders), "new": after - before,
            "date_drift_refreshed": drifted, "items_patched": patched,
            "orders": {"before": before, "after": after},
            "amazon_match": match}


# ---- pushes by order: the path that only adds ----------------------------
#
# specs/store-orders-by-order.md holds the rule and its reasons. In short:
# rows are added to one side of an order (purchases, refunds) only when
# every row already stored there is accounted for by the rows sent, and the
# result stays within the total the order states. Anything that cannot be
# decided safely is refused and listed. This path INSERTs and nothing else:
# no stored row is re-dated, filled or removed here.

DEFAULT_ACCOUNT = "main"
# how the sender read the order: the store's own charge rows (from a list,
# from the order's own view, from an export's shipments), or one row at the
# order's stated total when no charge rows could be read
READINGS = ("list", "order_view", "shipments", "total_only")
TOTAL_ONLY = "total_only"
SOURCES = ("plugin", "export")
REFUSALS = ("bad_row", "no_order_number", "key_mismatch", "mixed_account",
            "mixed_total", "mixed_reading", "no_total", "unknown_reading",
            "identical_charges", "total_only_shape", "sum")
# two readings of one charge may date it a few days apart (ordered,
# shipped, charged); the same span the ordinary push re-dates within
PAIR_WINDOW_DAYS = 10
# the longest order number, account label or key this path takes; real
# ones are a few dozen characters, and the key is an index entry
MAX_KEY_TEXT = 200


def order_key(account: str, order_number: str, day, is_refund,
              cents: int) -> str:
    """The key of a store-order row, from its own fields:
    account|order|YYYY-MM-DD|C or R|amount. The amount is written from
    whole cents (an optional minus, the dollars, a point, two digits), so
    no float formatting can spell one amount two ways. The one definition;
    docs/community-scripts.md states it for whoever builds keys elsewhere."""
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return (f"{account}|{order_number}|{day.isoformat()}|"
            f"{'R' if is_refund else 'C'}|{sign}{whole}.{part:02d}")


def _plain_zero(key: str) -> str:
    return key[:-5] + "0.00" if key.endswith("|-0.00") else key


def keys_equal(a: str, b: str) -> bool:
    """Whether two keys name one row. Keys stored before the formula was a
    contract may spell zero as -0.00; that is the only tolerated variant."""
    return _plain_zero(a) == _plain_zero(b)


_LAST_FOUR = re.compile(r"(?<!\d)\d{4}\Z")


def last_four(method) -> str | None:
    """The card digits a payment method carries: its last four characters
    when they are digits and the one before them is not."""
    m = _LAST_FOUR.search(method or "")
    return m.group(0) if m else None


def _means(method) -> str | None:
    """What a payment method pins the payment to: a card's last four, a
    store balance, or nothing (None)."""
    return last_four(method) or (
        "balance" if method in BALANCE_METHODS else None)


def methods_contradict(a, b) -> bool:
    """Whether two payment methods cannot be one payment: two different
    cards, or a card and a store balance (store_match.BALANCE_METHODS). A
    method that names no card (empty, unknown, a card type alone, or only
    "not on a card") may be any payment and contradicts nothing."""
    ma, mb = _means(a), _means(b)
    return ma is not None and mb is not None and ma != mb


def _whole_cents(value) -> int | None:
    """A money amount as whole cents, or None when it is not one: not a
    number, not finite, past any real charge, or a fraction of a cent (two
    senders could round that two ways, and the key holds only cents)."""
    try:
        if isinstance(value, bool):
            return None
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(amount) or abs(amount) > MAX_AMOUNT:
        return None
    cents = round(amount * 100)
    return cents if abs(amount * 100 - cents) < 1e-3 else None


def _read_row(r) -> dict:
    """One pushed row, checked. Returns {"order": …, "why": reason} for a
    row that is refused, or the row's parsed fields."""
    if not isinstance(r, dict):
        return {"order": "", "why": "bad_row"}
    number = r.get("order_number")
    if isinstance(number, bool) or not isinstance(
            number, (str, int, float, type(None))):
        return {"order": "", "why": "bad_row"}
    if not number:
        return {"order": "", "why": "no_order_number"}
    order = str(number).replace("\x00", "")
    if not order:
        return {"order": "", "why": "no_order_number"}
    if len(order) > MAX_KEY_TEXT:
        # too long to be an order number, and too long to list back
        return {"order": "", "why": "bad_row"}
    bad = {"order": order, "why": "bad_row"}
    try:
        # U+0000 cannot be stored: dropped from values, and a row with one
        # in a nested key (or nested past reading) is this row's fault only
        r = strip_nul(r)
    except ValueError:
        return bad
    # the ordinary push's checks: text fields, a key, a date, an amount
    if not _texts_ok(r):
        return bad
    r = _clean(r)
    if not r.get("dedup_key") or not r.get("date"):
        return bad
    # the key holds both texts and a few dozen characters more
    if len(str(r.get("account") or "")) > MAX_KEY_TEXT or len(
            r["dedup_key"]) > 2 * MAX_KEY_TEXT + 50:
        return bad
    try:
        rdate = as_date(r["date"])
    except (ValueError, TypeError):
        return bad
    cents = _whole_cents(r.get("amount"))
    if rdate is None or not cents:
        # zero is refused too: a row of no money explains no charge
        return bad
    flag = r.get("is_refund")
    if isinstance(flag, (str, list, dict)) or flag not in (None, 0, 1):
        return bad
    refund = bool(flag)
    # a purchase is money out (negative), a refund money back; a row whose
    # sign says otherwise would count against the total the wrong way
    if (cents > 0) != refund:
        return bad
    items = r.get("items") or []
    account = amazon_label(r.get("account"), DEFAULT_ACCOUNT)
    key = order_key(account, order, rdate, refund, cents)
    out = {"order": order, "row": r, "date": rdate, "cents": cents,
           # the cents the key states, never the float or text that
           # spelled them
           "amount": cents / 100, "refund": refund, "key": key,
           "account": account, "method": r.get("payment_method") or "",
           "items": items if isinstance(items, list) else [],
           "total": _whole_cents(r.get("order_total")),
           "reading": r.get("reading")}
    if not keys_equal(key, r["dedup_key"]):
        out["why"] = "key_mismatch"
    return out


def _group_refusal(rows: list[dict]) -> str | None:
    """Why a whole order is refused before anything stored is consulted,
    in a fixed order of checks so the reason never depends on row order."""
    for why in ("bad_row", "key_mismatch"):
        if any(p.get("why") == why for p in rows):
            return why
    if len({p["account"] for p in rows}) > 1:
        return "mixed_account"
    if any(p["total"] is None or p["total"] < 0 for p in rows):
        return "no_total"
    if len({p["total"] for p in rows}) > 1:
        return "mixed_total"
    if any(not isinstance(p["reading"], str) or p["reading"] not in READINGS
           for p in rows):
        return "unknown_reading"
    if len({p["reading"] for p in rows}) > 1:
        return "mixed_reading"
    if len({p["key"] for p in rows}) < len(rows):
        return "identical_charges"
    if rows[0]["reading"] == TOTAL_ONLY and (
            len(rows) > 1 or rows[0]["refund"]):
        return "total_only_shape"
    return None


def _stored_cents(amount) -> int | None:
    try:
        return round(amount * 100) if math.isfinite(amount) else None
    except (TypeError, ValueError, OverflowError):
        return None


class _Free:
    """The unpaired stored rows of one amount, in date order, so the
    nearest one is looked up instead of searched for: an order may hold
    thousands of rows, and comparing each pushed row with each of them
    holds the household's lock for as long as it takes."""

    def __init__(self):
        self.every: list[tuple[int, str]] = []
        self.by_means: dict[str | None, list[tuple[int, str]]] = {}

    def _lists(self, means):
        return self.every, self.by_means.setdefault(means, [])

    def put(self, day: int, key: str, means) -> None:
        for rows in self._lists(means):
            insort(rows, (day, key))

    def take(self, day: int, key: str, means) -> None:
        for rows in self._lists(means):
            del rows[bisect_left(rows, (day, key))]

    def nearest(self, day: int, means) -> tuple[int, int, str] | None:
        """(days away, day, key) of the nearest row whose method does not
        contradict `means`; a tie goes to the earlier day, then the
        smaller key."""
        fits = ([self.every] if means is None else
                [self.by_means.get(means, []), self.by_means.get(None, [])])
        near = []
        for rows in fits:
            i = bisect_left(rows, (day, ""))
            if i < len(rows):
                near.append((rows[i][0] - day, *rows[i]))
            if i:
                # the last day before, at its smallest key
                j = bisect_left(rows, (rows[i - 1][0], ""))
                near.append((day - rows[j][0], *rows[j]))
        return min(near, default=None)


def _pair(stored: list[dict], pushed: list[dict], windowed: bool):
    """Pair pushed rows with stored rows of one side of one order, one to
    one. Returns (pushed rows left unpaired, whether any stored row is).

    The order of work is fixed, so the result never depends on the order
    the rows arrived in: every same-key pair first; then the pushed rows
    left, by date, cents and method, each taking the nearest unpaired
    stored row of the same cents whose method does not contradict (within
    the window, unless the reading is one row dated the order's day, which
    may sit weeks from the charge); a tie goes to the earlier stored date,
    then the smaller key."""
    free = {_plain_zero(s["dedup_key"]): s for s in stored}
    left = []
    for p in pushed:
        if free.pop(_plain_zero(p["key"]), None) is None:
            left.append(p)
    if not left:
        return [], bool(free)
    by_cents: dict[int | None, _Free] = {}
    means = {}
    for k, s in free.items():
        means[k] = _means(s["payment_method"])
        by_cents.setdefault(_stored_cents(s["amount"]), _Free()).put(
            s["date"].toordinal(), k, means[k])
    unpaired = []
    for p in sorted(left, key=lambda p: (p["date"], p["cents"], p["method"],
                                         p["key"])):
        rows = by_cents.get(p["cents"])
        near = rows and rows.nearest(p["date"].toordinal(),
                                     _means(p["method"]))
        if near and not (windowed and near[0] > PAIR_WINDOW_DAYS):
            _, on, k = near
            rows.take(on, k, means[k])
            del free[k]
        else:
            unpaired.append(p)
    return unpaired, bool(free)


def _decide_side(stored: list[dict], pushed: list[dict], total: int,
                 reading: str) -> tuple[str, list[dict]]:
    """One side of one order: (outcome, rows to add). The outcome is
    "absent" (nothing pushed for the side), "same", "frozen", "sum" or
    "add"."""
    if not pushed:
        return "absent", []
    add, stored_left = _pair(stored, pushed, windowed=reading != TOTAL_ONLY)
    if reading == TOTAL_ONLY and stored:
        # the weakest reading never adds beside anything stored: it is the
        # stored charge, or the order is stored in another shape
        return ("frozen" if add else "same"), []
    if stored_left:
        # a stored row this reading did not account for: the order is held
        # in a shape the reading cannot be mapped onto, and any addition
        # could be the same money twice
        return "frozen", []
    if not add:
        return "same", []
    held = sum(abs(_stored_cents(s["amount"]) or 0) for s in stored)
    if held + sum(abs(p["cents"]) for p in add) > total:
        return "sum", []
    return "add", add


class _KeyTaken(Exception):
    """A row's key was taken between the decision and the insert."""


def known_accounts(conn) -> list[str]:
    """The account labels this household already uses: those its stored
    orders carry and those a person rule names, in use or switched off."""
    return sorted({r["label"] for r in conn.execute(
        "SELECT DISTINCT account AS label FROM amazon_orders "
        "UNION SELECT key FROM person_rules WHERE kind = %s",
        (AMAZON_KIND,))})


def import_by_order(conn, orders: list, *, dry_run: bool = False,
                    source: str = "export",
                    new_account: str | None = None) -> dict:
    """Add the pushed orders' rows under the add rule; change nothing
    stored. `dry_run` decides everything and writes nothing. `source` only
    names the heartbeat. `new_account` is the one label the sender says is
    new to this household; any other unknown label is refused."""
    if not isinstance(orders, list) or (not orders and not dry_run):
        # a dry run of no orders is a connection check and answers; a real
        # push of none is refused in the ordinary push's words
        raise ValueError("payload needs a non-empty orders list")
    if len(orders) > MAX_ORDERS:
        raise ValueError(f"too many orders (max {MAX_ORDERS})")
    if source not in SOURCES:
        raise ValueError("source must be plugin or export")

    out = {"new": 0, "grew": 0, "same": 0, "added": [], "already_stored": [],
           "other_account": [], "unknown_account": [], "refused": []}
    groups: dict[str, list[dict]] = {}
    n_groups = 0
    for r in orders:
        p = _read_row(r)
        if not p["order"]:
            # no order to belong to: refused by itself
            n_groups += 1
            out["refused"].append({"order": "", "why": p["why"]})
        else:
            groups.setdefault(p["order"], []).append(p)
    n_groups += len(groups)

    decided: dict[str, list[dict]] = {}
    for order, rows in groups.items():
        why = _group_refusal(rows)
        if why:
            out["refused"].append({"order": order, "why": why})
        else:
            decided[order] = rows
    labels = {rows[0]["account"] for rows in decided.values()}
    understood = sum(len(rows) for rows in decided.values())

    with conn.transaction():
        if decided:
            _household_lock(conn)
        known = set(known_accounts(conn))
        by_order: dict[str, list[dict]] = {}
        by_key: dict[str, dict] = {}
        if decided:
            for s in conn.execute(
                    """SELECT dedup_key, account, order_number, date, amount,
                              is_refund, payment_method
                       FROM amazon_orders
                       WHERE order_number = ANY(%s) OR dedup_key = ANY(%s)""",
                    (list(decided), [p["row"]["dedup_key"]
                                     for rows in decided.values()
                                     for p in rows]
                     + [p["key"] for rows in decided.values() for p in rows])):
                s = dict(s)
                by_order.setdefault(s["order_number"], []).append(s)
                by_key[_plain_zero(s["dedup_key"])] = s
        # Rows stored without an order number (the ordinary push takes
        # them) cannot be found by order. Read by account, they stand in
        # the way of any pushed row they could be: see `orderless` below.
        # Held as the days each amount was charged on: a household may
        # store any number of them, and every pushed row asks.
        loose: dict[tuple[str, int | None], list[int]] = {}
        if decided:
            for s in conn.execute(
                    """SELECT account, date, amount FROM amazon_orders
                       WHERE btrim(order_number) = '' AND account = ANY(%s)""",
                    (sorted(labels),)):
                loose.setdefault((s["account"], _stored_cents(s["amount"])),
                                 []).append(s["date"].toordinal())
            for days in loose.values():
                days.sort()

        def orderless(rows: list[dict]) -> bool:
            """Whether a stored row without an order number could be one
            of these rows' charge: same account, same cents, dated within
            the pairing window."""
            for p in rows:
                days = loose.get((p["account"], p["cents"]), ())
                on = p["date"].toordinal()
                i = bisect_left(days, on - PAIR_WINDOW_DAYS)
                if i < len(days) and days[i] <= on + PAIR_WINDOW_DAYS:
                    return True
            return False

        for order, rows in decided.items():
            account = rows[0]["account"]
            held = by_order.get(order, [])
            if any(s["account"] != account for s in held):
                out["other_account"].append(order)
                continue
            if account not in known and account != new_account:
                out["unknown_account"].append(order)
                continue
            # a pushed key already held by a row with other fields (another
            # order, or the other side): the key is taken, so the order
            # cannot be stored as read
            taken = [by_key.get(_plain_zero(p["key"])) for p in rows]
            if any(s is not None and (s["order_number"] != order
                                      or bool(s["is_refund"]) != p["refund"])
                   for s, p in zip(taken, rows)):
                out["already_stored"].append(order)
                continue
            if orderless(rows):
                # the charge may already be stored under no order number;
                # nothing can show it is not, so nothing is added
                out["already_stored"].append(order)
                continue
            sides = [_decide_side(
                [s for s in held if bool(s["is_refund"]) == refund],
                [p for p in rows if p["refund"] == refund],
                rows[0]["total"], rows[0]["reading"])
                for refund in (False, True)]
            outcomes = {o for o, _ in sides}
            if "sum" in outcomes:
                # one side past the total refuses the order whole: a
                # reading wrong about one side is not trusted for the other
                out["refused"].append({"order": order, "why": "sum"})
                continue
            add = [p for _, side in sides for p in side]
            if add and not dry_run:
                try:
                    with conn.transaction():
                        for p in add:
                            row = {**p["row"], "dedup_key": p["key"]}
                            if _insert_order(conn, row, p["date"],
                                             p["amount"],
                                             p["items"]).rowcount != 1:
                                raise _KeyTaken
                except _KeyTaken:
                    out["already_stored"].append(order)
                    continue
            if "frozen" in outcomes:
                out["already_stored"].append(order)
            if add:
                out["added"] += [p["key"] for p in add]
                out["grew" if held else "new"] += 1
            elif "frozen" not in outcomes:
                out["same"] += 1

    added = bool(out["added"]) and not dry_run
    match = None
    if not dry_run:
        if added:
            from ..engine import amazon_match, llm_categorize
            # as the ordinary push does: only if the chain is free now
            with llm_categorize.amazon_chain_lock(conn) as got:
                match = amazon_match.run_match(conn) if got else {
                    "skipped": "the Amazon match chain is already running; "
                               "the next sweep matches these orders"}
        else:
            match = {"skipped": "no order changes in this push"}
        # the sender ran and was understood: at least one order was read
        # whole. A push of nothing but unreadable orders must not look
        # fresh.
        if understood:
            from . import heartbeat
            beat = (heartbeat.STORE_ORDERS_PLUGIN if source == "plugin"
                    else heartbeat.STORE_ORDERS)
            heartbeat.stamp_unwatched(conn, beat[0], rows=understood,
                                      label=beat[1])

    for name in ("added", "already_stored", "other_account",
                 "unknown_account"):
        out[name].sort()
    out["refused"].sort(key=lambda x: (x["order"], x["why"]))
    return {"ok": True, "by_order": True, "dry_run": bool(dry_run),
            "pushed": len(orders), "groups": n_groups,
            "account_known": labels <= known,
            "known_accounts": sorted(known), **out, "amazon_match": match}
