"""Business books — deduction-bucket classification, a P&L,
and the §195/§248 start-up-cost calculation.

The three-bucket split plain expense tracking gets wrong:
  organizational — cost of CREATING the entity (§248)
  startup_195    — other pre-operating start-up costs (§195)
  operating      — ordinary post-open operating expenses (Schedule C)
The entity's business_start_date is the hinge (costs before it are org/§195).

This is categorization + summary, NOT tax advice — the P&L and the start-up
figures are informational; the CPA decides. (Out-of-scope by design.)
"""
from __future__ import annotations

import datetime as dt
from bisect import bisect_right
from typing import NamedTuple

BUCKETS = ("organizational", "startup_195", "operating")

# a business transaction = assigned per-row, OR on an entity-assigned
# account WITH NO per-row override. The row-level entity_id is an OVERRIDE
# (entities.assign_transaction's contract: 'or None to clear the override —
# falls back to the account's assignment'), not a second membership.
# A plain OR would make it a UNION — a row on Acme's account
# reassigned to Beta would match Acme through the ACCOUNT clause and Beta
# through the ENTITY clause, counting one $2,000 payment as $4,000 of
# business expense across the two P&Ls (and on into retained earnings).
# expense/revenue classification (money out/in, excluding transfers + CC
# payments) is applied per-row in pnl() — it needs category_detailed, which
# entity_transactions() carries.
# SHADOW EXCLUSION, like every other money aggregate in this codebase
# (`reporting._live_accounts`, `retirement.current_buckets`, `forecast`):
# non-primary linked accounts are dropped before summing, so a dual-source
# account never counts twice. A business account linked through two
# aggregators (the flow links.py documents) leaves two rows sharing one
# group, and the Business page's account picker assigns each row on its
# own, so both can carry entity_id; without this predicate the overlapping
# history would reach the P&L twice.
#
# Same `app.shadow_ids` session variable reporting.py reads: set per
# tenant_connect, empty when nothing is linked, so this is a no-op for the
# overwhelming majority of tenants.
from . import reporting  # noqa: E402
from .categories import LOAN_PROCEEDS  # noqa: E402
from . import merchant_dedup as _md

#
# LOAN-ACCOUNT EXCLUSION, the rule the personal spend and income readers
# apply (budget.SPEND_ONLY_SQL): a loan account's rows are the servicer's
# side of payments the checking account already recorded. A business that
# assigns its vehicle or SBA loan to the entity (the balance sheet lists it
# as a liability) would otherwise book each payment's received leg as
# gross receipts and the servicer's interest postings as a second expense
# beside the checking payment that paid them.
_BIZ_TXN = ("(t.entity_id = %(eid)s OR (t.entity_id IS NULL "
            "AND t.account_id IN "
            "(SELECT id FROM accounts WHERE entity_id = %(eid)s)))"
            " AND t.account_id NOT IN "
            "(SELECT id FROM accounts WHERE type = 'loan')"
            + reporting._NOT_SHADOW.format(col="t.account_id"))

# Money that MOVED but was never spent. `pnl()` skips these per-row (same
# double-count rule as the personal side), and the Schedule C review queue
# must skip them too — otherwise `unclassified_count` lights the "Needs
# attention" tile for card payments and inter-account transfers that
# classifying cannot resolve: pick any line and the P&L is unchanged, leave
# it and the tile stays lit. An owner's tax payment (_TAX_PAYMENT below)
# is left out of the queue for the same reason: the books already keep it
# off the P&L, and the worksheet is where a deductible one gets its line.
#
# Expenses only (both callers filter `t.amount > 0`), so the exact-match
# form from `_pnl_core`'s expense branch is the right one.
_NOT_FLOW = """
               AND COALESCE(t.category_override, t.category_primary, '')
                   NOT IN ('TRANSFER_OUT', 'TRANSFER_IN')
               AND COALESCE(t.category_detailed, '')
                   NOT IN ('LOAN_PAYMENTS_CREDIT_CARD_PAYMENT',
                           'GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT')"""


# An owner's tax paid out of the business account is not a business cost.
# A sole proprietor or single-member LLC pays federal and state income tax
# and self-employment tax on the OWNER's return; Schedule C line 23 and
# §275 exclude both, so booking a 1040-ES payment as "Taxes and licenses"
# lowers the very profit the tax is figured on, and each quarter's payment
# shrinks the next quarter's estimate. The books treat such a payment like
# an owner draw (skipped, the way a transfer is), and a tax refund paid
# into the business like capital coming back.
#
# A tax the BUSINESS owes and deducts (the employer's payroll share, a
# property or excise tax) carries the same aggregator label, so the rule
# yields to the user: a row given a Schedule C line on the worksheet is a
# business cost again. The review queue leaves these rows out (_NOT_FLOW)
# so the default does not light "Needs attention" every quarter.
_TAX_PAYMENT = "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT"
_TAX_REFUND = "INCOME_TAX_REFUND"


def _is_owner_tax(t: dict) -> bool:
    """A tax payment or tax refund the books keep out of the P&L (see
    _TAX_PAYMENT): the aggregator's detailed label, and no Schedule C line
    the user chose for it."""
    return ((t.get("cat_detailed") or "") in (_TAX_PAYMENT, _TAX_REFUND)
            and not t.get("sched_c_line"))


def _tax_year_window(year: int) -> tuple[dt.date, dt.date]:
    """The dates whose tax payments count toward `year`'s estimates. The
    fourth estimate falls due on January 15 of the next year, so a payment
    made in January belongs to the year before it; one made from February
    on is the current year's."""
    return dt.date(year, 2, 1), dt.date(year + 1, 1, 31)


def estimated_tax_paid(rows, year: int | None) -> float:
    """Tax already paid out of the business toward `year` (the owner tax
    payments _is_owner_tax keeps off the P&L, net of a refund of one).
    `rows` must reach into January of the next year, so the caller passes
    the entity's whole history. All history when `year` is None."""
    lo, hi = (_tax_year_window(year) if year is not None
              else (dt.date.min, dt.date.max))
    paid = 0.0
    for t in rows:
        if (t.get("cat_detailed") or "") != _TAX_PAYMENT \
                or not _is_owner_tax(t):
            continue
        d = _row_date(t)
        if d is not None and lo <= d <= hi:
            paid += _net(t)
    return round(paid, 2)


def default_bucket(business_start_date, txn_date) -> str:
    """Costs dated before the business opened are pre-operating (default the
    §195 start-up bucket — the user reclassifies filing/legal to organizational);
    on/after the start date they're operating."""
    if business_start_date and txn_date and txn_date < business_start_date:
        return "startup_195"
    return "operating"



# ---- Schedule C expense lines -------------------------------------------
# Part II of IRS Form 1040 Schedule C is a PRINTED list of expense lines, so
# unlike personal categories (open, user-invented) this taxonomy is closed:
# every operating expense has to land on one of these to be reportable.
# Stored on business_txn_class.sched_c_line and rolled up by pnl()'s
# operating_by_line. Values are the FORM'S OWN WORDING, not snake_case
# identifiers: they are displayed verbatim in the P&L and the CSV
# export, and existing rows already use this shape.
#
# NOT tax advice, and deliberately not clever: meals are partially
# deductible, some purchases are capital rather than expense, vehicle and
# home-office use have their own methods. This maps a transaction to a LINE;
# what is deductible on that line is the CPA's call.
SCHED_C_LINES = (
    "Advertising",
    "Car and truck expenses",
    "Commissions and fees",
    "Contract labor",
    "Depletion",
    "Depreciation",
    "Employee benefit programs",
    "Insurance",
    "Interest",
    "Legal and professional services",
    "Office expense",
    "Pension and profit-sharing plans",
    "Rent or lease",
    "Repairs and maintenance",
    "Supplies",
    "Taxes and licenses",
    "Travel",
    "Meals",
    "Utilities",
    "Wages",
    "Other expenses",
)

# The line the ledger's own category would suggest. The review queue
# suggests nothing from it (a web host and an ad network both
# arrive as "general services"): kept only so a saved line that is exactly
# this guess — most likely a guess accepted, not the owner's own choice —
# is not "learned" and repeated for that merchant (suggest_lines).
_RETIRED_CATEGORY_GUESS = {
    "TRANSPORTATION": "Car and truck expenses",
    "TRAVEL": "Travel",
    "FOOD_AND_DRINK": "Meals",
    "RENT_AND_UTILITIES": "Utilities",
    "GENERAL_SERVICES": "Legal and professional services",
    "PROFESSIONAL_SERVICES": "Legal and professional services",
    "GENERAL_MERCHANDISE": "Office expense",
    "HOME_IMPROVEMENT": "Repairs and maintenance",
    "GOVERNMENT_AND_NON_PROFIT": "Taxes and licenses",
    "INSURANCE": "Insurance",
}


# The car costs the IRS standard mileage rate stands in for: the "Car and
# truck expenses" line, and a TRANSPORTATION row nobody has given a line
# yet (it lands on that line by default). The rate covers only the costs of
# running the owner's OWN vehicle, so among the transportation codes only
# fuel and the catch-all count. Parking and tolls are allowed on top of the
# standard rate, and a fare for a vehicle someone else drives (a ride
# share, transit, a hired bike or scooter) is a cost the miles never
# covered — those stay deducted even on the car line. Repairs, tires,
# servicing and washes are coded as automotive services, not transportation,
# and default to another line, but the rate stands in for them just the
# same, so they count whatever line they sit on.
_VEHICLE_LINE = "Car and truck expenses"
_OWN_VEHICLE_CODES = frozenset({"TRANSPORTATION_GAS",
                                "TRANSPORTATION_OTHER_TRANSPORTATION"})
_VEHICLE_SERVICE_CODES = frozenset({"GENERAL_SERVICES_AUTOMOTIVE"})


def _is_vehicle_cost(t: dict, line: str | None) -> bool:
    """Whether a row booked on `line` is an actual vehicle operating cost —
    what an estimate that takes the standard mileage rate must not also
    deduct."""
    detailed = (t.get("cat_detailed") or "").upper()
    if detailed in _VEHICLE_SERVICE_CODES:
        return True
    if detailed.startswith("TRANSPORTATION_") \
            and detailed not in _OWN_VEHICLE_CODES:
        return False
    if line == _VEHICLE_LINE:
        return True
    return (not t.get("sched_c_line")
            and (t.get("category") or "").upper() == "TRANSPORTATION"
            and line == t.get("category"))


def _vehicle_line(t: dict) -> str | None:
    """What _is_vehicle_cost reads as the row's line: the line it counts
    on, or its category when it has none."""
    line = t.get("counted_line")
    return line if line and line != UNLINED else t.get("category")


