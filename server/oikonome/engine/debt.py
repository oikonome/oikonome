"""Debt payoff planner — every card and loan on one schedule.

The cash forecast (forecast.py) answers "does this month's money reach the
next paycheck", and pays each card off in full at its due date to find
out. This module answers the longer question a household with a balance
that does not clear each month actually asks: **when is the last payment,
and what does the order cost?**

The model is the ordinary planner arithmetic, made explicit:

  * Every open debt accrues one month of simple interest on its balance
    (APR / 12), then receives its payment: the minimum, or more where a
    bill linked to the loan pays more (plan_payment).
  * One monthly POOL is on top: the household's chosen extra, plus the
    minimum of every debt already retired (the "rolling" payment that
    makes the plan accelerate). The pool goes to ONE target at a time —
    the next debt in the method's order — and spills over to the next
    target the month the first one clears.
  * **avalanche** orders by APR, highest first (least interest paid);
    **snowball** orders by balance, smallest first (the earliest visible
    win). Ties fall back to the other key. The order is fixed on day one
    from the balances the plan starts with, as the method is usually
    taught; the two schedules are always computed together so the page
    can show what the preference costs.
  * A minimum that does not cover the month's interest lets the balance
    grow; the walk stops at MAX_MONTHS and reports no debt-free date
    rather than searching forever. Such a schedule carries
    `finishes: False`, and its interest total — fifty years of compounding
    on a balance nobody will carry that long — is not a figure to quote.

Where the inputs come from, in order: the aggregator's liabilities pull
(a card's purchase APR and minimum payment, a mortgage's rate and the
principal-and-interest its term implies — see load_debts on escrow — a
student loan's rate), then the household's own overrides saved
with the plan, then an ESTIMATE the page labels as such — for a card the
month's interest plus 1% of the balance (at least $25), the way issuers
compute a minimum, a 5-year amortization for another loan, 30 years for a
mortgage. Every estimate covers the month's interest, so an estimated plan
always finishes; a flat percentage would not, since 2% of the balance
falls short of the month's interest once the APR passes 24%. The estimate
exists so the page is never blank
for a self-hoster whose bank sends no liabilities data; it is shown as an
estimate so it gets corrected, not trusted.

Minimum payments are held constant for the whole walk. A card issuer's
real minimum shrinks with the balance, which stretches the minimums-only
baseline out for decades; holding it flat is the conservative reading of
"keep paying what you pay now", and the comparison the page draws is
against that, not against the issuer's floor.
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
import re

from .forecast import CARD_SCOPE_SQL

METHODS = ("avalanche", "snowball")
MAX_MONTHS = 600          # fifty years: past this the answer is "never"
MAX_EXTRA = 1_000_000.0
MAX_APR = 100.0
MAX_PAYMENT = 10_000_000.0
# the plan document's per-debt map is bounded so a hand-edited settings
# blob cannot carry an unbounded dictionary into every planner request
MAX_OVERRIDES = 200
PLAN_KEY = "debt_plan"

# loan subtypes the estimate amortizes as a mortgage (30y) rather than a
# five-year loan; Plaid's `subtype` for a home loan is "mortgage",
# MX maps its MORTGAGE type onto the same word (sync/mx.py)
_MORTGAGE_SUBTYPES = ("mortgage", "home equity", "home")

# The rate a debt is walked at when neither the issuer nor the household
# has given one, by what kind of debt it is. A plan walked at 0% quotes a
# debt-free date that is too early and no interest at all, which reads as
# good news; a typical rate errs toward a debt that costs more, and the
# page marks it an estimate and asks for the real figure.
TYPICAL_APR = {"card": 22.0, "mortgage": 6.5, "auto": 7.5, "student": 6.5,
               "loan": 10.0}


def typical_apr(kind: str, subtype: str | None) -> float:
    """The typical rate for a debt of this kind (TYPICAL_APR): a loan's
    subtype picks the car or student rate where it names one."""
    if kind == "loan":
        sub = (subtype or "").lower()
        for word in ("auto", "student"):
            if sub.startswith(word):
                return TYPICAL_APR[word]
    return TYPICAL_APR.get(kind, TYPICAL_APR["loan"])


def _typed(v: str) -> float | None:
    """A hand-typed plan figure as a number, or None when it is not one.
    Either separator convention is read the way the CSV importer reads it
    ("1,234.56", "1.234,56", "12,50"): stripping every comma would save a
    decimal-comma "12,50" extra payment as 1250 a month and a "19,99" APR
    as 1999 % — the first passes the range check, with nothing to say so.
    A blank is the caller's to handle."""
    from ..sync.csvimport import parse_money_text
    try:
        return parse_money_text(v)
    except ValueError:
        return None


def _num(v) -> float | None:
    """A finite number, or None. `True` is an int to float() and a
    restored blob can carry "N/A" — neither is a rate or a payment."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: a JSON integer too wide for a double
        return None
    return f if math.isfinite(f) else None


def issuer_apr(raw: dict | None, subtype: str | None) -> float | None:
    """The rate the aggregator reported for this debt, as a percentage.

    A card carries `aprs[]` — purchase / cash / balance-transfer, each
    with the balance it applies to. Purchase is the one a revolving
    balance pays; failing that, the rate with money under it, then the
    highest. A mortgage carries `interest_rate.percentage`, a student loan
    `interest_rate_percentage`; both are also accepted flat, so a hand
    restore that wrote the number at the top level reads the same way.
    Out-of-range values (negative, over 100%) read as absent: they are
    data errors, not rates."""
    if not isinstance(raw, dict):
        return None
    cands: list[float] = []
    aprs = raw.get("aprs")
    if isinstance(aprs, list):
        purchase = None
        with_bal: list[tuple[float, float]] = []
        for a in aprs:
            if not isinstance(a, dict):
                continue
            pct = _num(a.get("apr_percentage"))
            if pct is None:
                continue
            if a.get("apr_type") == "purchase_apr" and purchase is None:
                purchase = pct
            bal = _num(a.get("balance_subject_to_apr")) or 0.0
            with_bal.append((bal, pct))
        if purchase is not None:
            cands.append(purchase)
        elif with_bal:
            with_bal.sort(reverse=True)
            cands.append(with_bal[0][1] if with_bal[0][0] > 0
                         else max(p for _, p in with_bal))
    ir = raw.get("interest_rate")
    if isinstance(ir, dict):
        pct = _num(ir.get("percentage"))
        if pct is not None:
            cands.append(pct)
    for key in ("interest_rate_percentage", "apr", "apr_percentage"):
        pct = _num(raw.get(key))
        if pct is not None:
            cands.append(pct)
    for pct in cands:
        if 0.0 <= pct <= MAX_APR:
            return pct
    return None


def issuer_minimum(raw: dict | None) -> float | None:
    """The monthly payment the aggregator reported: a card's minimum, a
    mortgage's next monthly payment. Zero or negative is "not reported"."""
    if not isinstance(raw, dict):
        return None
    for key in ("minimum_payment_amount", "next_monthly_payment"):
        v = _num(raw.get(key))
        if v is not None and 0.0 < v <= MAX_PAYMENT:
            return v
    return None


# A term is a few words ("30 year"). The stored value can be any text at
# all (a restored archive's), so it is read only when it is short, and a
# number is read only from its first digit: tried from every digit of a
# long run, the pattern takes quadratic time.
_TERM_RE = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*(y|m)", re.I)
_TERM_MAX = 64


def _term_months(raw: dict) -> float | None:
    """The servicer's `loan_term` in months, or None when it sent none
    that reads as a term."""
    text = raw.get("loan_term")
    if not isinstance(text, str) or len(text) > _TERM_MAX:
        return None
    m = _TERM_RE.search(text)
    if m is None:
        return None
    return float(m.group(1)) * (12 if m.group(2).lower() == "y" else 1)


def _iso_date(v) -> dt.date | None:
    if isinstance(v, dt.date):
        return v
    if not isinstance(v, str):
        return None
    try:
        return dt.date.fromisoformat(v.strip()[:10])
    except ValueError:
        return None


def _last_payment(raw: dict | None) -> tuple[int, int] | None:
    """The servicer's last payment as (months from year zero, day of
    month): the maturity date (a student loan's expected payoff date),
    else the origination date plus the loan term, paid on the
    origination's day. Kept in months, never built into a date: an
    origination near the calendar's last year plus the term is past what
    a date can hold, and building one would fail the whole plan on one
    bad row."""
    if not isinstance(raw, dict):
        return None
    end = (_iso_date(raw.get("maturity_date"))
           or _iso_date(raw.get("expected_payoff_date")))
    if end is not None:
        return end.year * 12 + end.month - 1, end.day
    start = _iso_date(raw.get("origination_date"))
    n = _term_months(raw)
    if start is None or n is None or not 0 < n <= MAX_MONTHS:
        return None
    return start.year * 12 + start.month - 1 + int(round(n)), start.day