# Money IN that is a merchant giving money BACK, not a customer paying. An
# inflow still carrying a spending category is the return of a purchase
# (a refunded chair keeps the store's GENERAL_MERCHANDISE), so the P&L nets
# it off the expense it reverses. Counted as revenue it would overstate
# gross receipts (Schedule C line 1) AND leave the expense line at its
# pre-refund figure — two wrong numbers whose difference happens to be
# right. Payment-in categories (INCOME, transfers) and user-invented or
# blank categories stay revenue: only a category that names a KIND OF
# SPENDING is evidence of a refund.
_REFUND_CATEGORIES = frozenset({
    "BANK_FEES", "ENTERTAINMENT", "FOOD_AND_DRINK", "GENERAL_MERCHANDISE",
    "GENERAL_SERVICES", "GOVERNMENT_AND_NON_PROFIT", "HOME_IMPROVEMENT",
    "MEDICAL", "PERSONAL_CARE", "RENT_AND_UTILITIES", "TRANSPORTATION",
    "TRAVEL", "PROFESSIONAL_SERVICES", "INSURANCE",
    # a payment on a loan that came back: the books count the payment as a
    # cost, so its return reverses that cost
    "LOAN_PAYMENTS",
})


# What the aggregator files a payment on a loan under.
_LOAN_PAYMENTS = "LOAN_PAYMENTS"
_CARD_PAYMENT = "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
INTEREST_LINE = "Interest"
# A lease the bank calls a loan: all of it is a cost, so a payment the
# person filed on this line is never said to include principal.
_LEASE_LINE = "Rent or lease"


def _in_loan_category(t: dict) -> bool:
    """A row (either sign) filed as a payment on a loan: its category now,
    or the bank's own when something other than the person's word on this
    one row (a merchant-wide rule, a bill, a store's record) rewrote it.
    A card payment and a row that is now a transfer are neither."""
    if (t.get("cat_detailed") or "") == _CARD_PAYMENT:
        return False
    cat = (t.get("category") or "").upper()
    if cat == _LOAN_PAYMENTS:
        return True
    return ("TRANSFER" not in cat and t.get("override_source") != "user"
            and (t.get("cat_original") or "").upper() == _LOAN_PAYMENTS)


def is_loan_payment(t: dict) -> bool:
    """A cost that is a payment on a loan (specs/business-books.md, "A loan
    payment: only the interest is a cost"): the person stated its
    interest, or it is filed as one."""
    return _is_cost(t) and (t.get("interest_amount") is not None
                            or _in_loan_category(t))


def _is_loan_in(t: dict) -> bool:
    """Money in that the business borrowed: a deposit the aggregator calls
    a loan's proceeds. Neither gross receipts nor the owner's money. A
    merchant-wide rule that rewrote its category leaves it borrowed; the
    owner's own word that it is income or a transfer wins."""
    if (t["amount"] or 0) >= 0:
        return False
    cat = (t.get("category") or "").upper()
    return cat == LOAN_PROCEEDS or (
        (t.get("cat_original") or "").upper() == LOAN_PROCEEDS
        and cat != "INCOME" and "TRANSFER" not in cat)


def _inflow_role(t: dict) -> str:
    """How a row of money IN counts in the books: "revenue", "refund" (it
    reverses a cost in its own bucket) or "skip" (capital, a transfer, a
    loan's proceeds, a card payment or an owner's tax refund — neither
    revenue nor a cost).

    The one rule for every place that reads inflows — the year-scoped P&L
    and the lifetime start-up scan both call it. A row whose ORIGINAL
    category was a transfer stays capital; a reader that netted it off
    start-up costs would shrink the year's deduction by the owner's own
    capital injection.

    - A deposit whose links claim only part of it is revenue for the
      unclaimed part whatever its category says (the same rule personal
      income applies, reporting.PARTLY_CLAIMED_DEPOSIT); its net figure is
      already that part.
    - A capital injection the aggregator labelled a transfer stays capital
      even after a merchant-wide rule rewrote its category (a rule written
      for a payment app's outflows also reaches its inflows) — it is
      revenue only when the user made it INCOME outright.
    - Otherwise a spending category marks a refund (_REFUND_CATEGORIES) and
      anything else is revenue."""
    if t.get("partly_claimed"):
        return "revenue"
    cat = (t.get("category") or "").upper()
    was_transfer = "TRANSFER" in (t.get("cat_original") or "").upper()
    is_cc_payment = (t.get("cat_detailed") or "") == \
        "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
    if "TRANSFER" in cat or is_cc_payment or _is_owner_tax(t) \
            or _is_loan_in(t) or (was_transfer and cat != "INCOME"):
        return "skip"
    if cat in _REFUND_CATEGORIES:
        return "refund"
    return "revenue"


# How far back a refund looks for the cost it reverses. Returns and
# billing corrections arrive within weeks; a year covers an annual renewal
# refunded late without pairing a refund with an unrelated purchase from
# the same store years earlier.
_REFUND_LOOKBACK = dt.timedelta(days=365)


def _is_cost(t: dict) -> bool:
    """A row the books count as a cost (money out that is not a transfer,
    a card payment or an owner's tax payment) — the expense branch's own
    test."""
    if (t["amount"] or 0) <= 0:
        return False
    if (t["category"] or "").upper() in ("TRANSFER_OUT", "TRANSFER_IN"):
        return False
    if _is_owner_tax(t):
        return False
    return (t.get("cat_detailed") or "") != "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"


def _row_date(t: dict) -> dt.date | None:
    d = t["date"]
    if d is None or isinstance(d, dt.date):
        return d
    return dt.date.fromisoformat(d)


def _loan_key(account_id) -> tuple:
    """Where _cost_index lists one account's loan payments: a tuple, so it
    can never be a payee's name."""
    return ("loan payments on", account_id)


def _exact_key(key, amount) -> tuple:
    """Where _cost_index lists the costs under `key` of one amount."""
    return ("exactly", key, amount)


def _payment_key(txn_id) -> tuple:
    """Where _cost_index holds one loan payment, by its row's id."""
    return ("loan payment", txn_id)


class _Cost(NamedTuple):
    """A cost row as a refund searches for it. A list built elsewhere for
    _reversed_cost needs only the first two, in this order."""
    date: dt.date
    gross: float
    bucket: str
    line: str | None
    counted: float          # what the P&L counts of it
    loan: bool              # a payment on a loan
    stated: bool            # with its interest stated
    unknown: bool           # counted whole, principal included
    id: str | None
    payee: str | None


def _is_loan_row(t: dict) -> bool:
    """is_loan_payment as _count_costs decided it; decided here for a row
    built without it. A row entity_transactions returned no longer says
    who chose its category, so it cannot be decided again."""
    loan = t.get("loan_payment")
    return is_loan_payment(t) if loan is None else loan


def _list_cost(index: dict, key, c) -> None:
    """List one cost under a payee (or a _loan_key), and by its amount."""
    index.setdefault(key, []).append(c)
    index.setdefault(_exact_key(key, c[1]), []).append(c)


def _cost_index(rows, start) -> dict:
    """payee -> [_Cost] of every cost row, oldest first — what a refund
    searches for the cost it reverses (_list_cost). Each account's loan payments are
    listed under _loan_key too, for a returned payment the bank names
    something else, and each payment under _payment_key. `rows` must be
    the entity's whole history with its costs counted (_count_costs): the
    cost can sit in an earlier year than the refund."""
    out: dict = {}
    for t in rows:
        if not _is_cost(t):
            continue
        d = _row_date(t)
        loan = _is_loan_row(t)
        c = _Cost(d or dt.date.min, round(float(t["amount"]), 2),
                  t["bucket"] or default_bucket(start, d), t["sched_c_line"],
                  _counted(t), loan, t.get("interest_amount") is not None,
                  bool(t.get("includes_principal")), t.get("id"),
                  t.get("payee"))
        if t.get("payee"):
            _list_cost(out, t["payee"], c)
        if loan:
            _list_cost(out, _loan_key(t.get("account_id")), c)
            out[_payment_key(c.id)] = [c]
    for v in out.values():
        v.sort(key=lambda c: c[0])
    return out


def _latest(costs, d: dt.date | None):
    """The last of `costs` (oldest first) dated on or before `d` and within
    _REFUND_LOOKBACK of it, or None. Found by halving: a payee can have
    tens of thousands of charges, and every refund asks."""
    if d is None or not costs:
        return None
    i = bisect_right(costs, d, key=lambda c: c[0])
    return costs[i - 1] if i and costs[i - 1][0] >= d - _REFUND_LOOKBACK \
        else None


def _reversed_cost(t: dict, index: dict):
    """The cost row a refund reverses, as an entry of `index`, or None.

    The loan payment it returns, when it returns one (the first of
    `returned_payments`, _match_returns). Else the same merchant's charge
    dated on or before the refund and within _REFUND_LOOKBACK: the exact
    amount if one matches (the most recent such), else the most recent
    charge. A refund is not a cost of its own
    date — a pre-opening purchase returned after opening reverses the
    §195 total, and bucketing it by date instead would cut operating
    expenses while the start-up total kept a cost that came back."""
    if t.get("returned_payments"):
        paid = index.get(_payment_key(t["returned_payments"][0]["txn_id"]))
        if paid:
            return paid[0]
    if not t.get("payee"):
        return None
    d, back = _row_date(t), round(-float(t["amount"] or 0), 2)
    return (_latest(index.get(_exact_key(t["payee"], back)), d)
            or _latest(index.get(t["payee"]), d))


class _Return(NamedTuple):
    """What a refund gives back, as _match_returns decides it."""
    parts: tuple = ()       # (the payment's _Cost, amount back, cost reversed)
    unmatched: float = 0.0  # filed as a loan payment, but no payment for it
    unfiled: bool = False   # may be a payment coming back: ask


class _Pile:
    """Costs under one key, the latest on top, as a pass over refunds in
    date order meets them: each cost is laid on once and taken off at most
    once, so the whole pass is one walk however many refunds there are."""

    def __init__(self, costs):
        self.costs, self.next, self.pile = costs or (), 0, []

    def top(self, d: dt.date, usable):
        """The latest cost a refund dated `d` could reverse that is still
        `usable` (once it is not, it never is again), or None."""
        while self.next < len(self.costs) and self.costs[self.next][0] <= d:
            self.pile.append(self.costs[self.next])
            self.next += 1
        while self.pile and not usable(self.pile[-1]):
            self.pile.pop()
        if self.pile and self.pile[-1][0] >= d - _REFUND_LOOKBACK:
            return self.pile[-1]
        return None