def _due_through(day: int, today: dt.date) -> bool:
    """Whether a payment falling on `day` of the month is still ahead (or
    is today) — a day past this month's end falls on its last day."""
    return today.day <= min(day, calendar.monthrange(today.year,
                                                     today.month)[1])


def _this_months_payment_due(raw: dict, day: int, today: dt.date) -> bool:
    """Whether this month's payment is still to be made. The servicer's
    own dates decide when it sent them, and its next due date speaks
    first: a due date later this month (or today) is still owed whatever
    was paid earlier in the month (an extra principal payment, a late
    one for last month, half of a biweekly pair), and a due date in a
    later month means this month is done. With no usable due date, a
    payment made this month is in the balance already. Only when it sent
    neither (or nothing that reads as a date) does the schedule's payment
    day decide — and the maturity date's day of the month is often not
    the due day, so it is the fallback, never the first word."""
    month = (today.year, today.month)
    due = _iso_date(raw.get("next_payment_due_date"))
    if due is not None:
        if (due.year, due.month) == month:
            return due >= today
        if due > today:
            return False
    paid = _iso_date(raw.get("last_payment_date"))
    if paid is not None and (paid.year, paid.month) == month \
            and paid <= today:
        return False
    return _due_through(day, today)


def remaining_term_months(raw: dict | None, today: dt.date) -> int | None:
    """Payments left on an amortizing loan, from what the servicer sent.
    The maturity (or payoff) date is the day of the LAST payment, so its
    month counts, and this month's payment counts while it is still owed
    (_this_months_payment_due) — on its due day itself it is still owed.
    None when the servicer sent no term or the last payment has passed —
    the caller then estimates."""
    last = _last_payment(raw)
    if last is None:
        return None
    end, day = last
    left = end - (today.year * 12 + today.month - 1)
    if _this_months_payment_due(raw, day, today):
        left += 1
    return left if 0 < left <= MAX_MONTHS else None


def payment_still_due(raw: dict | None, today: dt.date) -> bool:
    """Whether this month's scheduled payment is still to be made: the
    loan has a dated term that has not ended and the payment is still
    owed by the same predicate remaining_term_months counts with. The
    walk then pays it this month (simulate's `due_now`), so the payments
    counted end on the servicer's date rather than a month past it."""
    last = _last_payment(raw)
    return (last is not None and remaining_term_months(raw, today) is not None
            and _this_months_payment_due(raw, last[1], today))


def _up_to_cent(x: float) -> float:
    """Up to the cent, as a servicer rounds a payment: rounded down, the
    schedule leaves a few dollars for one payment past the term."""
    return math.ceil(x * 100 - 1e-6) / 100


def term_payment(raw: dict | None, balance: float, apr: float,
                 today: dt.date) -> float | None:
    """A non-mortgage loan's monthly payment over the payments its servicer
    says are left, or None when it sent no term — or too short a term to
    plan by. A loan reporting no payment a month or two from its payoff
    date (a student loan in deferment reports $0) is not going to be paid
    off in one or two instalments of half the balance; the caller's
    estimate is the safer minimum there."""
    left = remaining_term_months(raw, today)
    if left is None or left <= TERM_PAYMENT_MIN_MONTHS:
        return None
    return _up_to_cent(amortized_payment(balance, apr, left))


# fewer payments left than this, and a payment worked out from the term is
# most of the balance: no minimum to plan by
TERM_PAYMENT_MIN_MONTHS = 6


def mortgage_principal_and_interest(raw: dict | None, balance: float,
                                    apr: float, today: dt.date) -> float | None:
    """A mortgage's monthly principal and interest from what the servicer
    sent, or None when it sent too little to tell.

    With a maturity (or origination plus term) the balance is amortized
    over the payments left — at 0% (no rate sent) that is balance / months
    left, a lower bound that still ends the loan on its real date. With no
    term but the original principal and a rate, it is the original 30-year
    schedule's payment, which is what a seasoned loan still pays. What it
    never does is amortize TODAY's balance over a fresh 30 years: on a loan
    ten years in that understates the payment by a third and adds ten
    years and tens of thousands in interest to the plan."""
    up = _up_to_cent
    left = remaining_term_months(raw, today)
    if left is not None:
        return up(amortized_payment(balance, apr, left))
    orig = _num(raw.get("origination_principal_amount")) \
        if isinstance(raw, dict) else None
    if orig is not None and orig > 0 and apr > 0:
        return up(amortized_payment(orig, apr, 360))
    return None


def debt_kind(acct_type: str | None, subtype: str | None) -> str:
    if acct_type == "credit":
        return "card"
    sub = (subtype or "").lower()
    if any(sub.startswith(m) for m in _MORTGAGE_SUBTYPES):
        return "mortgage"
    return "loan"


def amortized_payment(balance: float, apr: float, months: int) -> float:
    r = apr / 1200.0
    if months <= 0:
        return balance
    # 1 - (1 + r)^-n through log1p/expm1: for a rate so small that 1 + r
    # rounds to 1 the plain form divides by zero and fails the plan
    denom = -math.expm1(-months * math.log1p(r)) if r > 0 else 0.0
    if denom <= 0:
        return balance / months
    return balance * r / denom


def estimated_minimum(kind: str, balance: float, apr: float) -> float:
    """What a debt with no reported minimum is assumed to be paid each
    month. Labelled an estimate wherever it is shown."""
    if kind == "card":
        # interest plus 1% of the balance, as issuers set it: a flat share
        # of the balance falls below the interest at a high enough rate,
        # and the plan built on it never ends. Never under 2% either: at
        # a rate near 0 the 1% alone would tell a household (and the
        # continuity packet) to pay a third of what a typical card asks
        return min(balance, max(25.0, balance * apr / 1200.0 + 0.01 * balance,
                                0.02 * balance))
    if kind == "mortgage":
        return min(balance, amortized_payment(balance, apr, 360))
    return min(balance, amortized_payment(balance, apr, 60))


# ---- the plan document -----------------------------------------------------

def normalize_plan(body) -> dict:
    """The saved plan in its one shape, or ValueError with a sentence.

    {"method": "avalanche"|"snowball", "extra_monthly": float,
     "debts": {account_id: {"apr": float|None, "min_payment": float|None,
                            "skip": bool}}}
    Blank strings and nulls clear an override; a field the caller omits
    is left absent (the reader treats absent as "no override")."""
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ValueError("the plan must be an object")
    out: dict = {}
    method = body.get("method", "avalanche")
    if method not in METHODS:
        raise ValueError("method must be avalanche or snowball")
    out["method"] = method
    extra = body.get("extra_monthly", 0)
    if isinstance(extra, str):
        extra = _typed(extra) if extra.strip() else 0.0
    ev = _num(extra)
    if ev is None or ev < 0 or ev > MAX_EXTRA:
        raise ValueError("extra monthly payment must be a number from 0 "
                         "to 1,000,000")
    out["extra_monthly"] = round(ev, 2)
    debts = body.get("debts")
    if debts is None:
        debts = {}
    if not isinstance(debts, dict):
        raise ValueError("debts must be an object keyed by account id")
    if len(debts) > MAX_OVERRIDES:
        raise ValueError(f"at most {MAX_OVERRIDES} debts can carry overrides")
    clean: dict = {}
    for aid, ov in debts.items():
        if not isinstance(aid, str) or not aid or len(aid) > 128:
            raise ValueError("account ids must be short strings")
        if ov is None:
            continue
        if not isinstance(ov, dict):
            raise ValueError("each debt override must be an object")
        row: dict = {}
        for key, hi, what in (("apr", MAX_APR, "APR"),
                              ("min_payment", MAX_PAYMENT, "minimum payment")):
            if key not in ov:
                continue
            v = ov[key]
            if isinstance(v, str):
                v = v.replace("%", "").strip()
                if v:
                    v = _typed(v)
                    if v is None:
                        raise ValueError(f"{what} must be a number from 0 "
                                         f"to {hi:g}")
            if v is None or v == "":
                row[key] = None
                continue
            f = _num(v)
            if f is None or f < 0 or f > hi:
                raise ValueError(f"{what} must be a number from 0 to {hi:g}")
            row[key] = round(f, 2)
        if "skip" in ov:
            row["skip"] = bool(ov["skip"])
        if row:
            clean[aid] = row
    out["debts"] = clean
    return out


def plan_settings(cfg: dict) -> dict:
    """The saved plan, read defensively: a settings blob is a document a
    restore writes verbatim, so a malformed value reads as the default
    rather than failing every planner request."""
    try:
        return normalize_plan(cfg.get(PLAN_KEY))
    except ValueError:
        return normalize_plan({})


def _rate_within_payment(kind: str, balance: float, payment: float,
                         apr: float) -> float:
    """A typical rate, lowered until a KNOWN payment retires the debt.

    The typical rate is a guess, the payment is a fact. A mortgage written
    at 3% pays less each month than the interest a 6.5% guess would
    charge, and the walk would then call a loan that is being paid down on
    schedule one that never ends. So where the payment does not retire
    the balance within thirty years at the typical rate, the rate is the
    highest one at which it does. One rule for every kind of debt, cards
    included: a rate that changed with a rule at some payment size would
    jump there, and a cent more of payment would cut the quoted interest
    to nothing. Thirty years is the bound, not the kind's usual term: a
    five-year bound would call any car or student loan with more than five
    years left a 0% loan, which is the good news the typical rate exists
    to stop printing.

    A payment that would not retire the debt in thirty years even at 0%
    is no evidence about the rate at all: the typical rate stands, and
    the walk reports a debt those payments never clear."""
    if balance <= 0 or payment <= 0:
        return apr
    months = 360
    if amortized_payment(balance, apr, months) <= payment:
        return apr
    if amortized_payment(balance, 0.0, months) > payment:
        return apr
    lo, hi = 0.0, apr
    for _ in range(40):
        mid = (lo + hi) / 2
        if amortized_payment(balance, mid, months) <= payment:
            lo = mid
        else:
            hi = mid
    return round(lo, 3)


# ---- the debts -------------------------------------------------------------

def load_debts(conn, cfg: dict, plan: dict | None = None, *,
               today: dt.date | None = None) -> list[dict]:
    """Every card and loan carrying a balance, in the scope every report
    uses (the Accounts page's exclusions, entity and shadow accounts
    dropped), with its rate and minimum resolved: issuer → the saved
    override → an estimate (for a rate, the typical one for that kind of
    debt), each remembered as `apr_source` / `min_source` so the page can
    say which.

    A mortgage is the exception to "the issuer's payment": what a servicer
    reports as the monthly payment carries the escrow (property tax and
    insurance), which never reduces the loan, and walking all of it
    against the balance retires a 30-year loan in about half the time and
    quotes about half the interest. So a mortgage's minimum is its
    principal and interest where the servicer sent enough to derive it
    (mortgage_principal_and_interest), never more than the reported
    payment; with too little to derive it, the reported payment stands —
    an upper bound, where a fresh 30-year amortization of today's balance
    would understate a seasoned loan by years. The reported payment is
    carried as `payment_reported` so the page can show what the servicer
    collects."""
    from . import budget
    today = today or dt.date.today()
    plan = plan if plan is not None else plan_settings(cfg)
    overrides = plan.get("debts") or {}
    excluded = budget.excluded_account_ids(cfg)
    rows = conn.execute(
        f"""SELECT a.id, COALESCE(a.display_name, a.name) AS name,
                  a.type, a.subtype, a.mask,
                  COALESCE(a.balance_current, 0) AS bal,
                  i.institution_name AS institution,
                  l.raw AS lraw
           FROM accounts a
           LEFT JOIN items i ON i.id = a.item_id
           LEFT JOIN liabilities l ON l.account_id = a.id
           WHERE a.type IN ('credit', 'loan')
             AND COALESCE(a.balance_current, 0) > 0.5
             {CARD_SCOPE_SQL}
           ORDER BY a.type, name, a.id
        """, (excluded,)).fetchall()
    out: list[dict] = []
    for r in rows:
        kind = debt_kind(r["type"], r["subtype"])
        bal = round(float(r["bal"]), 2)
        ov = overrides.get(r["id"]) or {}
        raw = r["lraw"] if isinstance(r["lraw"], dict) else None
        got = _resolve(kind, r["subtype"], bal, raw, ov, today)
        # what the plan walks with no override from the household: the
        # figure the page's empty boxes show in their place
        bare = got if not ov else _resolve(kind, r["subtype"], bal, raw,
                                           {}, today)
        out.append({
            "id": r["id"], "name": r["name"], "kind": kind,
            "mask": r["mask"], "institution": r["institution"],
            "balance": bal,
            "apr": got["apr"], "apr_source": got["apr_source"],
            "apr_issuer": got["apr_issuer"],
            "apr_default": bare["apr"],
            "min_payment": got["min_payment"],
            "min_source": got["min_source"],
            "min_issuer": got["min_issuer"],
            "min_default": bare["min_payment"],
            "payment_reported": got["payment_reported"],
            # walked at a typical rate or an estimated minimum: the page
            # labels it so it gets corrected, not trusted
            "estimated": got["apr_source"] == "typical"
                         or got["min_source"] == "estimate",
            "skip": bool(ov.get("skip")),
            "due_now": kind in ("loan", "mortgage")
                       and payment_still_due(raw, today),
        })
    return out


def card_aprs(conn, cfg: dict, cards: list[tuple[str, str | None, float]],
              *, today: dt.date | None = None) -> dict[str, float]:
    """The rate the Debt page walks each of these cards at — issuer, the
    household's override, or the typical rate (`_resolve`) — for cards
    the caller scoped itself (the retirement projection counts a card the
    payoff plan leaves out). `cards` is (account id, subtype, balance)."""
    today = today or dt.date.today()
    overrides = plan_settings(cfg).get("debts") or {}
    ids = [c[0] for c in cards]
    raws = {r["account_id"]: r["raw"] for r in conn.execute(
        "SELECT account_id, raw FROM liabilities WHERE account_id = ANY(%s)",
        (ids,)).fetchall()} if ids else {}
    out = {}
    for aid, sub, bal in cards:
        raw = raws.get(aid)
        out[aid] = _resolve("card", sub, bal,
                            raw if isinstance(raw, dict) else None,
                            overrides.get(aid) or {}, today)["apr"]
    return out


def _resolve(kind: str, subtype: str | None, bal: float, raw: dict | None,
             ov: dict, today: dt.date) -> dict:
    """One debt's rate and minimum: issuer → the household's override `ov`
    → an estimate, each with where it came from (see load_debts)."""
    apr_issuer = issuer_apr(raw, subtype)
    min_issuer = issuer_minimum(raw)
    if ov.get("apr") is not None:
        apr, apr_src = float(ov["apr"]), "you"
    elif apr_issuer is not None:
        apr, apr_src = apr_issuer, "issuer"
    else:
        apr, apr_src = typical_apr(kind, subtype), "typical"
    reported = None
    # what the servicer's own term says the loan pays: a mortgage's
    # principal and interest, another loan's balance amortized over the
    # payments left. Derived whether or not a payment was reported — a
    # loan that sent its maturity but no payment is planned to end on
    # that maturity, not on a fresh 30 or 5 years
    if kind == "mortgage":
        termed = mortgage_principal_and_interest(raw, bal, apr, today)
    elif kind == "loan":
        termed = term_payment(raw, bal, apr, today)
    else:
        termed = None
    if kind == "mortgage" and min_issuer is not None:
        reported = min_issuer
        if termed is not None:
            min_issuer = min(termed, reported)
    if ov.get("min_payment") is not None:
        mp, min_src = float(ov["min_payment"]), "you"
    elif min_issuer is not None:
        mp, min_src = min_issuer, "issuer"
    elif termed is not None:
        mp, min_src = termed, "estimate"
    else:
        mp, min_src = estimated_minimum(kind, bal, apr), "estimate"
    if apr_src == "typical" and min_src != "estimate":
        apr = _rate_within_payment(kind, bal, min(mp, bal), apr)
    return {"apr": round(apr, 3), "apr_source": apr_src,
            "apr_issuer": apr_issuer,
            "min_payment": round(min(mp, bal), 2), "min_source": min_src,
            "min_issuer": min_issuer, "payment_reported": reported}


# ---- what the plan walks (specs/debt-plan.md) -------------------------------

# the window a card's own ledger is read over for "paid in full"
PAID_WINDOW_DAYS = 90

# an interest charge on a card, as the feeds name it
_INTEREST_SQL = (
    "(COALESCE(t.category_detailed, '') = 'BANK_FEES_INTEREST_CHARGE'"
    " OR t.name ILIKE '%%interest charge%%'"
    " OR t.name ~* '^(purchase |cash advance |cash )?interest\\M')")