def _match_returns(rows, index: dict) -> dict:
    """refund id -> _Return, for every refund in `rows` (the entity's
    whole history) that returns a loan payment, is filed as one, or may be
    one. THE rule for which payment a return gives back
    (specs/business-books.md, "Which payment a refund returns").

    Oldest first, and a payment is given back once: each return uses up
    its amount of a payment, carries the rest to the payee's payment
    before that, and what no payment has room for is `unmatched`. So for
    every return: its amount = the parts + the unmatched rest, and a
    payment's returns never reverse more than it counted."""
    left: dict = {}         # cost id -> [amount, counted cost] not back
    piles: dict = {}

    def room(c) -> float:
        return left[c.id][0] if c.id in left else c.gross

    def top(kind, key, d, usable):
        if (kind, key) not in piles:
            costs = index.get(key)
            if kind == "loan" and costs:
                costs = [c for c in costs if c.loan]
            piles[kind, key] = _Pile(costs)
        return piles[kind, key].top(d, usable)

    def whole(c) -> bool:
        return room(c) == c.gross

    def take(c, back: float, kept: float) -> tuple:
        """Use up to `back` of a cost; `kept` is the share of the refund no
        linked reimbursement claims, the rest being no refund of a cost."""
        have = left.setdefault(c.id, [c.gross, c.counted])
        used = min(back, have[0])
        cost = min(have[1], c.counted * used / c.gross * kept)
        if used == have[0] and kept == 1.0:
            cost = have[1]              # the last of it, to the cent
        cost = round(cost, 2)
        have[0], have[1] = round(have[0] - used, 2), round(have[1] - cost, 2)
        return c, used, cost

    out: dict = {}
    refunds = [t for t in rows
               if t["amount"] < 0 and _inflow_role(t) == "refund"
               and _row_date(t) is not None]
    for t in sorted(refunds, key=lambda t: (_row_date(t), t["id"])):
        d, payee = _row_date(t), t.get("payee")
        back = rest = round(-float(t["amount"]), 2)
        if back <= 0:
            continue                    # less than half a cent
        kept = min(max(-_net(t) / back, 0.0), 1.0)
        filed = _in_loan_category(t)
        account = _exact_key(_loan_key(t.get("account_id")), back)
        exact = _exact_key(payee, back) if payee else None
        parts = []
        c = None
        if filed and exact:
            c = top("loan", exact, d, whole)
        if c is None and exact:
            c = top("any", exact, d, whole)
        if c is not None and (c.loan or filed):
            parts.append(take(c, rest, kept))
            if not c.loan:
                continue                # an ordinary charge given back
        elif filed:
            while rest > 0 and payee:
                c = top("loan", payee, d, lambda c: room(c) > 0)
                if c is None:
                    break
                parts.append(take(c, rest, kept))
                rest = round(rest - parts[-1][1], 2)
            if not parts:
                c = top("loan", account, d, whole)
                if c is not None:
                    parts.append(take(c, rest, kept))
                    rest = 0.0
            if rest > 0:
                out[t["id"]] = _Return(tuple(parts), round(rest * kept, 2))
                continue
        elif c is None and t.get("override_source") != "user":
            # Never matched by a guess, only asked about; the person's own
            # category on the row is their answer
            same = _latest(index.get(exact), d) if exact else None
            if same is None or not same.loan or room(same) <= 0:
                same = top("loan", account, d, whole)
                if same is not None and not _may_be_lender(t, same):
                    same = None
            if same is not None:
                out[t["id"]] = _Return(unfiled=True)
            continue
        if parts:
            out[t["id"]] = _Return(tuple(parts))
    return out


def _may_be_lender(t: dict, paid: _Cost) -> bool:
    """Whether a refund equal to a loan payment on its account looks like
    the lender's or the bank's own row: filed as a bank fee, or one name
    begins with the other. A client's payment of that amount does not."""
    if (t.get("category") or "").upper() == "BANK_FEES":
        return True
    a, b = ((x or "").casefold().split() for x in (t.get("payee"), paid.payee))
    n = min(len(a), len(b))
    return n > 0 and a[:n] == b[:n]


def cost_amount(t: dict, returned: float | None = None) -> float:
    """THE rule for how much of a row counts as a cost
    (specs/business-books.md, "A loan payment: only the interest is a
    cost"). A cost counts its net amount, or no more than the interest the
    person stated for it. A refund reverses its net amount; one that
    returns loan payments reverses `returned`: its share of what they
    counted, and in full what matched none (_match_returns)."""
    net = _net(t)
    if (t["amount"] or 0) < 0:
        # + 0.0: a payment that was all principal reverses 0, never -0.00
        return net if returned is None else -returned + 0.0
    stated = t.get("interest_amount")
    return net if stated is None else min(float(stated), net)


def _counted(t: dict) -> float:
    """A cost or refund row's `cost_amount` as entity_transactions set it;
    decided here for a row built without it (a caller-supplied list)."""
    c = t.get("cost_amount")
    return cost_amount(t) if c is None else c


def _count_costs(rows: list[dict]) -> None:
    """Set what each row of money out counts as a cost: `cost_amount`, and
    for a loan payment whether its split is unknown (`includes_principal`)
    or how much of it was principal. Before _cost_index, which reads them;
    a refund's own share is set after it (entity_transactions)."""
    for t in rows:
        cost, loan = _is_cost(t), is_loan_payment(t)
        stated = t.get("interest_amount") is not None
        t["cost_amount"] = cost_amount(t) if cost else None
        t["loan_payment"] = loan
        t["includes_principal"] = (
            loan and not stated and t["cost_amount"] > 0
            and t["sched_c_line"] != _LEASE_LINE)
        t["principal_amount"] = (round(_net(t) - t["cost_amount"], 2)
                                 if loan and stated else None)
        t["returned_payments"] = t["unmatched_return"] = None
        t["unfiled_return"] = False


def _count_refund(t: dict, returns: dict) -> None:
    """The same for a refund, from what _match_returns found for it
    (`returns`): the payments it gives back, each with the cost it
    reverses, and what matched none."""
    r = returns.get(t["id"]) or _Return()
    t["unfiled_return"] = r.unfiled
    if not (r.parts or r.unmatched):
        t["cost_amount"] = cost_amount(t)
        return
    t["cost_amount"] = cost_amount(
        t, round(sum(cost for _, _, cost in r.parts) + r.unmatched, 2))
    t["returned_payments"] = [
        {"txn_id": c.id, "amount": used, "cost_amount": -cost + 0.0}
        for c, used, cost in r.parts] or None
    if r.unmatched and t["sched_c_line"] != _LEASE_LINE:
        t["unmatched_return"] = r.unmatched
    if any(c.stated for c, _, _ in r.parts):
        t["principal_amount"] = -round(sum(
            used - cost for c, used, cost in r.parts if c.stated), 2) + 0.0


_CAPITALIZED = ("organizational", "startup_195")


def _refund_bucket(t: dict, start, index: dict, cutoff=None) -> str:
    """The bucket a refund nets against: the user's own class for the row
    first, else the bucket of the cost it reverses, else the date rule.

    `cutoff` is the last day of the year the §195/§248 deduction is taken
    (_deduction_year_end). A refund of a capitalized cost that arrives
    after it cannot reach back into that allowance — the earlier year's
    deduction is already on a filed return — so it is a recovery in its
    own year and counts as operating (a negative operating expense)."""
    if t["bucket"]:
        return t["bucket"]
    cost = _reversed_cost(t, index)
    if cost is not None:
        d = _row_date(t)
        # only a cost that was inside the deduction year has a filed
        # deduction to protect; a capitalized cost dated after the cutoff
        # still nets against its own bucket
        if (cost[2] in _CAPITALIZED and cutoff is not None
                and d is not None and d > cutoff and cost[0] <= cutoff):
            return "operating"
        return cost[2]
    return default_bucket(start, _row_date(t))


def _last_capitalized(rows, start) -> dt.date | None:
    """The date of the latest organizational or start-up cost (money out,
    by the same bucket rule every reader uses)."""
    last = None
    for t in rows:
        if not _is_cost(t):
            continue
        if _is_loan_row(t) and _counted(t) == 0:
            continue        # all principal: no cost, so nothing to date
        d = _row_date(t)
        if d and (t["bucket"] or default_bucket(start, d)) in _CAPITALIZED \
                and (last is None or d > last):
            last = d
    return last


def _deduction_year_end(start, rows) -> dt.date | None:
    """The last day of the tax year the §195/§248 deduction is taken (the
    year the business begins); None when there is no such year. `rows`
    is the entity's whole history."""
    begins = business_begins(start, {"last": _last_capitalized(rows, start)})
    return dt.date(begins.year, 12, 31) if begins else None


def _entity_start(conn, entity_id: str):
    ent = conn.execute(
        "SELECT business_start_date FROM business_entity WHERE id = %s",
        (entity_id,)).fetchone()
    return ent["business_start_date"] if ent else None


# Which business rows still need a Schedule C decision (alias `c` is the
# row's business_txn_class). No class at all, OR an operating class with no
# line: the Books tab writes a bucket alone, and a row given only a bucket
# is no nearer a line than one given nothing — if leaving the queue took
# only a class row, a bucket change would remove the row from the one
# control that sets a line, and the P&L would file it under its raw ledger
# category for good. A row bucketed as organizational or start-up leaves
# the queue: those costs are capitalized, not filed on a Part II line.
_NEEDS_LINE = ("(c.txn_id IS NULL OR (c.sched_c_line IS NULL "
               "AND c.bucket = 'operating'))")


# A business cost that still needs its Schedule C decision: what the
# Overview counts (`unclassified_count`) and what each row says it is
# (`undecided` on entity_transactions), one predicate so the two agree.
# Needs `t` (transactions) and `c` (business_txn_class, left-joined).
_UNDECIDED = f"(t.amount > 0 AND {_NEEDS_LINE}{_NOT_FLOW})"


# The one P&L key for an operating cost that has no Schedule C line yet: a
# raw ledger category is never printed as if it were a line.
UNLINED = "Uncategorized — needs a line"


def unclassified_count(conn, entity_id: str) -> int:
    """How many business transactions still need a Schedule C decision.

    Separate from `suggest_lines` because that one is CAPPED — it returns at
    most `limit` rows to keep the review queue workable, and a tile that
    counted that list would stall at the cap while the user worked through a
    longer backlog. A count is not a page of results.
    """
    return conn.execute(
        f"""SELECT COUNT(*) AS n
              FROM transactions t
              LEFT JOIN business_txn_class c ON c.txn_id = t.id
             WHERE {_BIZ_TXN} AND t.removed = 0 AND {_UNDECIDED}""",
        {"eid": entity_id}).fetchone()["n"]


def suggest_lines(conn, entity_id: str, *, limit: int = 200) -> list[dict]:
    """Propose a Schedule C line for each business transaction that still
    needs one (_NEEDS_LINE).

    SUGGEST, never apply. The personal side auto-applies a learned merchant
    category because a wrong one is cosmetic; a wrong Schedule C line is a
    wrong number on a filed return, so this returns proposals for a human to
    confirm. Two sources, and the caller is told which —
    never the bank's category (specs/business-books.md → Suggested lines):

      "merchant"  — this entity has classified the same canonical merchant
                    before. Strong: it is the user's own prior decision. A
                    saved line equal to the retired category guess for its
                    row does not count (_RETIRED_CATEGORY_GUESS).
      "kind"      — the vendor's business kind (business_kinds.kind_for):
                    its merchant category code, else words in its name or
                    website. `kind_label` names the kind.

    Merchant history is scoped to THIS entity on purpose. Two businesses can
    legitimately book the same vendor to different lines, and a personal
    correction must never reach business classification at all.
    """
    ent = conn.execute(
        "SELECT business_start_date FROM business_entity WHERE id = %s",
        (entity_id,)).fetchone()
    start = ent["business_start_date"] if ent else None
    rows = conn.execute(
        f"""SELECT t.id, t.date, t.amount,
                   {_md.DISPLAY_MERCHANT} AS payee,
                   COALESCE(t.category_override, t.category_primary, '') AS cat,
                   COALESCE(NULLIF(t.mcc, ''), mm.mcc) AS mcc,
                   mm.website AS website,
                   c.bucket AS bucket
              FROM transactions t
              {_md.MC_JOIN}
              LEFT JOIN business_txn_class c ON c.txn_id = t.id
             WHERE {_BIZ_TXN} AND t.removed = 0 AND t.amount > 0
               AND {_NEEDS_LINE}{_NOT_FLOW}
             ORDER BY t.date DESC LIMIT {int(limit)}""",
        {"eid": entity_id}).fetchall()
    if not rows:
        return []

    # what this entity has already decided, by canonical merchant
    learned: dict[str, str] = {}
    for r in conn.execute(
            f"""SELECT {_md.DISPLAY_MERCHANT} AS payee,
                       c.sched_c_line AS line,
                       UPPER(COALESCE(t.category_override,
                                      t.category_primary, '')) AS cat,
                       COUNT(*) AS n
                  FROM business_txn_class c
                  JOIN transactions t ON t.id = c.txn_id
                  {_md.MC_JOIN}
                 WHERE {_BIZ_TXN} AND c.sched_c_line IS NOT NULL
                 GROUP BY 1, 2, 3 ORDER BY 4 DESC""",
            {"eid": entity_id}).fetchall():
        # a saved line that is exactly what the bank-category guess
        # offered is most likely that guess accepted, not a choice
        if _RETIRED_CATEGORY_GUESS.get(r["cat"]) == r["line"]:
            continue
        learned.setdefault(r["payee"], r["line"])   # most-used wins

    from .business_kinds import kind_for
    out = []
    for r in rows:
        payee = r["payee"] or ""
        line = learned.get(payee)
        source = "merchant" if line else None
        label = None
        if not line:
            kind = kind_for(payee, website=r["website"], mcc=r["mcc"])
            if kind:
                label, line = kind
                source = "kind"
        out.append({
            "txn_id": r["id"], "date": r["date"], "amount": float(r["amount"]),
            "payee": payee, "category": r["cat"],
            "suggested_line": line, "source": source, "kind_label": label,
            # the bucket is NOT a guess — it falls out of the entity's start
            # date (costs before it are pre-operating). Returned so a confirm
            # is one action: classify() requires a bucket, and asking the user
            # to restate a date-derived fact would be busywork.
            # A row whose bucket was already set on the Books tab keeps it:
            # confirming its line must not reset that decision.
            "suggested_bucket": (r["bucket"]
                                 or default_bucket(start, r["date"])),
        })
    return out


def txn_belongs_to_entity(conn, entity_id: str, txn_id: str) -> bool:
    """Whether this transaction is this entity's to classify.

    business_txn_class is keyed by (tenant, txn_id) alone, so without this
    check one entity's classify endpoint could write — and, the write being
    an upsert, REWRITE — another entity's rows, including those of an
    archived (read-only) entity whose own endpoint refuses the write.
    Same scoping idea as equity.delete_movement ("scope by entity too, not
    just tenant via RLS"), and ownership is _BIZ_TXN's own notion: the
    per-row override first, else the account's assignment."""
    # only a row still on the ledger: a class written on a retired row
    # (a pending hold that has posted) lands where no P&L reads it
    return conn.execute(
        f"SELECT 1 FROM transactions t WHERE t.id = %(tid)s "
        f"AND t.removed = 0 AND {_BIZ_TXN}",
        {"eid": entity_id, "tid": txn_id}).fetchone() is not None


# Default for classify()'s `sched_c_line`: the caller did not mention the
# line at all. Distinct from None, which is an explicit "clear the line".
KEEP = object()


def classify(conn, txn_id: str, bucket: str, *, sched_c_line=KEEP,
             note=None, interest_amount=KEEP) -> None:
    """Upsert a business transaction's class.

    `sched_c_line` left at KEEP keeps whatever line is stored (the Books
    tab's bucket dropdown changes the bucket alone, and must not demote a
    confirmed row back to Unclassified on the P&L). A string sets or changes
    the line; None clears it — a line saved by mistake has to be removable,
    and only a caller that names the line can remove it. `interest_amount`
    follows the same rule: left at KEEP it stays, None forgets it."""
    if bucket not in BUCKETS:
        raise ValueError(f"bucket must be one of {BUCKETS}")
    # closed taxonomy: Schedule C Part II is a printed list of lines, so an
    # invented one cannot be reported and must not be stored
    keep_line = sched_c_line is KEEP
    if not keep_line and sched_c_line is not None \
            and sched_c_line not in SCHED_C_LINES:
        raise ValueError(f"sched_c_line must be one of {SCHED_C_LINES}")
    keep_interest = interest_amount is KEEP
    # `note` stays COALESCE: no client clears a note through this door
    conn.execute(
        """INSERT INTO business_txn_class
             (txn_id, bucket, sched_c_line, note, interest_amount)
           VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (tenant_id, txn_id) DO UPDATE SET
             bucket = EXCLUDED.bucket,
             sched_c_line = CASE WHEN %s THEN business_txn_class.sched_c_line
                                 ELSE EXCLUDED.sched_c_line END,
             note = COALESCE(EXCLUDED.note, business_txn_class.note),
             interest_amount = CASE WHEN %s
                                    THEN business_txn_class.interest_amount
                                    ELSE EXCLUDED.interest_amount END,
             updated_at = now()""",
        (txn_id, bucket, None if keep_line else sched_c_line, note,
         None if keep_interest else interest_amount, keep_line,
         keep_interest))


def check_interest(conn, entity_id: str, txn_id: str, interest: float) -> None:
    """Refuse (ValueError, in the person's words) an interest amount this
    row cannot take. Read under the row's lock by the door that writes it:
    the amount of a pending payment can change while the form is open."""
    got = _select_rows(conn, entity_id, None, only=txn_id)
    if not got or not is_loan_payment(got[0]):
        raise ValueError("Only a loan payment has interest to enter.")
    if not 0 <= interest <= got[0]["amount"]:
        raise ValueError("The interest must be between $0 and the payment's "
                         f"{_dollars(got[0]['amount'])}.")


# The row's amount net of partial reimbursement links, keeping the ledger
# sign: a charge counts only what was not paid back (reporting.NET_AMOUNT)
# and a deposit only the part no charge claimed (reporting.INCOME_NET). The
# books must net both sides the way the personal readers do — gross on
# both overstates Schedule C receipts and expenses by the repaid amount,
# and once links use up the whole deposit (it turns TRANSFER_IN and leaves
# revenue) a gross expense would understate net profit. `amount` stays
# gross beside it, because the ledger shows what the bank recorded.
_NET_SIGNED = reporting.NET_SIGNED


def _dollars(v: float) -> str:
    return f"${v:,.2f}"


def _net(t: dict) -> float:
    """A worksheet row's netted amount; falls back to the gross for a row
    built without it (a caller-supplied list)."""
    n = t.get("net_amount")
    return t["amount"] if n is None else n


def entity_transactions(conn, entity_id: str, year: int | None = None) -> list[dict]:
    """Every business transaction (expense or revenue) with its bucket — the
    classification worksheet + P&L input.

    `bucket` is the user's class (None when unclassified);
    `effective_bucket` is the one the P&L counts the row in — the class,
    else the start-date default for a cost, else (a refund) the bucket of
    the cost it reverses — "operating" for a refund of an organizational
    or start-up cost that arrives after the year the deduction is taken,
    a recovery in its own year; None for money in that is not a refund
    and for an owner's tax payment (_is_owner_tax). A client
    that totals a period from these rows reads `effective_bucket` rather
    than re-deriving it, so it cannot re-bucket a refund by its date.

    `cost_amount` is how much of a cost or refund row the P&L counts, set
    here once for every reader (cost_amount); None on any other row."""
    rows = _select_rows(conn, entity_id, year)
    _count_costs(rows)
    start = _entity_start(conn, entity_id)
    refunds = [r for r in rows if r["amount"] < 0
               and _inflow_role(r) == "refund"]
    index: dict = {}
    returns: dict = {}
    cutoff = None
    history = rows if year is None else None
    if refunds:
        # a year's refund may reverse last year's cost: search the whole
        # history, read only when there is a refund. One with its own
        # bucket needs it too: how much it reverses depends on the payment
        # it returns.
        if history is None:
            history = _select_rows(conn, entity_id, None)
            _count_costs(history)
        index = _cost_index(history, start)
        returns = _match_returns(history, index)
        cutoff = _deduction_year_end(start, history)
    refund_ids = {r["id"] for r in refunds}
    for r in rows:
        if r["id"] in refund_ids:
            _count_refund(r, returns)       # first: which cost it reverses
            r["effective_bucket"] = _refund_bucket(r, start, index, cutoff)
        elif r["amount"] > 0 and not _is_owner_tax(r):
            r["effective_bucket"] = r["bucket"] or default_bucket(
                start, _row_date(r))
        else:
            r["effective_bucket"] = None
    row_roles(rows)
    if year is not None and _pairs_across_years(rows):
        # the leg in the other year decides the role and nothing else: it
        # is read here and never joins `rows`
        if history is None:
            history = _select_rows(conn, entity_id, None)
        roles = {t["id"]: t["role"] for t in row_roles(history)}
        for r in rows:
            r["role"] = roles.get(r["id"], r["role"])
    _read_owner_cover(conn, entity_id, rows, year)
    _count_lines(rows, index)
    for r in rows:
        # money that moved is in no bucket, whatever its sign
        if r["role"] not in ("cost", "refund"):
            r["effective_bucket"] = None
        r["ledger_line"] = ledger_line(r)
        del r["override_source"]        # read above, no client's concern
    return rows


# ---- loan payments whose split is unknown --------------------------------