# a payment INTO a card (a negative row on the card account)
_CARD_PAYMENT_SQL = (
    "(COALESCE(t.category_detailed, '') = 'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT'"
    " OR COALESCE(t.category_override, t.category_primary, '')"
    "    IN ('TRANSFER_IN', 'LOAN_PAYMENTS')"
    " OR t.name ILIKE '%%payment%%')")


def card_ledger(conn, ids: list[str], today: dt.date) -> dict[str, dict]:
    """Per card: the first day of its ledger, whether interest was charged
    in the window, what was paid into it over the window and in how many
    calendar months."""
    if not ids:
        return {}
    since = today - dt.timedelta(days=PAID_WINDOW_DAYS)
    rows = conn.execute(
        f"""SELECT t.account_id AS id, MIN(t.date) AS first,
                  BOOL_OR(t.amount > 0 AND t.date >= %s
                          AND {_INTEREST_SQL}) AS interest,
                  COALESCE(SUM(-t.amount) FILTER (
                      WHERE t.amount < 0 AND t.date >= %s
                        AND {_CARD_PAYMENT_SQL}), 0) AS paid,
                  COUNT(DISTINCT date_trunc('month', t.date)) FILTER (
                      WHERE t.amount < 0 AND t.date >= %s
                        AND {_CARD_PAYMENT_SQL}) AS months
             FROM transactions t
            WHERE t.removed = 0 AND t.account_id = ANY(%s)
            GROUP BY t.account_id""",
        (since, since, since, ids)).fetchall()
    out = {}
    for r in rows:
        out[r["id"]] = {"first": _iso_date(r["first"]), "interest": bool(r["interest"]),
                        "paid": float(r["paid"] or 0), "months":
                        int(r["months"] or 0)}
    return out


def paid_in_full(raw: dict | None, ledger: dict | None, balance: float,
                 today: dt.date) -> dict | None:
    """Whether a card is cleared every month, and on what evidence, or
    None when it carries a balance from month to month
    (specs/debt-plan.md). Interest charged in the window always says it
    revolves; then the issuer's last statement decides when it sent one,
    and the card's own ledger when it did not."""
    led = ledger or {}
    if led.get("interest"):
        return None
    raw = raw if isinstance(raw, dict) else {}
    stmt = _num(raw.get("last_statement_balance"))
    last = _num(raw.get("last_payment_amount"))
    if stmt is not None:
        if stmt <= 0.005:
            return {"basis": "issuer", "statement_balance": round(stmt, 2),
                    "last_payment": last}
        paid_on = _iso_date(raw.get("last_payment_date"))
        issued = _iso_date(raw.get("last_statement_issue_date"))
        if paid_on is not None and issued is not None and paid_on < issued:
            # the last payment cleared the cycle before this statement,
            # which is not due yet: the previous cycle decides — the
            # ledger's evidence when it has any, else no interest charged
            # and a due date still ahead
            if _ledger_cleared(led, balance, today):
                return {"basis": "ledger", "statement_balance": None,
                        "last_payment": None}
            if _not_due_yet(raw, issued, today):
                return {"basis": "issuer",
                        "statement_balance": round(stmt, 2),
                        "last_payment": None if last is None
                        else round(last, 2)}
            return None
        if last is not None and last >= stmt - 0.005:
            return {"basis": "issuer", "statement_balance": round(stmt, 2),
                    "last_payment": round(last, 2)}
        return None
    if _ledger_cleared(led, balance, today):
        return {"basis": "ledger", "statement_balance": None,
                "last_payment": None}
    return None


# the longest a statement can wait for its due date when the issuer sends
# none: card grace periods run 21 to 25 days
GRACE_DAYS = 25


def _ledger_cleared(led: dict, balance: float, today: dt.date) -> bool:
    """The card's own ledger shows it cleared each month: a full window of
    history, payments in at least two months, covering the balance."""
    first = led.get("first")
    return (first is not None
            and first <= today - dt.timedelta(days=PAID_WINDOW_DAYS)
            and led.get("months", 0) >= 2
            and led.get("paid", 0.0) >= balance - 0.005)


def _not_due_yet(raw: dict, issued: dt.date, today: dt.date) -> bool:
    """The latest statement's due date is still ahead: the issuer's own
    date when it sends one, else within the longest grace period."""
    due = _iso_date(raw.get("next_payment_due_date"))
    if due is not None:
        return due >= today
    return today <= issued + dt.timedelta(days=GRACE_DAYS)


# words in a loan's name that say what it is, not whose it is: they match
# every mortgage payment in the ledger, so they never pick one
_GENERIC_WORDS = frozenset((
    "mortgage", "mortgages", "loan", "loans", "home", "house", "heloc",
    "equity", "auto", "car", "vehicle", "student", "bank", "the", "and",
    "payment", "payments", "servicing", "services", "lending", "lender",
    "financial", "finance", "credit", "union", "first", "national",
    "second", "line", "personal", "boat", "truck"))
LEDGER_PAYMENT_DAYS = 100
LEDGER_PAYMENT_SPREAD = 0.15


def _name_words(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (name or "").lower())
            if len(w) >= 4 and w not in _GENERIC_WORDS]


def ledger_payment(conn, name: str, today: dt.date) -> float | None:
    """The ledger's recurring payment for a hand-entered loan: outgoing
    rows of the last LEDGER_PAYMENT_DAYS whose name or merchant carries a
    distinctive word of the loan's name, in at least two months at amounts
    within LEDGER_PAYMENT_SPREAD of the latest. The latest amount, or None
    (specs/debt-plan.md)."""
    words = _name_words(name)
    if not words:
        return None
    pats = [f"%{w}%" for w in words]
    rows = conn.execute(
        """SELECT t.date, t.amount, t.name, t.merchant_name
             FROM transactions t
             JOIN accounts a ON a.id = t.account_id
            WHERE t.removed = 0 AND t.pending = 0 AND t.amount > 0
              AND a.type = 'depository'
              AND t.date >= %s AND t.date <= %s
              AND (t.name ILIKE ANY(%s) OR t.merchant_name ILIKE ANY(%s))
            ORDER BY t.date DESC, t.id""",
        (today - dt.timedelta(days=LEDGER_PAYMENT_DAYS), today, pats,
         pats)).fetchall()
    pat = re.compile(r"\b(" + "|".join(map(re.escape, words)) + r")",
                     re.I)
    hits = [r for r in rows
            if pat.search(f"{r['name'] or ''} {r['merchant_name'] or ''}")]
    if not hits:
        return None
    latest = float(hits[0]["amount"])
    months = {(_iso_date(r["date"]) or today).replace(day=1) for r in hits
              if abs(float(r["amount"]) - latest)
              <= LEDGER_PAYMENT_SPREAD * latest}
    if len(months) < 2 or not 0 < latest <= MAX_PAYMENT:
        return None
    return round(latest, 2)


def _loan_row(m) -> tuple[str, str, float] | None:
    """(name, kind, value) of a typed-in row the plan reads as a loan —
    kind mortgage, or any negative value — or None."""
    if not isinstance(m, dict):
        return None
    name = str(m.get("name") or "").strip()[:60]
    value = _num(m.get("value"))
    kind = str(m.get("kind") or "")
    if not name or value is None or (kind != "mortgage" and value >= 0):
        return None
    return name, kind, value


def loan_name_key(name: str) -> str:
    """How two typed-in loans' names are told apart: case and spacing
    do not count."""
    return " ".join(str(name or "").split()).lower()


def shared_loan_names(manual) -> list[str]:
    """The names (as first typed) that two or more typed-in loan rows
    share, in list order. The settings door refuses such a list; one
    stored before that, or restored, is read safely (_manual_loans)."""
    first: dict[str, str] = {}
    count: dict[str, int] = {}
    for m in manual if isinstance(manual, list) else []:
        row = _loan_row(m)
        if row is None:
            continue
        k = loan_name_key(row[0])
        first.setdefault(k, row[0])
        count[k] = count.get(k, 0) + 1
    return [first[k] for k in first if count[k] > 1]


def shared_loan_words(name: str) -> str:
    """The one sentence for two typed-in loans of the same name: the
    settings door's refusal, the override door's and the pages' note."""
    return (f'Two loans are both named "{name}" — give one a different '
            "name so the debt plan can tell them apart.")


def loan_name_note(cfg: dict) -> str | None:
    """The pages' line while stored typed-in loans share a name: what is
    wrong, what the plan does meanwhile, what to do; None otherwise."""
    names = shared_loan_names(cfg.get("manual_assets"))
    if not names:
        return None
    return " ".join(shared_loan_words(n) for n in names) + (
        " Until then each is planned at an estimated payment, and no rate, "
        "minimum or skip saved in the plan applies to it.")