def principal_unknown(rows: list[dict], buckets=BUCKETS) -> dict | None:
    """The loan payments counted whole, principal included, in a figure
    that sums `rows` (entity_transactions') in `buckets`: {amount (in
    operating expenses), count, capitalized_amount (in organizational and
    start-up costs), unmatched_returns, unfiled_returns}, or None when
    there is nothing to say.

    Net of what came back, but only where the payment itself is in the
    figure: a return of last year's payment takes nothing off what this
    year's payments put in. `unmatched_returns` is what came off for
    returned payments with no payment in the books to match, and
    `unfiled_returns` for refunds that may be one, not filed so."""
    def capitalized(t):
        return t["effective_bucket"] in _CAPITALIZED
    rows = [t for t in rows if t.get("effective_bucket") in buckets]
    held = {t["id"]: [capitalized(t), t["cost_amount"]]
            for t in rows if t.get("includes_principal")}
    unmatched = unfiled = 0.0
    for t in rows:
        unmatched += t.get("unmatched_return") or 0.0
        if t.get("unfiled_return"):
            unfiled -= t["cost_amount"]
        for part in t.get("returned_payments") or ():
            paid = held.get(part["txn_id"])
            if paid and paid[0] == capitalized(t):
                paid[1] = round(paid[1] + part["cost_amount"], 2)
    kept = [p for p in held.values() if p[1] > 0]
    return merge_principal([{
        "amount": sum(a for cap, a in kept if not cap), "count": len(kept),
        "capitalized_amount": sum(a for cap, a in kept if cap),
        "unmatched_returns": unmatched, "unfiled_returns": unfiled}])


def merge_principal(parts) -> dict | None:
    """Several figures' principal_unknown as one, or None when there is
    nothing to say of any."""
    out = {"amount": 0.0, "count": 0, "capitalized_amount": 0.0,
           "unmatched_returns": 0.0, "unfiled_returns": 0.0}
    for p in parts:
        for k in out:
            out[k] += p[k] if p else 0
    for k in out:
        if k != "count":
            out[k] = round(out[k], 2)
    return out if any(out.values()) else None


def principal_note(unknown: dict | None, *, where: str = "",
                   capital: bool = False) -> str | None:
    """The sentence every surface prints beside a figure that counts loan
    payments whole (`unknown`: principal_unknown), or None. `where` says
    which of it to look for elsewhere (the estimate's other year or
    business); `capital` words it for a balance that contains the profit."""
    if not unknown:
        return None
    out = []
    if unknown["amount"]:
        paid = _dollars(unknown["amount"])
        out.append(f"Net income counts {paid} of loan payments as costs, "
                   "principal included." if capital else
                   f"Includes {paid} of loan payments, principal included.")
    if unknown["capitalized_amount"]:
        out.append("Organizational and start-up costs include "
                   f"{_dollars(unknown['capitalized_amount'])} of loan "
                   "payments, principal included.")
    if out:
        if where:
            out.append(where)
        out.append("Only the interest is deductible: enter each payment's "
                   "interest under Books.")
    if unknown["unmatched_returns"]:
        out.append(f"{_dollars(unknown['unmatched_returns'])} of returned "
                   "loan payments matched no payment in the books. Costs "
                   "are lower, and profit higher, by that amount.")
    if unknown["unfiled_returns"]:
        out.append(f"{_dollars(unknown['unfiled_returns'])} that came back "
                   "equals a loan payment but is not filed as one, so "
                   "costs are lower, and profit higher, by all of it. If "
                   "it is that payment coming back, change its category "
                   "to Loan Payments.")
    return " ".join(out)


def capital_principal_note(conn, entity_id: str, through_year: int, rows,
                           lifetime) -> str | None:
    """principal_note for the capital account, whose net income
    (net_income_through, the same arguments) counts these payments: the
    operating ones, and the capitalized ones once any of the start-up
    allowance has been deducted."""
    unknown = principal_unknown(rows)
    if (unknown and unknown["capitalized_amount"]
            and capitalized_deducted_through(conn, entity_id, through_year,
                                             rows, lifetime) <= 0):
        unknown = principal_unknown(rows, ("operating",))
    return principal_note(unknown, capital=True)


def known_principal(rows: list[dict]) -> float:
    """The principal the books know was paid: money out that is no cost,
    net of payments that came back."""
    return round(sum(t.get("principal_amount") or 0.0 for t in rows), 2)


# ---- what each row is -----------------------------------------------------
# One rule for every reader (specs/business-books.md → What a row is): the
# Books list shows the costs, Owner equity offers the owner transfers, and
# the ledgers in the CSV and the year-end package print each row's role.
ROLES = ("cost", "revenue", "refund", "owner_in", "owner_out", "owner_side",
         "internal", "card_payment", "owner_tax", "loan_in")

# How close in time the two legs of a move between the business's own
# accounts post: a same-bank transfer lands the same day, an ACH a few
# business days later.
_PAIR_DAYS = 5


def _is_transfer(t: dict) -> bool:
    cat = (t.get("category") or "").upper()
    if (t["amount"] or 0) > 0:
        return cat in ("TRANSFER_OUT", "TRANSFER_IN")
    return "TRANSFER" in cat or (
        "TRANSFER" in (t.get("cat_original") or "").upper()
        and cat != "INCOME")


def _role(t: dict) -> str:
    if (t.get("cat_detailed") or "") == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT":
        return "card_payment"
    if _is_owner_tax(t):
        return "owner_tax"
    if (t["amount"] or 0) < 0:
        inflow = _inflow_role(t)
        if inflow != "skip":
            return inflow
        if _is_loan_in(t):
            return "loan_in"
    elif not _is_transfer(t):
        return "cost"
    # money moved, not spent or earned: whose side of the move is it?
    if t.get("paid_personally"):
        return "owner_side"
    return "owner_in" if (t["amount"] or 0) < 0 else "owner_out"


# How far apart a contribution or draw recorded by hand may be dated from
# the transfer it records: entered on the day it was sent, or the day it
# posted, which for an ACH is a few business days later.
OWNER_COVER_DAYS = 5
# which recorded kinds are the record of money in, and of money out
_COVER_KINDS = {"owner_in": ("contribution",),
                "owner_out": ("draw", "distribution")}


def cover_owner_transfers(rows: list[dict], movements: list[dict],
                          settled=frozenset(),
                          confirmed=frozenset()) -> list[dict]:
    """THE rule for which owner transfer a movement recorded by hand is
    taken to be (specs/business-books.md, "A contribution recorded by
    hand and the transfer it may be"). `rows` are one business's rows
    with `role` set (row_roles), its whole history; `movements` that
    business's movements with no transaction linked that may pair
    ({id, kind, amount, date, stopped_at, cover_lost_at}); `settled` the
    transfers no one is asked
    about (a movement of another business sits on them); `confirmed` the
    linked movements the person already answered are their transfer's
    record. A movement pairs
    with an owner transfer of its kind's direction, the same amount to
    the cent, dated within OWNER_COVER_DAYS.

    Four rounds, each one-to-one and closest in date first (then the
    earlier movement, then the earlier transfer, so the order rows are
    read in never changes the answer). The movements that count on their
    own go first: against the OPEN transfers (no movement linked), then
    the ones left over against the RECORDED ones (linked to a movement
    of a kind that records that direction). Only then the STOPPED
    movements (`stopped_at`: their withdrawn transfer left the ledger),
    against the transfers still unpaired, open and then recorded. A
    movement whose transfer was deleted (`cover_lost_at`: it was taken to
    be an open transfer a delete removed) pairs only with an open one —
    that transfer coming back — never as a repeat of a recorded one, so a
    delete never leaves another transfer's record out. A hand
    record that is the record of an open transfer is never drawn to a
    recorded one beside it; and a stopped record, which counts nothing
    until the person answers, never takes a transfer from a record that
    counts — beside a live record of the same money it stays stopped and
    the money counts once. Every pair is a question for the person,
    never a decision.

    Sets on every owner transfer `owner_covered` (an open transfer: the
    {kind, date, amount, movement_id} of the movement taken to be its
    record, else None) and `owner_repeated` (a recorded transfer: the
    {movement_id, recorded_id, confirmed} of the movement that repeats
    it, of the one linked to it, and whether that link is a confirmed
    answer, else None); writes nothing."""
    open_, recorded = [], []
    for t in rows:
        if t.get("role") in _COVER_KINDS:
            t["owner_covered"] = None
            t["owner_repeated"] = None
            if t["id"] in settled:
                continue
            rec = t.get("owner_recorded")
            if not rec:
                open_.append(t)
            elif rec in _COVER_KINDS[t["role"]] and t.get("owner_recorded_id"):
                recorded.append(t)
    used_m: set[int] = set()
    used_t: set[str] = set()
    for stopped, pool in ((False, open_), (False, recorded),
                          (True, open_), (True, recorded)):
        by_cents: dict[int, list[dict]] = {}
        for t in pool:
            if t["id"] not in used_t:
                by_cents.setdefault(round(abs(t["amount"]) * 100),
                                    []).append(t)
        pairs = []
        for n, m in enumerate(movements):
            if n in used_m or (m.get("stopped_at") is not None) != stopped:
                continue
            if pool is recorded and m.get("cover_lost_at") is not None:
                # its transfer was deleted: it waits for that one
                continue
            md = m["date"]
            for t in by_cents.get(round(abs(float(m["amount"])) * 100), ()):
                td = _row_date(t)
                if (td is None or m["kind"] not in _COVER_KINDS[t["role"]]
                        or abs((td - md).days) > OWNER_COVER_DAYS):
                    continue
                pairs.append((abs((td - md).days), md, n, td, t["id"], t))
        for _gap, md, n, _td, tid, t in sorted(pairs, key=lambda p: p[:5]):
            if n in used_m or tid in used_t:
                continue
            used_m.add(n)
            used_t.add(tid)
            m = movements[n]
            if t.get("owner_recorded"):
                rid = str(t["owner_recorded_id"])
                t["owner_repeated"] = {
                    "movement_id": str(m["id"]), "recorded_id": rid,
                    "confirmed": rid in confirmed}
            else:
                t["owner_covered"] = {
                    "kind": m["kind"], "date": md.isoformat(),
                    "amount": round(abs(float(m["amount"])), 2),
                    "movement_id": str(m["id"])}
    return rows


def pairable_movements(conn, entity_id: str) -> list[dict]:
    """The business's movements that may be taken for an owner transfer
    (cover_owner_transfers): a contribution, draw or distribution with no
    transaction linked, that the person has not answered about, and that
    is not the record of a cost paid personally whose charge is gone
    (that records the cost, never a transfer). A stopped one is among
    them, with its `stopped_at`: it pairs after the others; and one whose
    transfer was deleted, with its `cover_lost_at`: it pairs only with an
    open transfer."""
    from .equity import FRONTED_NOTES
    return [{"id": str(m["id"]), "kind": m["kind"],
             "amount": float(m["amount"]), "date": m["date"],
             "stopped_at": m["stopped_at"],
             "cover_lost_at": m["cover_lost_at"]}
            for m in conn.execute(
        """SELECT id, kind, amount, date, stopped_at, cover_lost_at
             FROM equity_movement
            WHERE entity_id = %s AND txn_id IS NULL AND NOT stands_alone
              AND kind IN ('contribution', 'draw', 'distribution')
              AND note IS DISTINCT FROM %s
            ORDER BY date, created_at, id""",
        (entity_id, FRONTED_NOTES["contribution"])).fetchall()]


def settled_transfers(conn, entity_id: str, txn_ids: list[str]
                      ) -> tuple[set, set]:
    """For `txn_ids`: (the transfers no pair is ever offered on — one a
    movement of ANOTHER business sits on, where linking this business's
    record could only clash —, the ids of this business's linked
    movements the person confirmed by "Same money", `stands_alone` on a
    linked movement). A confirmed record is never moved or left out; a
    hand record of the same money typed later is asked about beside it,
    and is the one left out until answered."""
    if not txn_ids:
        return set(), set()
    settled, confirmed = set(), set()
    for r in conn.execute(
            """SELECT txn_id, id::text AS id, entity_id <> %s AS other
                 FROM equity_movement
                WHERE txn_id = ANY(%s)
                  AND (entity_id <> %s OR stands_alone)""",
            (entity_id, list(txn_ids), entity_id)).fetchall():
        if r["other"]:
            settled.add(r["txn_id"])
        else:
            confirmed.add(r["id"])
    return settled, confirmed


def transfer_role_now(conn, entity_id: str, txn_id: str) -> str | None:
    """What one row of the business is right now (`_role`, read the way
    entity_transactions reads it), or None when it is no longer one of
    the business's rows. Cheap: the one row."""
    got = _select_rows(conn, entity_id, None, only=txn_id)
    return _role(got[0]) if got else None


def refresh_owner_pairs(conn, entity_id: str, rows: list[dict]) -> None:
    """Re-decide the pairs on `rows` (the business's whole history, read
    earlier) from the movements as they stand now: which movement each
    transfer is linked to, which hand records may pair, which transfers
    are settled. Reads only equity_movement — cheap enough to run under
    the household's pairing lock, where re-reading the history is not."""
    ids = [t["id"] for t in rows if t.get("role") in _COVER_KINDS]
    linked: dict = {}
    if ids:
        for r in conn.execute(
                """SELECT DISTINCT ON (txn_id) txn_id, kind, id::text AS id
                     FROM equity_movement
                    WHERE entity_id = %s AND txn_id = ANY(%s)
                    ORDER BY txn_id, created_at, id""",
                (entity_id, ids)).fetchall():
            linked[r["txn_id"]] = r
    for t in rows:
        if t.get("role") in _COVER_KINDS:
            r = linked.get(t["id"])
            t["owner_recorded"] = r["kind"] if r else None
            t["owner_recorded_id"] = r["id"] if r else None
    cover_owner_transfers(rows, pairable_movements(conn, entity_id),
                          *settled_transfers(conn, entity_id, ids))


def _read_owner_cover(conn, entity_id: str, rows: list[dict],
                      year: int | None) -> None:
    """`cover_owner_transfers` over the business's whole history: a
    year's rows take the pairs the whole history gives them, so a
    transfer on December 31 recorded on January 2 reads the same in both
    years."""
    movements = pairable_movements(conn, entity_id)
    if not movements:
        for t in rows:
            if t.get("role") in _COVER_KINDS:
                t["owner_covered"] = None
                t["owner_repeated"] = None
        return
    whole = rows if year is None else row_roles(
        _select_rows(conn, entity_id, None))
    settled, confirmed = settled_transfers(
        conn, entity_id,
        [t["id"] for t in whole if t.get("role") in _COVER_KINDS])
    cover_owner_transfers(whole, movements, settled, confirmed)
    if year is None:
        return
    got = {t["id"]: t for t in whole}
    for t in rows:
        if t.get("role") in _COVER_KINDS:
            w = got.get(t["id"]) or {}
            t["owner_covered"] = w.get("owner_covered")
            t["owner_repeated"] = w.get("owner_repeated")


def owner_pairing(rows: list[dict]) -> dict:
    """The pairs cover_owner_transfers found, read from the movement's
    side: {movement id: {state, txn_id, date, amount, recorded_kind,
    recorded_id, recorded_confirmed}}. `state` is "covers" (an open
    transfer) or "repeats" (a transfer already recorded by another
    movement, `recorded_id`, whose kind is `recorded_kind`);
    `date` and `amount` are the transfer's. `rows` are the business's
    whole history as entity_transactions returns it."""
    out: dict = {}
    for t in rows:
        if t.get("role") not in _COVER_KINDS:
            continue
        cov, rep = t.get("owner_covered"), t.get("owner_repeated")
        if cov and cov.get("movement_id"):
            out[cov["movement_id"]] = {
                "state": "covers", "txn_id": t["id"], "date": t["date"],
                "amount": round(abs(t["amount"]), 2), "recorded_kind": None,
                "recorded_id": None, "recorded_confirmed": False}
        elif rep:
            out[rep["movement_id"]] = {
                "state": "repeats", "txn_id": t["id"], "date": t["date"],
                "amount": round(abs(t["amount"]), 2),
                "recorded_kind": t.get("owner_recorded"),
                "recorded_id": rep.get("recorded_id"),
                "recorded_confirmed": bool(rep.get("confirmed"))}
    return out


def uncounted_pairs(rows: list[dict]) -> list[tuple[str, str]]:
    """For each transfer recorded by one movement and repeated by one
    recorded by hand, while the pair waits for its answer: (the movement
    "Same money" removes — the linked one, or, when the link is the
    person's confirmed answer, the new hand record —, the hand record).
    The first is the one the capital figures leave out, so that every
    figure — the total, draw or distribution, whose it is, the year it
    falls in — is already what that answer leaves, and a confirmed
    record never stops counting. Not when the hand record is stopped
    (the second is there for the reader to check): a stopped record
    counts nothing, so the transfer's own record goes on counting."""
    out = []
    for t in rows:
        rep = t.get("owner_repeated") if t.get("role") in _COVER_KINDS else None
        if rep:
            out.append((rep["movement_id"] if rep.get("confirmed")
                        else rep["recorded_id"], rep["movement_id"]))
    return out


def uncounted_movements(rows: list[dict]) -> list[str]:
    """The movements uncounted_pairs names as left out while a pair
    waits, whatever the hand record's state."""
    return [left for left, _hand in uncounted_pairs(rows)]


def pairing_questions(rows: list[dict]) -> int:
    """How many pairs wait for the person's answer."""
    return len(owner_pairing(rows))


def row_roles(rows: list[dict]) -> list[dict]:
    """Set `role` on every row (ROLES). A transfer out of one business
    account met by the same amount into another of its accounts within
    _PAIR_DAYS is `internal` on both legs; any other transfer on a business
    account is the owner's money moving in or out, and its leg on a
    personal account is the owner's side of it."""
    for t in rows:
        t["role"] = _role(t)
    # the ins indexed by amount in cents, so each out reads only the legs
    # it could pair with (linear in the rows, where a scan of every in for
    # every out was quadratic). A leg within half a cent may sit in the
    # neighbouring cent, so three keys are read; among the candidates the
    # earliest in `rows` wins, as the full scan's first match did.
    by_cents: dict[int, list[int]] = {}
    ins = [t for t in rows if t["role"] == "owner_in"]
    for n, i in enumerate(ins):
        by_cents.setdefault(round(abs(i["amount"]) * 100), []).append(n)
    for o in rows:
        if o["role"] != "owner_out":
            continue
        od = _row_date(o)
        if not od:
            continue
        cents = round(abs(o["amount"]) * 100)
        best = None
        for k in (cents - 1, cents, cents + 1):
            for n in by_cents.get(k, ()):
                if best is not None and n >= best[1]:
                    break
                i = ins[n]
                if i.get("account_id") == o.get("account_id"):
                    continue
                idate = _row_date(i)
                if (abs(abs(i["amount"]) - abs(o["amount"])) < 0.005
                        and idate and abs((idate - od).days) <= _PAIR_DAYS):
                    best = (k, n)
                    break
        if best is not None:
            k, n = best
            by_cents[k].remove(n)
            o["role"] = ins[n]["role"] = "internal"
    return rows


# What the ledger downloads print in the "Schedule C line" column for a row
# that is not an operating cost (ledger_line).
_ROLE_LINES = {
    "revenue": "Gross receipts",
    "owner_side": ("Owner's personal side of a transfer — not a business "
                   "transaction"),
    "internal": "Transfer between business accounts",
    "card_payment": "Card payment — the charges are the costs",
    "owner_tax": "Owner's income tax — not a business cost",
    "loan_in": "Loan proceeds — borrowed, not income",
}
_RECORDED_LINES = {"contribution": "Owner contribution",
                   "draw": "Owner draw", "distribution": "Owner distribution"}


def _pairs_across_years(rows: list[dict]) -> bool:
    """Whether one year's `rows` (with their roles) may read differently
    beside the years around it: a leg of a transfer within _PAIR_DAYS of
    the year's first or last day can pair with one in the next year, and
    any other pair can change only through such a leg."""
    for t in rows:
        d = _row_date(t)
        if d and t["role"] in ("owner_in", "owner_out", "internal") and (
                (d - dt.date(d.year, 1, 1)).days < _PAIR_DAYS
                or (dt.date(d.year, 12, 31) - d).days < _PAIR_DAYS):
            return True
    return False


def _count_lines(rows: list[dict], index: dict) -> None:
    """Set `counted_line` on every operating cost and refund row: the one
    decision of which Schedule C line it counts on, or UNLINED, read by the
    P&L's lines and by the ledger's (specs/business-books.md, "Schedule C
    lines in the P&L"); None on every other row. Needs `role` and
    `effective_bucket`; `index` is _cost_index's.

    The row's own line first. A refund with none takes the line of the
    cost it reverses — unless the person gave the refund its own bucket —
    else the newest line its merchant's charges of the same year were
    filed under, so a returned purchase takes that line back down instead
    of opening a negative one beside it. A category is never a line,
    whatever it is called."""
    payee_line: dict = {}
    for t in rows:
        if (t["amount"] or 0) > 0 and t["sched_c_line"] and t.get("payee"):
            payee_line.setdefault((t["payee"], (t["date"] or "")[:4]),
                                  t["sched_c_line"])
    for t in rows:
        t["counted_line"] = None
        if t["role"] not in ("cost", "refund") \
                or t["effective_bucket"] != "operating":
            continue
        line = t["sched_c_line"]
        if not line and t["role"] == "refund":
            cost = None if t["bucket"] else _reversed_cost(t, index)
            line = ((cost.line if cost else None) or payee_line.get(
                (t.get("payee"), (t["date"] or "")[:4])))
        t["counted_line"] = line if line in SCHED_C_LINES else UNLINED