def _manual_loans(conn, cfg: dict) -> list[dict]:
    """The loans typed in on Net Worth: kind mortgage, or any negative
    value, minus each typed-in mortgage a linked mortgage replaces
    (reporting.replaced_mortgages, the rule net worth applies).

    A loan's id is `manual:<name>`, the key its overrides are saved
    under. Rows stored before the settings door refused two loans of one
    name (or restored) all join the plan, flagged `shared`: their ids
    `manual:<name>#<n>` (n over every typed loan row of the name, so a
    linked mortgage replacing one never renumbers the rest, and past any
    id another row holds) are display keys only — no stored override and
    no ledger payment applies to them (specs/debt-plan.md)."""
    manual = cfg.get("manual_assets")
    if not isinstance(manual, list):
        return []
    # over the accounts net worth counts, so a mortgage the Net Worth page
    # keeps is the one the plan keeps: a business, linked-twin or
    # balance-less mortgage replaces nothing on either page
    from .reporting import _live_accounts, replaced_mortgages
    replaced = replaced_mortgages(
        manual, [r for r in _live_accounts(conn) if r["type"] == "loan"])
    shared = {loan_name_key(n) for n in shared_loan_names(manual[:30])}
    rows = [(i, _loan_row(m)) for i, m in enumerate(manual[:30])]
    taken = {f"manual:{r[0].lower()}" for _i, r in rows
             if r is not None and loan_name_key(r[0]) not in shared}
    out, seen, nth = [], set(), {}
    for i, row in rows:
        if row is None:
            continue
        name, kind, value = row
        key = loan_name_key(name)
        is_shared = key in shared
        if is_shared:
            n = nth.get(key, 0) + 1
            while f"manual:{key}#{n}" in taken:
                n += 1
            nth[key] = n
            aid = f"manual:{key}#{n}"
            taken.add(aid)
        else:
            aid = f"manual:{name.lower()}"
        bal = round(abs(value), 2)
        if i in replaced or bal <= 0.5 or aid in seen:
            continue
        seen.add(aid)
        loan = {"id": aid, "name": name,
                "kind": "mortgage" if kind == "mortgage" else "loan",
                "balance": bal}
        if is_shared:
            loan["shared"] = True
        out.append(loan)
    return out


def drop_shared_name_overrides(cfg: dict, before) -> list[str]:
    """When a save leaves unique a loan name two typed-in loans shared in
    `before` (the stored list), drop the overrides stored under that name
    and return a sentence for each name that had one. The bare
    `manual:<name>` key was typed for one loan while it stood alone; while
    the name was shared it applied to neither, and once it is unique again
    it would pass to whichever loan kept the name — perhaps not the one it
    was typed for. The settings door refuses a list that still shares a
    name, so every name shared before a save that lands is resolved."""
    names = {loan_name_key(n): n
             for n in shared_loan_names((before or [])[:30])}
    raw = cfg.get(PLAN_KEY)
    debts = raw.get("debts") if isinstance(raw, dict) else None
    if not names or not isinstance(debts, dict):
        return []
    hit: dict[str, str] = {}
    for aid in list(debts):
        if not str(aid).startswith("manual:"):
            continue
        key = loan_name_key(str(aid)[len("manual:"):])
        if key in names:
            del debts[aid]
            hit[key] = names[key]
    return [f'What you saved for "{n}" was cleared because two loans '
            "shared that name — it could have been either loan's. "
            "Type it again on the debt plan." for n in hit.values()]


def shared_loan_ids(conn, cfg: dict) -> dict[str, str]:
    """{display id: name} of typed-in loans that share a name: the
    override door keeps nothing under them."""
    first = {loan_name_key(n): n for n in
             shared_loan_names((cfg.get("manual_assets") or [])[:30])}
    return {m["id"]: first.get(loan_name_key(m["name"]), m["name"])
            for m in _manual_loans(conn, cfg) if m.get("shared")}


# loan subtypes that carry no escrow: the bill editor may offer the bill's
# whole amount as the loan part for these (a suggestion the person saves),
# never for a mortgage, a home-equity loan or a loan of unknown kind
NO_ESCROW_SUBTYPES = ("auto", "student", "personal", "consumer", "business",
                      "commercial", "line of credit")
# a mortgage's stated loan part above this multiple of its minimum is
# still used, and the page asks whether it leaves escrow out
ESCROW_CHECK_RATIO = 1.15


def linked_bills(conn, cfg: dict, today: dt.date) -> dict[str, list[dict]]:
    """The bills that pay each loan, by loan account id: {payee, uid,
    same, part, per_month, cadence} (specs/debt-plan.md, "A bill that
    pays a loan faster is believed"). The budget's own bill set — active, money out,
    not paused, per-month caps applied — less any bill not paying now and
    for good: one with any end date, one whose first occurrence is still
    ahead. Only a link to one of bills.loan_choices counts: an unknown,
    closed or out-of-view account reads as no link. `part` is the
    household's stated loan part per payment (None: not said);
    `per_month` the budget's occurrences a month (evened_monthly_load over
    the bill, fees left out, divided by its amount)."""
    from . import bills, budget
    from .activity import _cadence_words
    from .compat import as_dict
    rows = conn.execute(
        "SELECT payee, uid, raw FROM bills WHERE active = 1 AND raw ? %s",
        (bills.LOAN_LINK_KEY,)).fetchall()
    links = {}
    for r in rows:
        raw = as_dict(r["raw"])
        aid = bills.loan_link_of(raw)
        if aid:
            links[r["payee"]] = (aid, bills.loan_part_of(raw),
                                 str(r["uid"]), bills.loan_same_of(raw))
    if not links:
        return {}
    open_loans = {c["id"] for c in bills.loan_choices(conn, cfg)}
    out: dict[str, list[dict]] = {}
    for b in budget._recurring_bills(conn, caps=cfg.get("occurrence_caps"),
                                     disabled=cfg.get("disabled_bills")):
        aid, part, uid, same = links.get(b["payee"],
                                         (None, None, None, None))
        rec = b.get("recurrence") or {}
        freq = str(rec.get("frequency") or "").upper()
        starts = [d for d in (b.get("floor"), b.get("since"))
                  if isinstance(d, dt.date)]
        amount = float(b.get("amount") or 0)
        if (aid not in open_loans or b.get("bill_type") == "envelope"
                or freq in ("", "ONE_TIME", "ENVELOPE") or not amount > 0
                # a payment that stops on a date, or has not begun, is not
                # one the walk can carry for years from today
                or rec.get("endOn")
                or any(d > today for d in starts)):
            continue
        per_month = (budget.evened_monthly_load([{**b, "fee_total": 0}], today)
                     / amount)
        if not per_month > 0 or not math.isfinite(per_month):
            continue
        out.setdefault(aid, []).append({
            "payee": b["payee"], "uid": uid,
            # the household's same-payment answer on this bill and the
            # bills it was given for (counted_bills reads both)
            "same": None if same is None else same[0],
            "same_for": None if same is None else same[1],
            # a part above the bill's current amount (lowered since) is the
            # amount: never more than the bill pays
            "part": None if part is None else min(part, amount),
            "per_month": per_month,
            "cadence": _cadence_words(freq, rec.get("interval"),
                                      rec.get("byMonthDay"))})
    for v in out.values():
        v.sort(key=lambda x: x["payee"])
    return out


# a servicer's reported payment older than this is not read for escrow:
# the item stopped syncing, and escrow is re-figured every year
PREFILL_REPORT_MAX_AGE_DAYS = 45
# reported payment less principal and interest at or under this is
# rounding, not escrow
PREFILL_ESCROW_MIN = 1.0
# the contract payment and today's balance over the payments left must
# agree within this share for either to be trusted
PREFILL_CONTRACT_TOLERANCE = 0.01


def _contract_payment(raw: dict | None, apr: float) -> float | None:
    """A mortgage's contract principal and interest: the original principal
    amortized over the original term at `apr`, or None unless the servicer
    sent both — the term as `loan_term`, or as the months from the
    origination date to the maturity date. Never a guessed 30 years: a
    15-year loan read as 30 halves its payment."""
    if not isinstance(raw, dict) or not apr > 0:
        return None
    orig = _num(raw.get("origination_principal_amount"))
    if orig is None or not orig > 0:
        return None
    term = _term_months(raw)
    if term is not None:
        n = int(round(term))
    else:
        start = _iso_date(raw.get("origination_date"))
        end = _iso_date(raw.get("maturity_date"))
        if start is None or end is None:
            return None
        n = (end.year - start.year) * 12 + end.month - start.month
    if not 12 <= n <= MAX_MONTHS:
        return None
    return _up_to_cent(amortized_payment(orig, apr, n))