def ledger_line(t: dict) -> str:
    """The one word on a ledger row of the P&L CSV and the year-end
    package: the Schedule C line of an operating cost, the capitalized
    bucket of an organizational or start-up cost (never its stored line as
    well, or a preparer deducts it twice), and the role's words for every
    other row. A loan payment counted whole says so. Needs
    entity_transactions' `role`, `effective_bucket` and `counted_line`."""
    line = _ledger_words(t)
    return line + " (includes principal)" if t.get("includes_principal") \
        else line


def _ledger_words(t: dict) -> str:
    role = t.get("role")
    if role in ("cost", "refund"):
        bucket = t.get("effective_bucket")
        if bucket == "organizational":
            return "Organizational cost (§248)"
        if bucket == "startup_195":
            return "Start-up cost (§195)"
        return t.get("counted_line") or UNLINED
    if role in ("owner_in", "owner_out"):
        recorded = _RECORDED_LINES.get(
            t.get("owner_recorded")
            or (t.get("owner_covered") or {}).get("kind") or "")
        if recorded:
            return recorded
        return ("Owner money in — not yet recorded as a contribution"
                if role == "owner_in"
                else "Owner money out — not yet recorded as a draw")
    return _ROLE_LINES.get(role or "", UNLINED)


def personally_paid(rows: list[dict], through: dt.date | None = None) -> float:
    """The business costs paid on a personal card or account that count as
    the owner's contribution (specs/business-books.md → The capital
    account): every cost or refund on an account that is not the
    business's, net of what was paid back, unless the row already carries
    a contribution or a reimbursement recorded by hand. Dated on or before
    `through` when given."""
    total = 0.0
    for t in rows:
        if not t.get("paid_personally") or t.get("role") not in (
                "cost", "refund"):
            continue
        if t.get("owner_recorded") in ("contribution", "reimbursement"):
            continue
        d = _row_date(t)
        if through is not None and (d is None or d > through):
            continue
        total += _net(t)
    return round(total, 2)


def owner_transfers(rows: list[dict]) -> list[dict]:
    """The owner transfers (role owner_in / owner_out) Owner equity lists,
    each with what recording it writes."""
    return [{"txn_id": t["id"], "date": t["date"], "amount": t["amount"],
             "payee": t.get("payee") or "", "role": t["role"],
             "owner_recorded": t.get("owner_recorded"),
             "owner_covered": t.get("owner_covered"),
             "owner_repeated": t.get("owner_repeated"),
             "offer": ("contribution" if t["role"] == "owner_in"
                       else "draw")}
            for t in rows if t.get("role") in ("owner_in", "owner_out")]


def unrecorded_owner_money(rows: list[dict]) -> float:
    """Owner transfers on the business's accounts with no contribution or
    draw recorded — linked, or recorded by hand (`owner_covered`): money
    in less money out (what the capital account is missing that the cash
    already holds)."""
    return round(sum(-t["amount"] for t in rows
                     if t.get("role") in ("owner_in", "owner_out")
                     and not t.get("owner_recorded")
                     and not t.get("owner_covered")), 2)


def _select_rows(conn, entity_id: str, year: int | None,
                 only: str | None = None) -> list[dict]:
    params: dict = {"eid": entity_id}
    yr = ""
    if year:
        yr = " AND EXTRACT(YEAR FROM t.date) = %(yr)s"
        params["yr"] = year
    if only is not None:
        yr += " AND t.id = %(only)s"
        params["only"] = only
    rows = conn.execute(
        f"""SELECT t.id, t.date, t.amount, {_NET_SIGNED} AS net_amount,
                   {_md.DISPLAY_MERCHANT} AS payee, {_md.MERCHANT_LOGO} AS merchant_logo,
                   COALESCE(t.category_override, t.category_primary) AS category,
                   t.category_detailed AS cat_detailed,
                   {reporting.ORIGINAL_CAT} AS cat_original,
                   t.override_source,
                   {reporting.PARTLY_CLAIMED_DEPOSIT} AS partly_claimed,
                   tn.note AS note,
                   c.bucket, c.sched_c_line, c.interest_amount,
                   NOT EXISTS (SELECT 1 FROM accounts pa
                                WHERE pa.id = t.account_id
                                  AND pa.entity_id = %(eid)s)
                       AS paid_personally,
                   orec.kind AS owner_recorded,
                   orec.id AS owner_recorded_id,
                   t.account_id AS account_id,
                   {_UNDECIDED} AS undecided
            FROM transactions t {_md.MC_JOIN}
                 LEFT JOIN business_txn_class c ON c.txn_id = t.id
                 LEFT JOIN transaction_notes tn ON tn.txn_id = t.id
                 LEFT JOIN LATERAL (
                     SELECT m.kind, m.id::text AS id FROM equity_movement m
                      WHERE m.txn_id = t.id AND m.entity_id = %(eid)s
                      ORDER BY m.created_at, m.id LIMIT 1) orec ON true
            WHERE {_BIZ_TXN} AND t.removed = 0{yr}
            ORDER BY t.date DESC, t.amount DESC, t.id""", params).fetchall()
    return [{"id": r["id"], "date": r["date"].isoformat() if r["date"] else None,
             "amount": float(r["amount"] or 0),
             "net_amount": float(r["net_amount"] or 0), "payee": r["payee"],
             "merchant_logo": r["merchant_logo"],
             "category": r["category"], "cat_detailed": r["cat_detailed"],
             "cat_original": r["cat_original"],
             "override_source": r["override_source"], "note": r["note"],
             "partly_claimed": bool(r["partly_claimed"]),
             "bucket": r["bucket"], "sched_c_line": r["sched_c_line"],
             "interest_amount": (None if r["interest_amount"] is None
                                 else float(r["interest_amount"])),
             "paid_personally": bool(r["paid_personally"]),
             "owner_recorded": r["owner_recorded"],
             "owner_recorded_id": r["owner_recorded_id"],
             "account_id": r["account_id"],
             "undecided": bool(r["undecided"])}
            for r in rows]


def startup_deduction(total: float) -> dict:
    """§195/§248: up to $5,000 deductible in year one, phased out dollar-for-
    dollar once total costs exceed $50,000; the remainder amortizes over 180
    months. Informational — not tax advice."""
    total = round(float(total or 0), 2)
    immediate = max(0.0, min(5000.0 - max(0.0, total - 50000.0), total))
    amortizable = round(total - immediate, 2)
    return {"total": total, "immediate": round(immediate, 2),
            "amortizable": amortizable,
            "monthly_amortization": round(amortizable / 180, 2)
            if amortizable else 0.0}


def _lifetime_scan(conn, entity_id: str, rows=None) -> dict:
    """Every year's organizational and start-up cost for this entity, plus
    the date of the latest one. One pass over the entity's rows, applying
    the same bucket rule and refund netting the year-scoped P&L uses.
    `rows` is the entity's all-history list when the caller has it."""
    if rows is None:
        rows = entity_transactions(conn, entity_id, None)
    start = _entity_start(conn, entity_id)
    index = _cost_index(rows, start)
    cutoff = _deduction_year_end(start, rows)
    out = {"organizational": 0.0, "startup_195": 0.0,
           "last": _last_capitalized(rows, start)}
    for t in rows:
        amt = t["amount"]
        if amt is None or amt == 0:
            continue
        if amt < 0:
            # money in touches a capitalized total only as a refund of a
            # cost — by the same rule the year-scoped P&L applies
            if _inflow_role(t) != "refund":
                continue
        elif not _is_cost(t):
            continue
        d = dt.date.fromisoformat(t["date"]) if t["date"] else None
        # SAME bucket rule the year-scoped loop uses — explicit class first,
        # else the default from the business start date; a refund takes
        # the bucket of the cost it reverses — unless it arrives after the
        # deduction year, when it is that year's recovery, not a change to
        # an allowance already claimed
        kind = (_refund_bucket(t, start, index, cutoff) if amt < 0
                else t["bucket"] or default_bucket(start, d))
        if kind in _CAPITALIZED:
            out[kind] += _counted(t)
    out["organizational"] = round(out["organizational"], 2)
    out["startup_195"] = round(out["startup_195"], 2)
    return out


def _lifetime_startup(conn, entity_id: str, kind: str,
                      year: int | None, this_year: float,
                      scan: dict | None = None) -> float:
    """Every year's organizational / start-up cost for this entity, not just
    `year`'s.

    §195 and §248 are a ONE-TIME allowance over the life of the business:
    $5,000 immediate, phased out dollar-for-dollar past $50,000, remainder
    amortized. Applying that rule to a single year's slice hands the
    allowance out again every year the business books pre-opening costs.

    When `year` is None the caller already has the lifetime figure, so this
    is a pass-through.
    """
    if year is None:
        return this_year
    if scan is None:
        scan = _lifetime_scan(conn, entity_id)
    return scan[kind]


def business_begins(start, scan: dict) -> dt.date | None:
    """When the business began, for §195/§248 timing: the entity's start
    date, else (no start date recorded) the month after its latest
    pre-opening cost — the costs are pre-opening by construction."""
    if start:
        return start
    last = scan.get("last")
    if last is None:
        return None
    return (dt.date(last.year + 1, 1, 1) if last.month == 12
            else dt.date(last.year, last.month + 1, 1))


def deduction_for_year(ded: dict, year: int, begins: dt.date | None) -> dict:
    """One tax year's share of a lifetime §195/§248 allowance.

    The immediate part is taken once, in the year the business begins; the
    remainder amortizes over the 180 months starting that month. Any other
    year shows no immediate deduction — repeating the lifetime figure in
    every year that books a pre-opening cost would claim it once per year.
    `total` and `amortizable` stay lifetime figures (they describe the
    allowance); `immediate`, `amortization_this_year` and
    `deductible_this_year` are this year's."""
    out = dict(ded)
    if begins is None:
        out.update(immediate=0.0, amortization_this_year=0.0,
                   deductible_this_year=0.0, begins=None)
        return out
    immediate = ded["immediate"] if year == begins.year else 0.0
    first = begins.year * 12 + begins.month - 1
    last = first + 179
    # Cumulative, in whole cents: the share deducted through each year end
    # is the exact amount for the months elapsed, rounded once, and a
    # year's share is the difference. The 180 months then add up to the
    # amortizable amount exactly, where a monthly figure rounded first and
    # multiplied would deduct more or less than was spent.
    cents = round(float(ded["amortizable"] or 0) * 100)

    def through(month: int) -> int:
        n = max(0, min(180, month - first + 1))
        return (cents * n * 2 + 180) // 360          # half-up, integer only

    amort = (through(min(last, year * 12 + 11))
             - through(min(last, year * 12 - 1))) / 100
    out.update(immediate=round(immediate, 2), amortization_this_year=amort,
               deductible_this_year=round(immediate + amort, 2),
               begins=begins.isoformat())
    return out