def loan_part_prefill(conn, cfg: dict, loan: dict, bill_amount: float, *,
                      payee: str | None = None, bill_raw=None,
                      today: dt.date | None = None) -> float | None:
    """What the bill editor may put in the loan-part box before the person
    types (a suggestion, stored only once they touch the field): the
    bill's amount, for a loan whose kind carries no escrow, that is the
    household's only open loan of its kind, and whose minimum — the
    servicer's reported one or the household's typed one — is at most the
    bill's amount. A mortgage is offered the bill less the escrow its
    servicer's reported payment shows (mortgage_part_prefill), only when
    the caller names the bill (`payee`, `bill_raw`). None (start empty)
    for a home-equity loan or a loan of unknown kind, beside another loan
    of the same kind, and when no minimum is known."""
    from .compat import as_dict
    sub = (loan.get("subtype") or "").lower()
    if sub == "mortgage":
        if payee is None or bill_raw is None:
            return None
        return mortgage_part_prefill(conn, cfg, loan, bill_amount, payee,
                                     as_dict(bill_raw),
                                     today or dt.date.today())
    if sub not in NO_ESCROW_SUBTYPES:
        return None
    # one servicer bill often pays several loans of a kind (two student
    # loans): the whole bill is then no loan's part
    from . import bills
    if any(c["id"] != loan["id"] and (c.get("subtype") or "").lower() == sub
           for c in bills.loan_choices(conn, cfg)):
        return None
    lia = conn.execute("SELECT raw FROM liabilities WHERE account_id = %s",
                       (loan["id"],)).fetchone()
    minimum = issuer_minimum(as_dict(lia["raw"]) if lia else None)
    typed = ((plan_settings(cfg).get("debts") or {}).get(loan["id"])
             or {}).get("min_payment")
    if typed is not None:
        minimum = float(typed)
    if minimum is None or not 0 < minimum <= bill_amount + 0.005:
        return None
    return round(float(bill_amount), 2)


def mortgage_part_prefill(conn, cfg: dict, loan: dict, bill_amount: float,
                          payee: str, bill_raw: dict, today: dt.date
                          ) -> float | None:
    """A mortgage bill's suggested loan part: the bill less the escrow the
    servicer's reported monthly payment shows over principal and interest
    — the contract payment (_contract_payment), e.g. a reported 2,000
    against 1,500 of principal and interest is 500 of escrow, so a 2,200
    bill offers 1,700. Only a
    suggestion: nothing is stored or walked until the household saves it
    (specs/debt-plan.md, "Prefill"). None unless every fact is there: a
    payment reported within PREFILL_REPORT_MAX_AGE_DAYS and not typed over
    by the household, a rate (the issuer's or the household's — with the
    typical one, principal and interest is a guess), the original
    principal and term and payments still left, today's balance and the
    contract payment agreeing within PREFILL_CONTRACT_TOLERANCE, escrow
    above
    PREFILL_ESCROW_MIN, a bill paid once a month (the reported payment is
    monthly) of at least the reported payment, no other open mortgage (one
    bill may pay both) and no other bill already paying this loan."""
    from . import bills, budget
    rec = bill_raw.get("recurrence")
    rec = rec if isinstance(rec, dict) else {}
    if (bill_raw.get("bill_type") == "envelope"
            or str(rec.get("frequency") or "").upper() != "MONTHLY"
            or (rec.get("interval") or 1) != 1
            or budget.monthly_rule_days(rec)):
        return None
    if any(c["id"] != loan["id"]
           and (c.get("subtype") or "").lower() == "mortgage"
           for c in bills.loan_choices(conn, cfg)):
        return None
    for r in conn.execute(
            "SELECT payee, raw FROM bills WHERE active = 1 AND raw ? %s "
            "AND payee <> %s", (bills.LOAN_LINK_KEY, payee)).fetchall():
        if bills.loan_link_of(r["raw"]) == loan["id"]:
            return None
    ov = (plan_settings(cfg).get("debts") or {}).get(loan["id"]) or {}
    if ov.get("min_payment") is not None:
        return None
    row = conn.execute(
        """SELECT l.raw, l.as_of, COALESCE(a.balance_current, 0) AS bal
           FROM liabilities l JOIN accounts a ON a.id = l.account_id
           WHERE l.account_id = %s""", (loan["id"],)).fetchone()
    if row is None or row["as_of"] is None:
        return None
    as_of = row["as_of"]
    as_of = as_of.date() if isinstance(as_of, dt.datetime) else as_of
    if (today - as_of).days > PREFILL_REPORT_MAX_AGE_DAYS:
        return None
    raw = row["raw"] if isinstance(row["raw"], dict) else None
    bal = round(float(row["bal"]), 2)
    if raw is None or not bal > 0.5:
        return None
    got = _resolve("mortgage", "mortgage", bal, raw, ov, today)
    reported = got["payment_reported"]
    apr = got["apr"]
    if got["apr_source"] == "typical" or not apr > 0 or reported is None:
        return None
    # principal and interest is known only when the note and today's
    # balance agree: the original principal over the original term, and
    # today's balance over the payments left. Apart, the loan is paid
    # ahead, recast, behind, or its rate moved — and which figure the
    # servicer collects cannot be told
    left = remaining_term_months(raw, today)
    contract = _contract_payment(raw, apr)
    if left is None or contract is None:
        return None
    by_balance = _up_to_cent(amortized_payment(bal, apr, left))
    if abs(by_balance - contract) > contract * PREFILL_CONTRACT_TOLERANCE:
        return None
    escrow = reported - contract
    if escrow <= PREFILL_ESCROW_MIN or bill_amount + 0.005 < reported:
        return None
    return round(float(bill_amount) - escrow, 2)


def _names(names: list[str]) -> str:
    return (f"your {names[0]} bill" if len(names) == 1
            else "your " + ", ".join(names[:-1]) + " and " + names[-1]
            + " bills")


# several unanswered bills whose monthly figures together come to at most
# this multiple of the loan's known payment, none reaching it alone, are
# one payment made in parts: all count
SPLIT_TOGETHER_RATIO = 1.15
SAME_PAYMENT_CHANGED = ("the bills paying this loan have changed — reload "
                        "and answer again")
_COUNT_WORDS = {2: "Two", 3: "Three", 4: "Four", 5: "Five"}


def counted_bills(loan: dict, paying: list[dict]) -> dict:
    """Of the bills that name this loan, the ones the plan adds up — the
    ONE place that is decided (specs/debt-plan.md, "Two bills that name
    one loan"; pure): {counted, over, same_payment}.

    `counted` are the bills plan_payment sums, `over` every bill the
    decision was made over (those with a stated loan part), and
    `same_payment` the page's question or the household's answer in
    words, None when there is nothing to say. One bill counts. Several
    count as the household answered — all of them ("separate payments")
    or only the one with the largest monthly figure ("same payment"),
    read from the bills as they are now, so a changed amount moves which
    one counts. An answer given for another set of bills is no answer.
    Unanswered, all count only when the loan's payment is
    known, none reaches it alone and together they are at most
    SPLIT_TOGETHER_RATIO of it (a payment made in halves); otherwise the
    largest alone — and the question is put only when the two answers
    would walk different payments."""
    over = [b for b in paying if b["part"] is not None]
    if len(over) < 2:
        return {"counted": over, "over": over, "same_payment": None}

    def monthly(b):
        return b["part"] * b["per_month"]
    # the first of equals by name: `paying` is sorted by payee
    largest = max(over, key=monthly)
    total = sum(monthly(b) for b in over)
    minimum = float(loan["min_payment"])
    # an answer stands only for the set it was given for: every bill
    # carries the same one, given for exactly these bills. A bill linked,
    # archived or re-pointed since makes it another set, asked again
    ids = tuple(sorted(b["uid"] for b in over))
    marks = {b.get("same") if b.get("same_for") == ids else None
             for b in over}
    answer = ("separate" if marks == {False}
              else "same" if marks == {True} else None)
    known = (loan.get("min_basis") or loan.get("min_source")) != "estimate"
    together = (known and monthly(largest) < minimum - 0.005
                and total <= minimum * SPLIT_TOGETHER_RATIO + 0.005)
    every = answer == "separate" or (answer is None and together)
    names = _names([b["payee"] for b in over])
    n = len(over)
    count = _COUNT_WORDS.get(n, str(n))
    alls = "both" if n == 2 else "all"
    larger = "larger" if n == 2 else "largest"
    mix = ("" if n == 2 else " If only some of them are the same payment, "
           "open the extra bill and set \"This bill pays down\" to none.")
    said = None
    if answer == "same":
        said = {"question": None, "words":
                f"You said {names} are the same payment: only the {larger}, "
                f"{largest['payee']}, counts.{mix}"}
    elif answer == "separate":
        said = {"question": None, "words":
                f"You said {names} are separate payments: {alls} count."
                f"{mix}"}
    elif abs(max(minimum, total) - max(minimum, monthly(largest))) > 0.005:
        said = {"question":
                f"{count} bills pay this loan — same payment?",
                "words": f"{names[0].upper()}{names[1:]} {alls} name this "
                + ("loan. Together they come to about the loan's payment, "
                   f"so {alls} count." if every else
                   f"loan. Only the {larger}, {largest['payee']}, counts "
                   "until you say they are separate payments.") + mix}
    if said is not None:
        said = {**said, "answer": answer,
                "bills": sorted(b["uid"] for b in over)}
    return {"counted": over if every else [largest], "over": over,
            "same_payment": said}


def answer_same_payment(conn, cfg: dict, today: dt.date, account_id: str,
                        uids: list[str], same: bool | None) -> None:
    """Store the household's answer — the same payment (True), separate
    payments (False), or taken back (None) — on the bills counted_bills is
    deciding over for this loan now. Raises ValueError when those are not
    the bills the caller listed (a stale page) or there are not several.

    The listed bills are held (FOR UPDATE) before they are read, so a
    save re-pointing one of them either lands first — the set is then
    another and the answer is refused — or waits for the answer; and the
    write itself skips a bill that no longer names this loan."""
    from . import bills
    with conn.transaction():
        conn.execute("SELECT 1 FROM bills WHERE uid::text = ANY(%s) "
                     "ORDER BY id FOR UPDATE", (sorted(set(uids)),))
        over = counted_bills(
            {"min_payment": 0.0},
            linked_bills(conn, cfg, today).get(account_id) or [])["over"]
        now = sorted(b["uid"] for b in over)
        if len(now) < 2 or now != sorted(set(uids)):
            raise ValueError(SAME_PAYMENT_CHANGED)
        if bills.set_loan_same(conn, account_id, now, same) != len(now):
            raise ValueError(SAME_PAYMENT_CHANGED)


def plan_payment(conn, loan: dict, *,
                 linked: dict[str, list[dict]] | None = None,
                 cfg: dict | None = None,
                 today: dt.date | None = None) -> dict:
    """What the plan pays on this debt each month — the ONE place that is
    decided (specs/debt-plan.md, "A bill that pays a loan faster is
    believed"): {payment, payment_source, payment_from, payment_note,
    same_payment}.

    One rule for every kind of loan: the larger of the minimum and what
    the linked bills pay the loan itself — each bill's stated loan part
    times its budgeted payments a month. The part is the household's
    statement; nothing here infers it (no field in the data separates
    principal from escrow), so a link without one is not used and the
    note asks for it. A mortgage's part well above its minimum is used and
    the note asks whether it leaves escrow out. `linked` is linked_bills'
    answer, passed when the caller resolves many debts. Of several bills
    naming the loan, the ones counted_bills keeps are summed."""
    minimum = float(loan["min_payment"])
    if linked is None:
        from . import budget
        cfg = cfg if cfg is not None else budget.load_config(conn)
        linked = linked_bills(conn, cfg, today or dt.date.today())
    paying = linked.get(loan["id"]) or []
    kept = counted_bills(loan, paying)
    stated = kept["counted"]
    same = {"payment": round(minimum, 2), "payment_source": "minimum",
            "payment_from": None, "payment_note": None,
            "same_payment": kept["same_payment"]}
    unsaid = [b["payee"] for b in paying if b["part"] is None]
    notes = []
    if unsaid:
        notes.append(f"say how much of {_names(unsaid)} goes to the loan "
                     "itself and the payoff will follow it")
    monthly = sum(b["part"] * b["per_month"] for b in stated)
    if monthly - minimum <= 0.005:
        return {**same, "payment_note": "; ".join(notes) or None}
    if (loan.get("kind") == "mortgage"
            and monthly > minimum * ESCROW_CHECK_RATIO):
        notes.append("this is well above the minimum — check that it "
                     "leaves out escrow")
    if len(stated) == 1:
        b = stated[0]
        part = (f"${b['part']:,.0f}" if abs(b["part"] - round(b["part"])) < 0.005
                else f"${b['part']:,.2f}")
        words = (f"from your {b['payee']} bill, {part} of each payment, "
                 f"{b['cadence']}")
    else:
        words = "from " + _names([b["payee"] for b in stated])
    return {"payment": round(monthly, 2), "payment_source": "bills",
            "payment_from": words, "payment_note": "; ".join(notes) or None,
            "same_payment": kept["same_payment"]}


def paying_line(debts: list[dict], extra: float) -> str:
    """The words under the plan's "Paying monthly" figure: every minimum
    and the extra, naming each debt a linked bill pays faster — and the
    household's own extra on top of it, said in the same line, since it
    stacks on the bill's surplus (specs/debt-plan.md)."""
    def money(v: float) -> str:
        # whole dollars, rounded as every page rounds a figure
        n = round(float(v))
        return f"{'-' if n < 0 else ''}${abs(n):,}"
    by_bill = [d for d in debts if not d.get("skip")
               and d.get("payment_source") == "bills"]
    if not by_bill:
        return f"every minimum + {money(extra)} extra"
    paced = "; ".join(f"{d['name']} {d['payment_from']}" for d in by_bill)
    tail = f", plus your {money(extra)} extra" if extra > 0.005 else ""
    return f"every minimum, and {paced}{tail}"


def load_plan_debts(conn, cfg: dict, plan: dict | None = None, *,
                    today: dt.date | None = None
                    ) -> tuple[list[dict], list[dict]]:
    """The debts the payoff plan walks, and the cards it leaves out as paid
    in full every month — the ONE place both are decided
    (specs/debt-plan.md). Every account debt from load_debts, less the
    cards paid in full, plus the loans typed in on Net Worth."""
    today = today or dt.date.today()
    plan = plan if plan is not None else plan_settings(cfg)
    overrides = plan.get("debts") or {}
    rows = load_debts(conn, cfg, plan, today=today)
    cards = [d["id"] for d in rows if d["kind"] == "card"]
    raws = {r["account_id"]: r["raw"] for r in conn.execute(
        "SELECT account_id, raw FROM liabilities WHERE account_id = ANY(%s)",
        (cards,)).fetchall()} if cards else {}
    ledger = card_ledger(conn, cards, today)
    debts, cleared = [], []
    for d in rows:
        d = {**d, "origin": "account", "rate_needed": False,
             "min_basis": d["min_source"]}
        if d["kind"] == "card":
            got = paid_in_full(raws.get(d["id"]), ledger.get(d["id"]),
                               d["balance"], today)
            if got is not None:
                cleared.append({"id": d["id"], "name": d["name"],
                                "mask": d["mask"],
                                "institution": d["institution"],
                                "balance": d["balance"], **got})
                continue
        debts.append(d)
    for m in _manual_loans(conn, cfg):
        # a loan sharing its name with another takes no stored override
        # and no ledger payment: both would be the other loan's too
        shared = m.get("shared", False)
        ov = {} if shared else (overrides.get(m["id"]) or {})
        paid = None if shared else ledger_payment(conn, m["name"], today)
        # the ledger's payment stands where an issuer's would: the
        # household's typed figure beats it, an estimate stands in for it
        raw = {"minimum_payment_amount": paid} if paid is not None else None
        got = _resolve(m["kind"], None, m["balance"], raw, ov, today)
        bare = got if not ov else _resolve(m["kind"], None, m["balance"],
                                           raw, {}, today)
        basis = got["min_source"]
        if basis == "issuer":
            basis = "ledger"
        debts.append({
            "id": m["id"], "name": m["name"], "kind": m["kind"],
            "mask": None, "institution": None, "balance": m["balance"],
            "apr": got["apr"], "apr_source": got["apr_source"],
            "apr_issuer": None, "apr_default": bare["apr"],
            "min_payment": got["min_payment"],
            # an older client reads three sources; the ledger's figure is
            # not the bank's, so it reads as an estimate there
            "min_source": "estimate" if basis == "ledger" else basis,
            "min_issuer": None, "min_default": bare["min_payment"],
            "payment_reported": None,
            "estimated": got["apr_source"] == "typical"
                         or basis == "estimate",
            "skip": bool(ov.get("skip")), "due_now": False,
            "origin": "hand_entered",
            "rate_needed": got["apr_source"] == "typical",
            "min_basis": basis,
        })
    linked = linked_bills(conn, cfg, today)
    for d in debts:
        d.update(plan_payment(conn, d, linked=linked))
    return debts, cleared