def capitalized_deducted_through(conn, entity_id: str, through_year: int,
                                 rows=None, lifetime=None) -> float:
    """The organizational and start-up allowance deducted so far: each
    year's share (deduction_for_year, the same figure the estimated-tax
    calculation takes) summed from the year the business began through
    `through_year`. `rows` is the entity's history up to the as-of date
    (all of it by default); it decides which costs count. `lifetime` is
    the entity's whole history (fetched when a caller passes `rows`
    without it): with no start date recorded, the business begins the
    month after its LATEST pre-opening cost, and that is a fact about the
    whole history. Judged on rows cut at a year end, a later cost would be
    invisible and an earlier year would claim a deduction the year's own
    P&L and estimate never take."""
    if rows is None:
        rows = entity_transactions(conn, entity_id, None)
        lifetime = rows
    start = _entity_start(conn, entity_id)
    scan = _lifetime_scan(conn, entity_id, rows)
    if start is None and lifetime is not rows:
        if lifetime is None:
            lifetime = entity_transactions(conn, entity_id, None)
        begins = business_begins(None, _lifetime_scan(conn, entity_id,
                                                      lifetime))
    else:
        begins = business_begins(start, scan)
    if begins is None:
        return 0.0
    total = 0.0
    for kind in _CAPITALIZED:
        ded = startup_deduction(scan[kind])
        for y in range(begins.year, through_year + 1):
            total += deduction_for_year(ded, y, begins)["deductible_this_year"]
    return round(total, 2)


def net_income_through(conn, entity_id: str, through_year: int,
                       rows=None, lifetime=None) -> float:
    """Cumulative net income for the capital account: net operating income
    less the organizational and start-up costs deducted through
    `through_year`. Operating net income alone leaves those costs out
    entirely (they are capitalized, not operating), so a pre-opening cost
    the owner capitalized would credit capital with the contribution while
    the deduction it funded was never charged against it. `rows` is the
    entity's history up to the as-of date (all of it by default),
    `lifetime` its whole history when the caller already has it (see
    capitalized_deducted_through)."""
    if rows is None:
        rows = entity_transactions(conn, entity_id, None)
        lifetime = rows
    elif lifetime is None:
        lifetime = entity_transactions(conn, entity_id, None)
    # _pnl_core, NOT pnl: pnl attaches the capital summary, which calls this.
    # `rows` decides what is summed, but the refund index and the year the
    # start-up deduction is taken come from the WHOLE history: cut at a
    # year end, a later pre-opening cost would be invisible, the deduction
    # year would land early, and a refund of a capitalized cost would count
    # as an operating recovery that the year's own P&L nets against the
    # start-up total instead.
    operating = float(_pnl_core(conn, entity_id, None, rows,
                                lifetime=lifetime)
                      .get("net_operating") or 0)
    return round(operating - capitalized_deducted_through(
        conn, entity_id, through_year, rows, lifetime), 2)


def pnl(conn, entity_id: str, year: int | None = None, txns=None,
        lifetime=None) -> dict:
    """Full P&L, including the capital block."""
    # The all-history rows are read ONCE and shared: the year's §195/§248
    # scan and the capital account's cumulative net income both need
    # them, and each reading its own copy made one Business page load
    # scan the entity's whole history several times over.
    if year is None:
        if txns is None:
            txns = lifetime or entity_transactions(conn, entity_id, None)
        lifetime = txns
    elif lifetime is None:
        lifetime = entity_transactions(conn, entity_id, None)
    out = _pnl_core(conn, entity_id, year, txns, lifetime=lifetime)
    from . import equity
    out["capital"] = equity.capital_summary(conn, entity_id,
                                            lifetime=lifetime)
    return out


def period_profit(conn, entity_id: str, period: str,
                  lifetime=None) -> dict:
    """Operating profit over the rows dated in `period` ("YYYY-MM" for a
    month), by the P&L's own rules (`_pnl_core`) with the entity's whole
    history as its index, so a refund nets against the cost it reverses
    exactly as it does in the year's figure — the "this month" printed
    under the year's profit (specs/shown-figures.md)."""
    if lifetime is None:
        lifetime = entity_transactions(conn, entity_id, None)
    rows = [t for t in lifetime if (t["date"] or "").startswith(period)]
    p = _pnl_core(conn, entity_id, int(period[:4]), rows, lifetime=lifetime)
    unknown = principal_unknown(rows, ("operating",))
    return {"period": period, "net_operating": p["net_operating"],
            "principal_unknown": unknown,
            "principal_note": principal_note(unknown)}


def entity_cash(conn, entity_id: str) -> dict:
    """The cash in the business: the sum of the entity's bank-account
    balances, a linked backup and a hidden account left out (the shadow
    rule every money sum follows, links.shadow_ids), and how many of its
    accounts count at all — the Business overview's "Cash in the business"
    tile and the tax set-aside's fallback when no reserve is nominated."""
    from . import links
    rows = conn.execute(
        """SELECT a.type, a.balance_current AS bal FROM accounts a
            WHERE a.entity_id = %s AND NOT (a.id = ANY(%s))""",
        (entity_id, links.shadow_ids(conn))).fetchall()
    return {"total": round(sum(float(r["bal"] or 0) for r in rows
                               if r["type"] == "depository"), 2),
            "accounts": len(rows)}


def _pnl_core(conn, entity_id: str, year: int | None = None,
              txns=None, lifetime=None) -> dict:
    """Revenue vs categorized expenses over a period, WITHOUT the capital
    block. Split out because the capital account includes retained
    earnings, so equity.capital_summary needs net income — and calling the
    full pnl() from there would recurse (pnl → capital_summary → pnl).
    Org and start-up costs are broken out separately (they're capitalized,
    not ordinary operating deductions — see startup_deduction). `txns` lets
    a caller (the CSV export) pass an already-fetched list, `lifetime`
    the entity's all-history list for the §195/§248 scan."""
    if txns is None:
        txns = entity_transactions(conn, entity_id, year)
    start = _entity_start(conn, entity_id)
    # The entity's whole history, read once: the §195/§248 scan needs it,
    # and so does a refund whose reversed cost sits in an earlier year.
    if lifetime is None:
        lifetime = (txns if year is None
                    else entity_transactions(conn, entity_id, None))
    index = _cost_index(lifetime, start)
    cutoff = _deduction_year_end(start, lifetime)

    revenue = 0.0
    operating = 0.0
    org_total = 0.0
    startup_total = 0.0
    by_line: dict[str, float] = {}
    vehicle = 0.0          # the operating part that is actual car costs
    for t in txns:
        amt = t["amount"]
        d = dt.date.fromisoformat(t["date"]) if t["date"] else None
        cat = (t["category"] or "").upper()
        # credit-card payments are a double-count (checked on the DETAILED
        # category, like every other spend query) — never revenue or expense
        is_cc_payment = (t.get("cat_detailed") or "") == \
            "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"
        if amt < 0:                                   # money in = revenue
            role = _inflow_role(t)                    # (see _inflow_role)
            if role == "revenue":
                revenue += -_net(t)
            elif role == "refund":
                # a vendor refund reverses an expense (see
                # _REFUND_CATEGORIES); its cost is negative here
                # it nets against the bucket (and line) of the cost it
                # reverses, not the bucket of its own date
                net = _counted(t)
                bucket = _refund_bucket(t, start, index, cutoff)
                if bucket == "organizational":
                    org_total += net
                elif bucket == "startup_195":
                    startup_total += net
                else:
                    operating += net
                    # the line entity_transactions decided, the one the
                    # ledger prints (_count_lines)
                    key = t["counted_line"] or UNLINED
                    by_line[key] = round(by_line.get(key, 0.0) + net, 2)
                    if _is_vehicle_cost(t, _vehicle_line(t)):
                        vehicle += net
            continue
        # expense: bucket = explicit class, else default from start date
        bucket = t["bucket"] or default_bucket(start, d)
        if cat in ("TRANSFER_OUT", "TRANSFER_IN") or is_cc_payment \
                or _is_owner_tax(t):
            continue
        net = _counted(t)
        if bucket == "organizational":
            org_total += net
        elif bucket == "startup_195":
            startup_total += net
        elif net > 0:
            # a charge paid back in full, or a loan payment that was all
            # principal, counts nothing — no empty line
            operating += net
            key = t["counted_line"] or UNLINED
            by_line[key] = round(by_line.get(key, 0.0) + net, 2)
            if _is_vehicle_cost(t, _vehicle_line(t)):
                vehicle += net

    # A refund and the charge it reverses net a line to zero whichever the
    # rows arrive in (newest first, so the refund usually comes first):
    # drop the empty line once every row is in, not only when a refund
    # happens to be the last to touch it.
    by_line = {k: v for k, v in by_line.items() if abs(v) >= 0.005}
    revenue = round(revenue, 2)
    operating = round(operating, 2)
    scan = (_lifetime_scan(conn, entity_id, lifetime)
            if year is not None else None)
    org_ded = startup_deduction(
        _lifetime_startup(conn, entity_id, "organizational",
                          year, org_total, scan))
    su_ded = startup_deduction(
        _lifetime_startup(conn, entity_id, "startup_195",
                          year, startup_total, scan))
    if year is not None:
        begins = business_begins(start, scan)
        org_ded = deduction_for_year(org_ded, year, begins)
        su_ded = deduction_for_year(su_ded, year, begins)
    unknown = principal_unknown(txns)
    return {"year": year, "revenue": revenue,
            "operating_expenses": operating,
            # the loan payments these figures count whole, and the
            # sentence that says so
            "principal_unknown": unknown,
            "principal_note": principal_note(unknown),
            "operating_by_line": by_line,
            "net_operating": round(revenue - operating, 2),
            # the actual vehicle operating costs inside operating_expenses
            # (_is_vehicle_cost): the estimate deducts these OR the
            # standard mileage rate, never both
            "vehicle_expenses": round(max(0.0, vehicle), 2),
            # the owner's tax paid toward this year so far, kept off the
            # expenses above: what a tax set-aside still has to cover is
            # the year's estimate less this
            "estimated_tax_paid": estimated_tax_paid(lifetime, year),
            "organizational": round(org_total, 2),
            "startup_195": round(startup_total, 2),
            # LIFETIME totals, not this year's slice. §195/§248 is a
            # one-time allowance over the life of the business: judged on
            # a single `year`'s transactions, cost spread over several years
            # would claim the immediate allowance once per year and never
            # meet the $50k phase-out. For one year, the immediate part is
            # that year's only if the business began in it
            # (deduction_for_year).
            "organizational_deduction": org_ded,
            "startup_deduction": su_ded}