# ---- the walk --------------------------------------------------------------

def _add_months(day: dt.date, n: int) -> dt.date:
    y, m = divmod(day.month - 1 + n, 12)
    y += day.year
    m += 1
    return dt.date(y, m, min(day.day, calendar.monthrange(y, m)[1]))


def order_for(debts: list[dict], method: str) -> list[dict]:
    """The payoff order the method dictates, fixed from today's balances."""
    if method == "snowball":
        key = lambda d: (d["balance"], -d["apr"], d["name"], d["id"])
    else:
        key = lambda d: (-d["apr"], d["balance"], d["name"], d["id"])
    return sorted(debts, key=key)


def simulate(debts: list[dict], *, method: str = "avalanche",
             extra: float = 0.0, start: dt.date, rollover: bool = True,
             max_months: int = MAX_MONTHS) -> dict:
    """Walk the debts month by month until the last one clears.

    `start` is today; the first payment lands on the first of next month
    and every point in `series` is a month's first — except a debt whose
    payment this month is still due (`due_now`, a loan before or on its
    payment day), which makes that payment at `start` first: its payments
    left were counted with this month in, and walking them from next
    month would end the loan a month past the servicer's date. That
    payment is its own minimum only — extra money and a rolled minimum
    start next month — and it is not counted in `months`. `rollover=False` is
    the minimums-only baseline: no extra, and a retired debt's minimum is
    not redirected — the comparison the page draws against."""
    if method not in METHODS:
        raise ValueError("method must be avalanche or snowball")
    # each debt is paid its plan_payment; a debt built without one (a
    # caller that resolved only the minimum) pays its minimum
    live = [{**d, "payment": d.get("payment", d["min_payment"])}
            for d in debts if not d.get("skip") and d["balance"] > 0.005]
    ordered = order_for(live, method)
    bal = {d["id"]: float(d["balance"]) for d in ordered}
    paid_off: dict[str, str | None] = {d["id"]: None for d in ordered}
    interest_by: dict[str, float] = {d["id"]: 0.0 for d in ordered}
    paid_by: dict[str, float] = {d["id"]: 0.0 for d in ordered}
    first = _add_months(start.replace(day=1), 1)
    total0 = sum(bal.values())
    series: list[tuple[str, float]] = [(start.isoformat(), round(total0, 2))]
    months = 0
    total_interest = 0.0
    total_paid = 0.0
    freed = 0.0             # minimums of retired debts, rolling forward
    peak = total0
    debt_free: dt.date | None = None
    if total0 <= 0.005:
        debt_free = start
    else:
        for d in ordered:
            if not d.get("due_now"):
                continue
            b = bal[d["id"]]
            i = b * d["apr"] / 1200.0
            b += i
            interest_by[d["id"]] += i
            total_interest += i
            pay = min(d["payment"], b)
            b -= pay
            paid_by[d["id"]] += pay
            total_paid += pay
            bal[d["id"]] = b
            if b <= 0.005:
                paid_off[d["id"]] = start.isoformat()
                bal[d["id"]] = 0.0
                freed += d["payment"]
        if sum(bal.values()) <= 0.005:
            debt_free = start
    while debt_free is None and months < max_months:
        months += 1
        day = _add_months(first, months - 1)
        pool = (float(extra) + freed) if rollover else 0.0
        # interest first, then every minimum
        for d in ordered:
            b = bal[d["id"]]
            if b <= 0.005:
                continue
            i = b * d["apr"] / 1200.0
            b += i
            interest_by[d["id"]] += i
            total_interest += i
            pay = min(d["payment"], b)
            b -= pay
            paid_by[d["id"]] += pay
            total_paid += pay
            # a minimum larger than what was left joins this month's pool
            if rollover:
                pool += d["payment"] - pay
            bal[d["id"]] = b
        # the pool to the target, spilling to the next when one clears
        for d in ordered:
            if pool <= 0.005:
                break
            b = bal[d["id"]]
            if b <= 0.005:
                continue
            pay = min(pool, b)
            b -= pay
            pool -= pay
            paid_by[d["id"]] += pay
            total_paid += pay
            bal[d["id"]] = b
        # retire what cleared this month; its minimum rolls from next month
        for d in ordered:
            if bal[d["id"]] <= 0.005 and paid_off[d["id"]] is None:
                paid_off[d["id"]] = day.isoformat()
                bal[d["id"]] = 0.0
                freed += d["payment"]
        total = sum(bal.values())
        peak = max(peak, total)
        series.append((day.isoformat(), round(total, 2)))
        if total <= 0.005:
            debt_free = day
    per = []
    for rank, d in enumerate(ordered, 1):
        per.append({"id": d["id"], "order": rank,
                    "paid_off": paid_off[d["id"]],
                    "interest": round(interest_by[d["id"]], 2),
                    "paid": round(paid_by[d["id"]], 2),
                    "remaining": round(bal[d["id"]], 2)})
    monthly = sum(d["payment"] for d in ordered) + (float(extra) if rollover else 0.0)
    return {
        "method": method,
        "extra": round(float(extra), 2) if rollover else 0.0,
        "months": months if debt_free is not None else None,
        "debt_free": debt_free.isoformat() if debt_free is not None else None,
        "total_interest": round(total_interest, 2),
        "total_paid": round(total_paid, 2),
        "monthly": round(monthly, 2),
        "starting": round(total0, 2),
        "growing": peak > total0 + 0.005 and debt_free is None,
        # False when the walk hit max_months: total_interest / total_paid
        # are then a cut-off figure, never "what the plan costs"
        "finishes": debt_free is not None,
        "series": series,
        "debts": per,
    }


def build(conn, today: dt.date, *, method: str | None = None,
          extra: float | None = None) -> dict:
    """The page's payload: the debts with their resolved inputs, the plan
    under the chosen method, the same money under the other method, and
    the minimums-only baseline. `method` / `extra` override the saved
    plan for a what-if without saving it."""
    from . import budget
    cfg = budget.load_config(conn)
    plan = plan_settings(cfg)
    method = method if method in METHODS else plan["method"]
    if extra is None or not math.isfinite(extra):
        extra = plan["extra_monthly"]
    extra = max(0.0, min(float(extra), MAX_EXTRA))
    debts, cleared = load_plan_debts(conn, cfg, plan, today=today)
    other = "snowball" if method == "avalanche" else "avalanche"
    chosen = simulate(debts, method=method, extra=extra, start=today)
    alt = simulate(debts, method=other, extra=extra, start=today)
    # the minimums-only baseline is what its label says: every debt at its
    # minimum, a linked bill's pace included in what the plan saves
    base = simulate([{**d, "payment": d["min_payment"]} for d in debts],
                    method=method, extra=0.0, start=today, rollover=False)
    return {
        "today": today.isoformat(),
        "method": method,
        "extra_monthly": round(extra, 2),
        "saved": {"method": plan["method"],
                  "extra_monthly": plan["extra_monthly"]},
        "debts": debts,
        # every stored override, listed debt or not: the planner lists only
        # debts carrying a balance, and the save replaces the whole plan, so
        # a client rebuilding the map from the list alone would erase the
        # rate or skip mark of a card paid to zero this cycle
        "overrides": plan["debts"],
        "plan": chosen,
        "alt": alt,
        "minimums": base,
        "estimated": any(d["estimated"] for d in debts if not d["skip"]),
        # cards cleared every statement: out of the plan, listed under it
        "paid_in_full": cleared,
        "alt_same_path": alt["series"] == chosen["series"],
        "paying_line": paying_line(debts, extra),
        # typed-in loans that share a name: planned, but at an estimate
        # and with no saved override, until one is renamed
        "loan_name_note": loan_name_note(cfg),
        # the two differences the page quotes, None where one side is a
        # fifty-year cut-off rather than a cost
        "saves_vs_minimums": (
            round(base["total_interest"] - chosen["total_interest"], 2)
            if base["finishes"] and chosen["finishes"] else None),
        "alt_extra_interest": (
            round(alt["total_interest"] - chosen["total_interest"], 2)
            if alt["finishes"] and chosen["finishes"] else None),
    }
