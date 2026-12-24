"""Ledger-driven recurring bills: detection, proposals, manual management.

The SQL follows compat.py's sqlite→Postgres pattern. The schema lives in
db/schema.sql; `ensure_schema` is a no-op kept for call compatibility.

Row format: `raw` carries exactly what budget._recurring_bills consumes —
{"dueOn", "lastDueOn", "recurrence": {...}} plus {"source", "bill_type"}.
Envelope bills have no occurrences/due dates: `amount` IS the monthly pool.

Everything detection wants to change goes through `bill_proposals`
(status=pending) until approved — EXCEPT amount drift, which auto-applies
and leaves an `auto` audit row.
"""

import calendar
import contextlib
import contextvars
import datetime as dt
import hashlib
import logging
import math
import re
import statistics

from .. import localtime
from ..sync import card_number
from . import budget, merchant_dedup
from . import recurrence as _recurrence
from .compat import as_date, as_dict, jsonb


def stored_date(v) -> dt.date | None:
    """A date read from a stored row (raw dueOn, lastDueOn, a floor): one
    that does not read as a date — written by hand, or by an install from
    before restore validated them — is no date, never an error that takes
    the Bills screen or a nightly pass down."""
    if not v:
        return None
    try:
        return as_date(v)
    except (TypeError, ValueError, OverflowError):
        return None

log = logging.getLogger(__name__)

# A mean Gregorian year, so a weekly or daily cycle's monthly figure is the
# same rate the schedule's evened load uses: 52 weeks a year understates a
# biweekly bill by one payment every eleven years and makes the per-bill
# "/mo" disagree with the headline that sums them.
PER_YEAR = {"DAILY": 365.2425, "WEEKLY": 365.2425 / 7, "MONTHLY": 12.0,
            "YEARLY": 1.0}

# supported detection cycles: (days, frequency, interval)
CYCLES = [(7, "WEEKLY", 1), (14, "WEEKLY", 2), (30, "MONTHLY", 1),
          (61, "MONTHLY", 2), (91, "MONTHLY", 3), (182, "MONTHLY", 6),
          (365, "YEARLY", 1)]

# Two fixed days of every month. Not in CYCLES: its gaps sit inside the 14-day
# cycle's tolerance, so it is only ever a second reading of a 14-day run
# (_twice_monthly_days), by the fit that first finds that run.
TWICE_MONTHLY = (15, "MONTHLY", 1)
TWICE_MONTHLY_MIN_HITS = 6    # three months: fewer cannot tell it from 14 days
TWICE_MONTHLY_DAY_TOL = 3     # a payday moved off a weekend or a holiday

# one readable order for every read of the bills a pass walks: the bill set
# up first, then by name, then its stable id — never the order the table
# happens to return (specs/today-figures.md, "Row order")
_BILL_ORDER = "ORDER BY created_on NULLS FIRST, lower(payee), uid"

LOOKBACK_MONTHS = 48          # ledger window for detection


def DETECT_TOL(amount) -> float:
    """Detection's amount band — how far apart charges may sit and still
    read as one recurring series. Wider than budget.bill_tolerance (the
    band a KNOWN bill accepts a payment inside) on purpose: the flat $30
    floor is what lets a varied food series read as one merchant's
    refills rather than a bill, and detection asks "is this a bill?",
    not "is this the bill's payment?"."""
    return max(30.0, abs(float(amount or 0)) * 0.25)
MIN_HITS = 3                  # occurrences before proposing (short cycles)
MIN_HITS_LONG = 2             # cycles >= LONG_CYCLE days
LONG_CYCLE = 150
ENV_MIN_MONTHLY = 20.0        # ignore sub-$20/mo envelope noise
ENV_MAD_FRAC = 0.30           # monthly-total stability bound
DRIFT_MIN = 1.0               # $ change that triggers an amount update
PHASE_TOL = 2                 # days the due-date anchor may sit off the real
                              # draft phase before health reads 'misdated'
ONE_TIME_EARLY_DAYS = 10      # a one-time deposit may land this far ahead of its date
GRACE_DAYS = 60               # hand-edited amounts are drift-immune this long


def ensure_schema(conn) -> None:
    """No-op: DDL lives in db/schema.sql (applied by migrate)."""


def _slug(payee: str) -> str:
    return "rec:" + re.sub(r"[^a-z0-9]+", "-", (payee or "").lower()).strip("-")


def _sig(*parts) -> str:
    return "prop:" + hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _alias(frequency: str | None, interval: int) -> str | None:
    if not frequency:
        return None
    f = frequency.upper()
    if f == "ENVELOPE":
        return "ENVELOPE"
    base = {"DAILY": "DAY", "WEEKLY": "WEEK", "MONTHLY": "MONTH", "YEARLY": "YEAR"}[f]
    return f"EVERY_{base}" if interval == 1 else f"EVERY_X_{base}S"


def _monthly(amount: float, frequency: str | None, interval: int) -> float:
    if not frequency or frequency.upper() == "ENVELOPE":
        return amount
    return amount * PER_YEAR[frequency.upper()] / (interval or 1) / 12.0


def offer_days(p) -> list[int] | None:
    """The days of the month a pending offer (a bill_proposals row) pays on
    when it pays on several: it says "monthly" alone otherwise."""
    return budget.monthly_rule_days(
        {"frequency": "MONTHLY", "interval": 1,
         "byMonthDay": as_dict(p["evidence"]).get("by_month_day")}) or None


def offer_monthly(p) -> float:
    """What a pending offer (a bill_proposals row) comes to per month: a
    twice-a-month offer pays its amount on each of its days."""
    days = as_dict(p["evidence"]).get("by_month_day")
    n = len(days) if isinstance(days, list) and days else 1
    return n * _monthly(abs(float(p["amount"] or 0)), p["frequency"],
                        p["interval"] or 1)


# The longest cycle a bill may repeat on: twenty years. The bound is on the
# cycle's LENGTH, not the interval count — 240 reads as twenty years only
# for MONTHLY; a YEARLY interval of 240 rolls the due date centuries out,
# past the dates the rest of the product can read, and every night's bill
# maintenance would fail on that one row. One figure with the rule's own
# definition (recurrence.py).
MAX_CYCLE_DAYS = _recurrence.MAX_CYCLE_DAYS


def cadence_too_long(frequency: str | None, interval) -> bool:
    """True when `frequency`/`interval` repeats less often than once every
    MAX_CYCLE_DAYS (or the interval is not a usable count)."""
    try:
        iv = int(interval or 1)
    except (TypeError, ValueError, OverflowError):
        return True
    return budget._cycle_days({"frequency": frequency or "MONTHLY",
                               "interval": iv}) > MAX_CYCLE_DAYS


# The figure a 52-week / 365-day year gave before PER_YEAR moved to the mean
# year — what every bill saved before that change still stores.
_OLD_PER_YEAR = {"DAILY": 365.0, "WEEKLY": 52.0}


def restated_monthly(amount, monthly, raw: dict | None):
    """A stored monthly figure, restated to the mean-year rate when it is
    exactly what the old 52-week / 365-day year gave for this bill's cycle.
    Anything else — a monthly bill, a hand-set figure, a figure already at
    the new rate — comes back unchanged. A restore applies this to the
    bills an archive carries, as migration 183 applied it once to stored
    rows: the budget's expected income sums the stored column while the
    Bills headline recomputes it, so an old-rate figure makes the two
    disagree for every weekly or daily bill."""
    try:
        rec = raw.get("recurrence") if isinstance(raw, dict) else None
        rec = rec if isinstance(rec, dict) else {}
        freq = str(rec.get("frequency") or "").upper()
        if freq not in _OLD_PER_YEAR or amount is None or monthly is None:
            return monthly
        iv = rec.get("interval")
        iv = 1 if iv in (None, "") else int(iv)
        if not 1 <= iv <= 99999:
            return monthly
        old_rate = float(amount) * _OLD_PER_YEAR[freq] / iv / 12.0
        if round(float(monthly), 2) != round(old_rate, 2):
            return monthly
        return round(_monthly(float(amount), freq, iv), 2)
    except (TypeError, ValueError, AttributeError):
        return monthly


# ---- canonical merchant ---------------------------------------------------

def _derive_merchant(conn, amount: float, *, match_tokens: set | None = None,
                     alias: str | None = None, min_hits: int = 2,
                     today: dt.date | None = None) -> str | None:
    """Derive a bill's canonical merchant match-key from the feed: the token
    INTERSECTION across the (amount-matched) recent transactions the bill
    currently matches — specific enough that a collider missing one token
    ('Oakmere' lacks 'water') is rejected, loose enough to absorb
    variants ('Oakmere Water' vs 'Oakmere Water District')."""
    today = today or localtime.household_day(conn)
    since = today - dt.timedelta(days=550)
    tol = DETECT_TOL(abs(amount))
    hits = []
    for r in conn.execute(
            # Raw descriptor on purpose, not the display name: the match key
            # this derives is compared against the bank's own text at match
            # time, so a canonical rename here would produce a key that
            # nothing in the feed contains.
            """SELECT COALESCE(merchant_name,'') m, COALESCE(name,'') n, amount
               FROM transactions WHERE removed=0 AND amount>0 AND date>=%s
               ORDER BY date, id""",
            (since,)).fetchall():
        if alias is not None:
            ok = alias in f"{r['m']} {r['n']}".lower()
        elif match_tokens:
            ok = match_tokens <= budget._tokens(f"{r['m']} {r['n']}")
        else:
            ok = False
        if ok and abs(r["amount"] - abs(amount)) <= tol:
            hits.append(budget._tokens(r["m"] or r["n"]))    # clean merchant tokens
    hits = [h for h in hits if h]
    if len(hits) < min_hits:
        return None
    common = set.intersection(*hits)
    return " ".join(sorted(common)) or None


def backfill_merchants(conn, aliases: dict | None = None,
                       today: dt.date | None = None) -> int:
    """Populate/refresh recurring.merchant for every active bill from the
    feed. Each bill's stored merchant is its own finder, so it self-updates.
    Returns rows updated."""
    aliases = {k.lower(): v.lower() for k, v in (aliases or {}).items()}
    n = 0
    for r in conn.execute(
            "SELECT id, payee, amount, merchant, raw FROM bills "
            f"WHERE active=1 AND amount<0 {_BILL_ORDER}").fetchall():
        payee = r["payee"] or ""
        # Envelope merchants are a deliberate user config (a monthly pool),
        # not an occurrence-amount finder — the derivation (which filters to
        # charges near the bill AMOUNT) can't reproduce them. Leave them.
        if as_dict(r["raw"]).get("bill_type") == "envelope":
            continue
        # Phrase merchants ('city water') and alternatives ('acme|acme co')
        # are deliberate manual pins the derivation can't reproduce — skip.
        if budget._merchant_phrase(r["merchant"]) or "|" in (r["merchant"] or ""):
            continue
        existing = budget._tokens(r["merchant"]) if r["merchant"] else None
        alias = aliases.get(payee.lower())
        # precise finders (an existing merchant key, or an alias) can seed off
        # a single charge; the loose nickname key needs >=2
        if existing:
            m = _derive_merchant(conn, r["amount"], match_tokens=existing,
                                 min_hits=1, today=today)
        elif alias:
            m = _derive_merchant(conn, r["amount"], alias=alias,
                                 min_hits=1, today=today)
        else:
            key = budget._key_token(payee)
            m = _derive_merchant(conn, r["amount"],
                                 match_tokens={key} if key else None, today=today)
        if m and m != r["merchant"]:
            conn.execute("UPDATE bills SET merchant=%s WHERE id=%s", (m, r["id"]))
            n += 1
    return n


# ---- manual management (dashboard + proposal apply) ----------------------


# Fee-shaped descriptor words: a processor's convenience fee, a landlord
# portal's service charge, a card surcharge — the small charge that rides
# with a payment and, unattached, reads as a $1 bill of its own.
FEE_WORDS = frozenset({"fee", "fees", "convenience", "conv", "process",
                       "processing", "service", "svc", "chg", "charge",
                       "surcharge", "portal"})
COMPANION_WINDOW_DAYS = 3
COMPANION_MAX_AMOUNT = 25.0      # a fee is small; above this it is its own bill


def companions_of(raw: dict | None) -> list[dict]:
    """The bill's companion charges — the fees that ride with a payment —
    normalised from `raw.companions`: each {"tokens": set, "label": str,
    "amount": float, "window_days": int}. Malformed entries are dropped,
    never raised on: the bill must still render."""
    out = []
    for c in (raw or {}).get("companions") or []:
        if not isinstance(c, dict):
            continue
        label = str(c.get("tokens") or c.get("label") or "").strip()
        toks = budget._tokens(label)
        try:
            amt = abs(float(c.get("amount") or 0))
        except (TypeError, ValueError):
            continue
        if not toks or not amt > 0:
            continue
        try:
            win = int(c.get("window_days", COMPANION_WINDOW_DAYS))
        except (TypeError, ValueError):
            win = COMPANION_WINDOW_DAYS
        out.append({"tokens": toks, "label": label, "amount": round(amt, 2),
                    "window_days": max(0, min(14, win))})
    return out


def fee_total(raw: dict | None) -> float:
    return round(sum(c["amount"] for c in companions_of(raw)), 2)


def amount_with_fees(amount: float, raw: dict | None) -> float:
    """What one payment of the bill charges: its amount plus the fees that
    ride with it, to the cent — the figure a bill row prints beside
    "incl. $X fee" (specs/shown-figures.md)."""
    return round(amount + fee_total(raw), 2)


def row_amount(amount: float, raw: dict | None,
               verdict: dict | None) -> float:
    """The figure a Bills row prints beside its name — the ONE decision,
    sent as the row's `amount_with_fees`.

    A bill prints what one payment charges (amount_with_fees). An income
    series prints the most recent deposit matched to it, to the cent
    (`last_match_amount` of its health verdict, _bill_health), because that
    is the figure Transactions shows for the same paycheck; with no matched
    deposit yet it prints its planned amount. Printing only: the planned
    amount stays the row's `amount`, and every plan figure reads that
    (specs/shown-figures.md)."""
    if (amount or 0) > 0:
        got = (verdict or {}).get("last_match_amount")
        if isinstance(got, (int, float)) and not isinstance(got, bool) \
                and got > 0:
            return round(float(got), 2)
        return round(float(amount), 2)
    return amount_with_fees(abs(amount or 0), raw)


def companion_matches(c: dict, text_tokens: set, amount: float) -> bool:
    """Does a ledger row look like this companion — its words present, its
    amount within a fee-sized tolerance (50¢ or 25%)."""
    return c["tokens"] <= text_tokens and companion_amount_fits(c, amount)


def companion_amount_fits(c: dict, amount: float) -> bool:
    """companion_matches' amount half alone: within a fee-sized tolerance
    (50¢ or 25%) of the companion's amount."""
    return abs(abs(amount) - c["amount"]) <= max(0.5, c["amount"] * 0.25)


def in_manual_grace(raw: dict, today: dt.date | None = None) -> bool:
    """True while a hand-set amount is protected from auto-drift (the user's
    number wins for GRACE_DAYS; after that the ledger median resumes)."""
    ts = raw.get("manual_edited_at")
    if not ts:
        return False
    # A raw dict names no household, so there is no zone to ask here: every
    # caller inside the engine passes the day its pass is running for, which
    # is the household's. The fallback is the last resort for a caller that
    # has neither.
    today = today or dt.date.today()
    try:
        return (today - dt.date.fromisoformat(str(ts)[:10])).days < GRACE_DAYS
    except ValueError:
        return False


_in_manual_grace = in_manual_grace   # alias kept for older call sites


# The most bills a household may keep active. Every Today load, the hourly
# email sweep and the nightly pass expand every active bill into its
# occurrences and match each against the month's spending, so the cost of
# one request grows with this count (times ~30 for a daily bill). A real
# household keeps a few dozen; the ceiling sits far above that and far
# below the thousands that would let one household's saves exhaust the
# memory of a process every household shares.
MAX_ACTIVE_BILLS = 300

TOO_MANY_BILLS = (f"a household can keep at most {MAX_ACTIVE_BILLS} active "
                  "bills — archive one you no longer pay first")


def active_bill_count(conn) -> int:
    return conn.execute(
        "SELECT count(*) AS n FROM bills WHERE active=1").fetchone()["n"]


def lock_active_bills(conn) -> None:
    """Serialize the writes that can add an active bill, per household.

    The ceiling is a count read before an insert; two saves both reading
    one below the limit would both pass. A transaction-scoped lock keyed
    on the tenant makes the second wait for the first to commit, so it
    counts the first one's bill. Taken before any row lock, in every path
    that checks the ceiling, so the order is always the same."""
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('bills-active'), hashtext("
        "    coalesce(current_setting('app.tenant_id', true), '')))")


# The raw keys save_bill decides on every save: each is set, carried or
# cleared below by the save's own rule. Every other key on the bill is
# carried forward untouched.
_SAVE_OWNS = frozenset((
    "source", "bill_type", "dueOn", "envelope_months", "lastDueOn",
    "recurrence", "lock_amount", budget.SCHEDULED_SINCE_KEY, "archived_by",
    "archive_withdrew", "amount_set_on", "amount_history", "show_today",
    "match_category", "txn_category", "companions", "manual_edited_at",
    "merchant_refs", "merchant_names", "merchant_pinned", "merchant_offered",
    "merchant_merges"))


def save_bill(conn, *, payee: str, amount: float, bill_type: str = "occurrence",
              frequency: str | None = None, interval: int = 1,
              next_due: str | dt.date | None = None, category: str | None = None,
              source: str = "manual", last_seen: str | dt.date | None = None,
              by_month_day: int | list[int] | None = None,
              income: bool = False,
              merchant: str | None = None,
              manual_touch: bool | None = None,
              show_today: bool | None = None,
              match_category: bool | None = None,
              txn_category: str | None = None,
              companions: list[dict] | None = None,
              merchants: list[str] | None = None,
              revive: bool = False) -> str:
    """Insert or replace one bill. `amount` in positive dollars (sign applied
    here: bills negative, income positive).

    Raises ValueError on a non-positive amount (a $0 bill is invisible to
    every amount<0/amount>0 filter and gets corrupted by drift) and on a slug
    collision with a DIFFERENT payee (the upsert would silently delete the
    other bill).

    `show_today` pins the bill as a card on the Today page and in the daily
    email; `match_category` (envelope bills) also counts rows whose effective
    category equals the bill's `category` toward the pool — for pools like a
    hobby budget whose spend arrives from many merchants. Both are
    tri-state: None keeps whatever the bill already has (machine paths and
    partial edits must not strip a hand-set pin).

    `txn_category` is the TRANSACTION category the bill stamps on the rows
    it matches (see apply_txn_categories) — for a merchant that is not one
    thing: a store that sells both a membership and one-off purchases has
    dues and shopping under one name, and a merchant rule cannot say both.
    None keeps the current value; "" clears it; a name sets it.

    `by_month_day`: a list IS the monthly rule's days, replacing whatever it
    had, and the only thing that does. A single day, or none, on a bill due
    on several days of the month keeps that rule: most forms show one date
    at a time, and a save through them must not drop the other payday. A
    bill on several days always has its due date on one of them, so a date
    off the rule lands on the rule's next day on or after it. The doors a
    person types into refuse such a date first (due_off_rule).

    `companions` are the fees that ride with this bill's payment (see
    companions_of): a list replaces the set, None keeps it, [] clears it.
    The bill's `amount` stays the main charge; cap, health, Today and the
    email add the fees on top ("incl. $1 fee").

    An edit keeps an archived bill archived. Archiving takes a bill out of
    the plan, Today and the email, and an edit that lands after it (a Save
    still in flight, another member's stale form, a machine proposal
    approved from a stale list) must not quietly put it back. `revive` is
    the explicit ask to restore it with the save."""
    if not float(amount) > 0:
        raise ValueError("bill amount must be positive dollars")
    if cadence_too_long(frequency, interval):
        raise ValueError("bill cadence is longer than twenty years")
    own_claims = _claims_first(conn)
    with conn.transaction():
        if own_claims:
            hold_bill_claims(conn)
        lock_active_bills(conn)
        # Read-modify-write under the row lock: the new raw carries values
        # forward from the old one (lock_amount, anchors, companions), so two
        # concurrent saves without the lock would let the later writer revert
        # the earlier one's fields with no conflict signalled to either.
        other = conn.execute("SELECT payee, merchant, raw, amount, active "
                             "FROM bills WHERE id=%s FOR UPDATE",
                             (_slug(payee),)).fetchone()
        if other is not None and (other["payee"] or "") != payee:
            raise ValueError(f"name collides with existing bill '{other['payee']}'")
        # Only a save that ADDS an active bill — a new one, or bringing an
        # archived one back — is held to the ceiling; an edit of a bill
        # already counted never is, so a household at the limit can still
        # fix what it has.
        adds_active = other is None or (revive and not other["active"])
        if adds_active and active_bill_count(conn) >= MAX_ACTIVE_BILLS:
            raise ValueError(TOO_MANY_BILLS)
        prev_merchant = other["merchant"] if other is not None else None
        if merchant is not None:
            prev_merchant = merchant.strip().lower() or None
        # the upsert would wipe manual raw flags — carry lock_amount forward
        prev_raw = as_dict(other["raw"]) if other is not None else {}
        # both stamps below are CALENDAR days the household reads back on
        # its own pages (the grace window, the drift anchor), so they are
        # dated where the household lives, not where the container runs
        today = localtime.household_day(conn)
        amount = abs(float(amount)) * (1 if income else -1)
        interval = max(1, int(interval or 1))
        next_due_d = as_date(next_due)
        # whether this save moves the due date: one left out, or the stored
        # one sent back, does not
        moved = (next_due_d is not None
                 and next_due_d != stored_date(prev_raw.get("dueOn")))
        # No due date supplied → the bill KEEPS the one it has. An amount-only
        # edit (the attention queue's Accept) must not null due_on: that drops
        # the bill out of the monthly plan and the Today card, and nothing
        # ever recomputes a null due date.
        if next_due_d is None and prev_raw.get("dueOn"):
            next_due_d = stored_date(prev_raw.get("dueOn"))
        if bill_type == "envelope":
            # `interval` is the pool's length in months — 1 (the classic
            # monthly pool) or 12 (an annual pool for lumpy yearly costs). `amount`
            # is the pool for that PERIOD, so the plan/forecast share is the pool
            # spread over its months; at interval=1 that is the amount itself.
            env_months = 12 if int(interval or 1) >= 12 else 1
            frequency, next_due_d = "ENVELOPE", None
            monthly = amount / env_months
            recurrence: dict = {}
        elif not frequency or frequency.upper() in ("", "ONE_TIME"):
            frequency, monthly = None, amount
            recurrence = {}
        else:
            monthly = _monthly(amount, frequency, interval)
            recurrence = {"frequency": (frequency or "MONTHLY").upper(),
                          "interval": interval}
            if recurrence["frequency"] == "MONTHLY":
                # no new due date → keep the day the bill already has: its
                # stored date is that day clamped into its month (a bill due
                # on the 31st reads the 30th in November), so an amount-only
                # edit that took the day from the date would move the bill
                # for good. raw can arrive verbatim from a restore ZIP — a
                # malformed anchor is treated as absent, never a crash
                kept = _recurrence.month_days(prev_raw.get("recurrence"))
                day = None if isinstance(by_month_day, list) else (
                    by_month_day or (_kept_day(kept, next_due_d)
                                     if kept and not moved
                                     else next_due_d.day if next_due_d
                                     else kept[0] if kept else 1))
                recurrence["byMonthDay"] = _monthly_rule_days(
                    by_month_day, day, interval, prev_raw.get("recurrence"))
                # the one definition of a rule (recurrence.clean): a day an
                # offer or a restored rule carried in is held to it before
                # anything reads it
                recurrence = _recurrence.clean(recurrence)
                on_days = budget.monthly_rule_days(recurrence)
                monthly = (_monthly(amount, frequency, interval)
                           * max(1, len(on_days)))
                if on_days:
                    start = next_due_d or today
                    next_due_d = (_next_occurrence(recurrence, start, start)
                                  or next_due_d)
            elif recurrence["frequency"] == "YEARLY" and next_due_d:
                recurrence["byMonth"] = [next_due_d.month]
        # The new raw starts from the old one less the keys this save
        # decides (_SAVE_OWNS), so a key some other writer keeps on the bill
        # (a merge's undo notes, a newer build's field, a restore's) is never
        # dropped by an edit that knew nothing of it.
        raw = {k: v for k, v in prev_raw.items() if k not in _SAVE_OWNS}
        raw |= {"source": source, "bill_type": bill_type,
               "dueOn": next_due_d.isoformat() if next_due_d else None,
               **({"envelope_months": env_months} if bill_type == "envelope" else {}),
               # lastDueOn=None floors a brand-new series at its first due date;
               # detected series pass their last observed hit
               "lastDueOn": (stored_date(last_seen).isoformat()
                             if stored_date(last_seen) else None),
               "recurrence": _recurrence.clean(recurrence)}
        if prev_raw.get("lock_amount"):
            raw["lock_amount"] = True
        # the first day the bill counts as part of the schedule: an edit
        # never moves it (filled below for a bill that has none)
        if budget.scheduled_since(prev_raw, None) is not None:
            raw[budget.SCHEDULED_SINCE_KEY] = prev_raw[
                budget.SCHEDULED_SINCE_KEY]
        # an edit to an archived bill leaves it archived (the upsert keeps
        # `active`), so it keeps the marks saying who archived it and which
        # offers that withdrew; reviving it is lifting the archive
        if not revive:
            for mark in ("archived_by", "archive_withdrew"):
                if prev_raw.get(mark):
                    raw[mark] = prev_raw[mark]
        # when this amount became the bill's amount — the drift check only
        # counts occurrences after it (see _maintain_bills). For a detected
        # series that is the last hit the amount was read from (last_seen);
        # for a hand-entered bill, today.
        prev_amt = abs(other["amount"] or 0) if other is not None else None
        if prev_amt is None or abs(prev_amt - abs(amount or 0)) > 0.005 \
                or not prev_raw.get("amount_set_on"):
            raw["amount_set_on"] = (stored_date(last_seen).isoformat()
                                    if stored_date(last_seen)
                                    else today.isoformat())
        else:
            raw["amount_set_on"] = prev_raw["amount_set_on"]
        # The amounts the bill was paid at before this one, each with the
        # day it stopped applying: a price change must not turn the months
        # paid at the old price into unmatched spending (budget.
        # bill_amount_bands reads this on every matcher). Carried forward
        # on every save, appended to when the amount really changes.
        hist = budget.amount_history_of(prev_raw)
        if (prev_amt is not None and prev_amt > 0
                and abs(prev_amt - abs(amount or 0)) > 0.005):
            hist.append({"amount": round(prev_amt, 2),
                         "until": today.isoformat()})
        hist = hist[-budget.AMOUNT_HISTORY_MAX:]
        if hist:
            raw["amount_history"] = hist
        for flag, val in (("show_today", show_today),
                          ("match_category", match_category)):
            if val if val is not None else prev_raw.get(flag):
                raw[flag] = True
        tc = (prev_raw.get("txn_category") if txn_category is None
              else txn_category.strip())
        if tc and isinstance(tc, str):
            raw["txn_category"] = tc
        comps = (prev_raw.get("companions") if companions is None else companions)
        comps = [{"tokens": c["label"], "amount": c["amount"],
                  "window_days": c["window_days"]}
                 for c in companions_of({"companions": comps})]
        if comps:
            raw["companions"] = comps
        # hand edits win over drift for GRACE_DAYS; machine paths carry the
        # previous stamp forward untouched
        if manual_touch or (manual_touch is None and source == "manual"):
            raw["manual_edited_at"] = today.isoformat()
        elif prev_raw.get("manual_edited_at"):
            raw["manual_edited_at"] = prev_raw["manual_edited_at"]
        # the bill's identity — the merchants it pays, by display name.
        # Given: the person's list. Absent: carried forward; and a bill
        # that has none yet is bootstrapped from the ledger, so a bill
        # made from a merchant page matches by identity from its first
        # day and text is the rule only while the ledger shows nothing.
        if merchants is not None:
            ident = _identity(conn, merchants)
            # the person's own list, empty included: the nightly pass may
            # offer additions but never silently refills it from the ledger
            raw["merchant_pinned"] = True
        elif "merchant_refs" in prev_raw or "merchant_names" in prev_raw:
            ident = _identity(conn, budget.bill_refs(prev_raw))
            if prev_raw.get("merchant_pinned"):
                raw["merchant_pinned"] = True
        else:
            found = budget.bill_displays(
                conn, [{"payee": payee, "merchant": prev_merchant}]
            ).get(payee, frozenset())
            ident = _identity(conn, attachable(conn, payee, prev_merchant, found),
                              backed_only=True)
        if (merchants is None and not ident["merchant_refs"]
                and prev_raw.get("merchant_offered")):
            # the nightly is holding this bill at an empty identity while an
            # offer waits on the person (reconcile_bill_merchants). An edit
            # that settles neither must not drop the mark — the upsert
            # rebuilds raw, and losing it would put the bill back on text
            raw["merchant_offered"] = True
        if merchants is None and prev_raw.get("merchant_merges"):
            # the notes a merge's undo reads: only the person's own list
            # (merchants given) answers them, never an amount or date edit
            raw["merchant_merges"] = prev_raw["merchant_merges"]
        raw.update(ident)
        conn.execute(
            """INSERT INTO bills (id, type, payee, amount, frequency,
                   monthly_amount, due_on, category, account_id, is_completed,
                   active, synced_at, raw, merchant, created_on)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NULL,0,1,now(),%s,%s,%s)
               ON CONFLICT (tenant_id, id) DO UPDATE SET
                   type=EXCLUDED.type, payee=EXCLUDED.payee,
                   amount=EXCLUDED.amount, frequency=EXCLUDED.frequency,
                   monthly_amount=EXCLUDED.monthly_amount, due_on=EXCLUDED.due_on,
                   category=EXCLUDED.category,
                   is_completed=CASE WHEN %s THEN 0 ELSE bills.is_completed END,
                   active=CASE WHEN %s THEN 1 ELSE bills.active END,
                   synced_at=now(), raw=EXCLUDED.raw, merchant=EXCLUDED.merchant""",
            (_slug(payee), "INCOME" if income else "BILL", payee, amount,
             _alias(frequency, interval) if bill_type != "envelope" else "ENVELOPE",
             monthly, next_due_d, category, jsonb(raw), prev_merchant,
             # the household's day the bill was set up; an edit keeps it
             # (the update leaves the column alone)
             today, bool(revive), bool(revive)))
        if revive:
            _release_withdrawn(conn, prev_raw)
        if not income and budget.scheduled_since(raw, None) is None:
            # a new bill starts at its earliest payment in the ledger; with none yet it reads as starting at its first
            # due date until the nightly finds one. Inside a batch
            # (starts_filled_once) the batch fills every start in one
            # ledger read when it ends.
            held = _HELD_STARTS.get()
            if held is not None and held[0] is conn:
                held[1].append(payee)
            else:
                _fill_starts_best_effort(conn, [payee], today)
        return _slug(payee)


# The loan a bill pays down, kept in the bill's own document so every save,
# export and restore carries it (specs/debt-plan.md, "A bill that pays a
# loan faster is believed"). Not `bills.account_id`: that column means the
# account the bill is paid FROM.
LOAN_LINK_KEY = "loan_account_id"
LOAN_LINK_REFUSED = "a bill can only pay down an open loan in this household"
# a link to a loan whose account a reconnect, a restore or another edit
# holds right now
LOAN_LINK_MOVING = ("this loan's account is being changed right now — save "
                    "again in a moment")
# the dollars of each payment that go to the loan itself, as the household
# states them: nothing in the data separates principal from escrow
LOAN_PART_KEY = "loan_part"
LOAN_PART_REFUSED = ("the part of each payment that goes to the loan is "
                     "more than $0 and at most the bill's amount")


# of several bills naming one loan, the household's answer on the Debt
# page (specs/debt-plan.md, "Two bills that name one loan"): {"same":
# true (the same payment as the others) | false (a separate one),
# "bills": the sorted uids of the set the answer was given for}; absent:
# not said
LOAN_SAME_KEY = "loan_same_payment"


def loan_choices(conn, cfg: dict | None = None) -> list[dict]:
    """The loans a bill may name: accounts of type loan in the Debt page's
    scope (this household, this entity view, not excluded, not a linked
    twin), not removed, with a balance (none is a closed lineage). The
    write refuses anything else and the read ignores it."""
    from .forecast import CARD_SCOPE_SQL
    cfg = cfg if cfg is not None else budget.load_config(conn)
    return [dict(r) for r in conn.execute(
        f"""SELECT a.id, COALESCE(a.display_name, a.name) AS name, a.mask,
                   a.subtype
            FROM accounts a
            WHERE a.type = 'loan' AND a.user_removed_at IS NULL
              AND a.balance_current IS NOT NULL
              {CARD_SCOPE_SQL}
            ORDER BY name, a.id""",
        (budget.excluded_account_ids(cfg),)).fetchall()]


def loan_link_of(raw) -> str | None:
    """The account id a bill's document names as the loan it pays, or None
    (a restored or hand-edited value that is not an id reads as no link)."""
    v = raw.get(LOAN_LINK_KEY) if isinstance(raw, dict) else None
    return v if isinstance(v, str) and v else None


def loan_part_of(raw) -> float | None:
    """The dollars of each payment the household says go to the loan
    itself (not escrow, tax or insurance), or None when it has not said —
    a value that is not a positive finite number reads as not said."""
    v = raw.get(LOAN_PART_KEY) if isinstance(raw, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) and v > 0 else None


def loan_same_of(raw) -> tuple[bool, tuple[str, ...]] | None:
    """The household's answer on this bill and the bills it was given
    for — (True: the same payment as the others | False: a separate one,
    the sorted uids of the set answered) — or None when it has not said
    (anything but that shape reads as not said)."""
    v = raw.get(LOAN_SAME_KEY) if isinstance(raw, dict) else None
    if not isinstance(v, dict) or not isinstance(v.get("same"), bool):
        return None
    ids = v.get("bills")
    if (not isinstance(ids, list) or not ids
            or not all(isinstance(u, str) for u in ids)):
        return None
    return v["same"], tuple(sorted(ids))


def set_loan_same(conn, account_id: str, uids: list[str],
                  same: bool | None) -> int:
    """Write (or, with None, take back) the same-payment answer on the
    bills with these uids, with the set it is given for; the caller
    (debt.answer_same_payment) decides which bills the answer is about.
    Only a bill that names `account_id` as its loan when the write lands
    takes it: one re-pointed meanwhile is left alone."""
    if same is None:
        return conn.execute(
            "UPDATE bills SET raw = raw - %s WHERE uid::text = ANY(%s) "
            "AND raw->>%s = %s",
            (LOAN_SAME_KEY, list(uids), LOAN_LINK_KEY, account_id)).rowcount
    return conn.execute(
        "UPDATE bills SET raw = jsonb_set(COALESCE(raw, '{}'::jsonb), %s, "
        "%s::jsonb) WHERE uid::text = ANY(%s) AND raw->>%s = %s",
        ([LOAN_SAME_KEY], jsonb({"same": bool(same), "bills": sorted(uids)}),
         list(uids), LOAN_LINK_KEY, account_id)).rowcount


def set_loan_link(conn, payee: str, account_id: str | None,
                  loan_part: float | None = None) -> None:
    """Name (or, with None, clear) the loan this bill pays down, and how
    much of each payment goes to the loan itself (None: not said — the
    Debt page then does not use the link). Clearing the link clears the
    part; clearing it or naming another loan drops the same-payment
    answer, which was about the old loan's bills. Raises ValueError for an account that is not one of
    loan_choices, for a bill that is income or an envelope, and for a
    part that is not between $0 and the bill's amount."""
    row = conn.execute("SELECT amount, raw FROM bills WHERE id = %s",
                       (_slug(payee),)).fetchone()
    if row is None:
        raise ValueError("no such bill")
    if account_id is None:
        conn.execute(
            "UPDATE bills SET raw = raw - %s - %s - %s WHERE id = %s",
            (LOAN_LINK_KEY, LOAN_PART_KEY, LOAN_SAME_KEY, _slug(payee)))
        return
    raw = as_dict(row["raw"])
    if (row["amount"] or 0) >= 0 or raw.get("bill_type") == "envelope":
        raise ValueError("only a bill that is paid out can pay down a loan")
    # The link is a string in raw that no foreign key reaches, so the
    # account is held here as a key would hold it (FOR KEY SHARE, which a
    # reconnect's or a restore-merge's FOR UPDATE waits for: the move then
    # carries the link once this commits). Only TRIED: this save already
    # holds the bill a move updates after its account, so waiting here
    # could close a cycle; a loan mid-move refuses the save instead.
    import psycopg
    try:
        with conn.transaction():
            conn.execute("SELECT 1 FROM accounts WHERE id = %s "
                         "FOR KEY SHARE NOWAIT", (account_id,))
    except psycopg.errors.LockNotAvailable:
        raise ValueError(LOAN_LINK_MOVING) from None
    if account_id not in {c["id"] for c in loan_choices(conn)}:
        raise ValueError(LOAN_LINK_REFUSED)
    if loan_part is not None and not (
            math.isfinite(loan_part)
            and 0 < loan_part <= abs(row["amount"]) + 0.005):
        raise ValueError(LOAN_PART_REFUSED)
    conn.execute(
        "UPDATE bills SET raw = jsonb_set(COALESCE(raw, '{}'::jsonb) - %s, "
        "%s, to_jsonb(%s::text)) WHERE id = %s",
        (LOAN_PART_KEY, [LOAN_LINK_KEY], account_id, _slug(payee)))
    if loan_part is not None:
        conn.execute(
            "UPDATE bills SET raw = jsonb_set(raw, %s, to_jsonb(%s::float8)) "
            "WHERE id = %s",
            ([LOAN_PART_KEY], round(float(loan_part), 2), _slug(payee)))
    if loan_link_of(raw) != account_id:
        conn.execute("UPDATE bills SET raw = raw - %s WHERE id = %s",
                     (LOAN_SAME_KEY, _slug(payee)))


# the batch of saves whose starts are filled once, at its end
# (starts_filled_once): (the connection, the payees saved)
_HELD_STARTS: contextvars.ContextVar = contextvars.ContextVar(
    "bill_starts_held", default=None)


def _fill_starts_best_effort(conn, payees, today=None) -> None:
    """The saves stand whatever the ledger read does."""
    try:
        with conn.transaction():
            fill_scheduled_since(conn, payees=payees, today=today)
    except Exception:                                  # noqa: BLE001
        log.warning("scheduled_since for saved bills failed", exc_info=True)


@contextlib.contextmanager
def starts_filled_once(conn):
    """Many saves on `conn` (the setup wizard's approve-all, the demo seed)
    fill their new bills' starts in ONE ledger read when the block ends,
    instead of one full-ledger read per bill. A save alone fills its own
    start as before. A failed block fills nothing: the nightly does. A
    block inside another on the same connection is part of it."""
    outer = _HELD_STARTS.get()
    if outer is not None and outer[0] is conn:
        yield
        return
    payees: list[str] = []
    token = _HELD_STARTS.set((conn, payees))
    try:
        yield
    finally:
        _HELD_STARTS.reset(token)
    if payees:
        _fill_starts_best_effort(conn, list(dict.fromkeys(payees)))


def fill_scheduled_since(conn, payees: list[str] | None = None, *,
                         today: dt.date | None = None) -> int:
    """Store `scheduled_since` (budget.SCHEDULED_SINCE_KEY) on active
    spending bills and envelopes: the day of each one's earliest payment
    in the ledger (budget.schedule_first_payments — the matchers
    month_status pays bills by).

    The nightly (`payees` None) reads every such bill again, in one ledger
    read for all of them, and a start only ever moves EARLIER: history
    that arrives after the bill was saved (a bank's historical backfill, a
    statement import, another institution linked) pulls it back, and
    nothing moves it later. A value that does not read as a date is
    replaced. A bill never paid is left without one, so a later night
    finds its run once the history has arrived; meanwhile it reads as
    starting at its first due date (budget.scheduled_since's floor).

    With `payees` (save_bill, a batch of saves) only those of them that
    have no start yet are read; an edit keeps the stored start. Returns
    how many bills it wrote (specs/honest-figures.md, "Months before any
    bill are unsplit")."""
    key = budget.SCHEDULED_SINCE_KEY
    stored: dict[str, dt.date | None] = {}
    for r in conn.execute(
            "SELECT payee, raw FROM bills WHERE amount < 0 AND active = 1"
            ).fetchall():
        raw = as_dict(r["raw"])
        have = budget.scheduled_since(raw, None)
        if have is None and raw.get(key) is not None:
            log.warning("bill %r: scheduled_since %r does not read as a "
                        "date; reading it again from the ledger",
                        r["payee"], raw.get(key))
        if payees is None or (have is None and r["payee"] in payees):
            stored[r["payee"] or ""] = have
    if not stored:
        return 0
    cfg = budget.load_config(conn)
    excluded = budget.excluded_account_ids(cfg)
    first = budget.ledger_start(conn, excluded)
    if first is None:
        return 0
    today = today or localtime.household_day(conn)
    # the nightly matches every bill together, as month_status does, so a
    # charge two bills could claim goes where the month would put it; a
    # save matches only its own bills, which keeps a person's Save to one
    # ledger read
    occ_bills = budget._recurring_bills_load(
        conn, cfg.get("occurrence_caps"), None, False)
    envelopes = budget._envelope_bills_load(conn, None)
    if payees is not None:
        occ_bills = [b for b in occ_bills if b["payee"] in stored]
        envelopes = [e for e in envelopes if e["payee"] in stored]
        if not occ_bills and not envelopes:
            return 0
    rows = budget._spend_rows(conn, first, today + dt.timedelta(days=1),
                              excluded=excluded, slim=True)
    starts = budget.schedule_first_payments(rows, occ_bills, envelopes, today)
    written = 0
    for payee in sorted(stored):
        since = starts.get(payee)
        have = stored[payee]
        if since is None or (have is not None and since >= have):
            continue
        # re-checked in the statement: a start another writer stored in
        # the meantime is replaced only by an earlier one
        written += conn.execute(
            """UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb)
                      || jsonb_build_object(%s::text, %s::text)
                WHERE payee = %s AND amount < 0 AND active = 1
                  AND CASE WHEN jsonb_typeof(raw -> %s) = 'string'
                            AND pg_input_is_valid(raw ->> %s, 'date')
                           THEN (raw ->> %s)::date > %s::date
                           ELSE true END""",
            (key, since.isoformat(), payee, key, key, key,
             since.isoformat())).rowcount
    return written


# The household settings that name a bill by its payee string: the
# budget-disabled list, the per-occurrence cap, and the dismissed fit hint
# and health pill. A rename moves every one of them; a purge drops them.
PAYEE_KEYED_CONFIG = ("disabled_bills", "occurrence_caps",
                      "dismissed_hints", "dismissed_health")


def move_payee_config(cfg: dict, old: str, new: str) -> bool:
    """Re-key every PAYEE_KEYED_CONFIG entry for `old` to `new` in place."""
    changed = False
    for key in PAYEE_KEYED_CONFIG:
        val = cfg.get(key)
        if isinstance(val, list) and old in val:
            cfg[key] = [new if p == old else p for p in val]
            changed = True
        elif isinstance(val, dict) and old in val:
            val[new] = val.pop(old)
            changed = True
    return changed


def drop_payee_config(cfg: dict, payee: str) -> bool:
    """Remove every PAYEE_KEYED_CONFIG entry for `payee`; an emptied key
    is dropped from the document."""
    changed = False
    for key in PAYEE_KEYED_CONFIG:
        val = cfg.get(key)
        if isinstance(val, list) and payee in val:
            val = [p for p in val if p != payee]
        elif isinstance(val, dict) and payee in val:
            val = {k: v for k, v in val.items() if k != payee}
        else:
            continue
        changed = True
        if val:
            cfg[key] = val
        else:
            cfg.pop(key, None)
    return changed


def rename_bill(conn, old: str, new: str) -> int:
    """Rename in place (id is the payee slug). Matching is driven by
    `merchant` (preserved), so a rename never changes what a bill matches.
    Returns 0 if the target name/slug is taken.

    Everything that points at the bill by NAME moves with it, in one
    transaction: a rename either takes all of them or none. Renaming is a
    display change, so nothing that was actionable before it may stop being
    actionable after it."""
    own_claims = _claims_first(conn)
    if conn.execute("SELECT 1 FROM bills WHERE (payee=%s OR id=%s) AND payee!=%s",
                    (new, _slug(new), old)).fetchone():
        return 0
    with conn.transaction():
        if own_claims:
            hold_bill_claims(conn)
        # The bill-ceiling lock before the settings row this rename takes
        # last: the save that follows a rename in the same transaction
        # (the bill editor's Save) asks for the ceiling lock, and a restore
        # holds the ceiling lock while it waits for the settings row, so a
        # rename that held the row first and then waited for the ceiling
        # closed a cycle with it and Postgres killed one of the two.
        lock_active_bills(conn)
        # Lock order matches apply_proposal — its proposal row first, then
        # the bill (the attach branch locks its host): a rename taking the
        # bill first and then touching the same pending proposals could
        # deadlock against an approval running the other way round.
        conn.execute(
            "SELECT id FROM bill_proposals WHERE status='pending' AND "
            "(payee=%s OR (kind IN ('attach','merchant') "
            "AND evidence->>'bill_payee'=%s)) FOR UPDATE", (old, old))
        n = conn.execute(
            "UPDATE bills SET id=%s, payee=%s, synced_at=now() WHERE payee=%s",
            (_slug(new), new, old)).rowcount
        if n:
            # the bill's category marks follow the bill (its id is the slug)
            conn.execute(
                "UPDATE manual_categories SET bill_id=%s WHERE bill_id=%s",
                (_slug(new), _slug(old)))
            # Proposals name their bill by PAYEE STRING — there is no
            # bill_id FK — so a rename that leaves them behind strands
            # them: a pending one can never be approved ("bill '<old>' no
            # longer exists"), and a decided one stops being read back —
            # the rejection memory and the approved-removal check look a
            # decision up by the bill's CURRENT name, so a turned-down
            # price change was offered again every cycle. Every offer
            # moves, decided ones too, as the card-number migration moves
            # them.
            conn.execute("UPDATE bill_proposals SET payee=%s WHERE payee=%s "
                         "AND COALESCE(kind,'') NOT IN ('attach','merchant')",
                         (new, old))
            # kind='attach' (a fee) and kind='merchant' (a merchant to
            # join the identity) are the shapes whose `payee` is the
            # thing's OWN label: the bill they would join is named in the
            # evidence, and only that moves.
            conn.execute(
                "UPDATE bill_proposals SET evidence = evidence || %s::jsonb "
                "WHERE kind IN ('attach','merchant') "
                "AND jsonb_typeof(evidence) = 'object' "
                "AND evidence->>'bill_payee' = %s",
                (jsonb({"bill_payee": new}), old))
            # The settings blob keys several things by PAYEE STRING (see
            # PAYEE_KEYED_CONFIG), so a rename that commits before they move
            # leaves a window in which the bill's name and the config's name
            # disagree: the nightly pass watches a paused bill, the budget
            # counts a bill the person excluded, a dismissed hint comes
            # back. Moving them under the rename's own transaction means no
            # reader can ever see the halves apart. The settings lock is
            # taken LAST, after the bill's own rows, so the order is the
            # same on every path that holds both.
            with budget.config_txn(conn) as cfg:
                move_payee_config(cfg, old, new)
    return n


def _bill_row_matcher(payee, merchant, amount, raw, ids=None):
    """(matches(text, amt, merchant_id=None) -> bool) for one bill — the
    ledger's own rule, the ⟳ pill's and the history page's ✓: the row's
    merchant is one of the bill's (`ids`, see budget.bill_merchant_ids;
    its text tokens only for a bill with no identity) AND the amount is
    inside the bill's tolerance (an envelope takes any spend row on its
    merchant; an income series takes inflows)."""
    key = budget._key_token(payee)
    btype = raw.get("bill_type", "occurrence")
    income = (amount or 0) > 0
    bands = budget.bill_amount_bands(amount, raw)
    match = budget.merchant_matcher(merchant, key, ids)

    def ok(text: str, amt: float, merchant_id: str | None = None,
           date=None) -> bool:
        if not match(text, None, merchant_id):
            return False
        if btype == "envelope":
            return amt > 0
        return ((amt < 0 if income else amt > 0)
                and budget.amount_fits(bands, amt, date))
    return ok


def apply_txn_categories(conn, *, bill_id: str | None = None,
                         days: int | None = None) -> dict:
    """Stamp each bill's transaction category on the rows it matches, and
    take it back off rows it no longer should be on.

    The write is a category_override recorded in manual_categories WITH the
    bill's id, so: a person's own correction (bill_id NULL) is never
    touched — enforced IN THE WRITE, not only in the read that precedes it,
    because a correction that lands between this pass's scan and its write
    must still win (the scan is a snapshot; the write is the truth); when
    the bill's category changes, is cleared, or the bill is archived, its
    marks are reverted (override → NULL, the row falls back to the merchant
    rule / aggregator); and re-running is idempotent. Runs on save (that
    bill), after every sync (recent rows — `days`) and in the nightly pass
    (everything), so a new charge is categorized within the hour like
    everything else.

    Only ever the bill's own HOUSEHOLD rows: a merchant that is several
    things is the whole reason this exists, so the merchant rule is
    deliberately NOT taught, and business-entity money — which bills do
    not budget — is never restamped into a Schedule C bucket. When two
    bills both match a charge, the closer amount wins, deterministically,
    so a row's category cannot flip between nightly runs on SQL row order.
    `bill_id` narrows the pass to one bill; None does them all."""
    stats = {"applied": 0, "reverted": 0, "bills": 0}
    q = "SELECT id, payee, merchant, amount, active, raw FROM bills"
    args: list = []
    if bill_id:
        q += " WHERE id=%s"; args.append(bill_id)
    q += " ORDER BY id"
    bills = conn.execute(q, args).fetchall()
    keep = _kept_categories(bills)
    with conn.transaction():
        # 1. revert marks that no longer belong: bill gone/archived/cleared,
        #    or the bill's category changed (the mark carries the old one)
        if bill_id:
            stale = conn.execute(
                "SELECT transaction_id, category FROM manual_categories "
                "WHERE bill_id=%s", (bill_id,)).fetchall()
        else:
            stale = conn.execute(
                "SELECT transaction_id, category, bill_id FROM manual_categories "
                "WHERE bill_id IS NOT NULL").fetchall()
        # Every row this pass will write is locked once, in id order,
        # before any pin is touched: a person's edit (one row, a bulk
        # selection, a mailed tap) takes the row and then its pin, and a
        # pass taking the pin first deadlocked against it — losing its
        # whole stamp transaction, or the person's edit. The rows are
        # chosen first (reverts here, stamps after the ledger scan) and
        # locked together, so the pass's own lock order is one sorted run.
        # each revert carries the mark as scanned, (row, bill, category):
        # the write takes back only that mark, so one a bill's own save
        # stamped since (same row and bill, its new category) stays
        reverts = []
        for m in stale:
            bid = m["bill_id"] if not bill_id else bill_id
            if keep.get(bid) != m["category"]:
                reverts.append((m["transaction_id"], bid, m["category"]))
        if not keep:
            _lock_rows(conn, [t for t, _, _ in reverts])
            _revert_marks(conn, reverts, stats)
            return stats
        # 2. stamp the rows each kept bill matches. One ledger scan per
        #    pass, all bills tested against each row (there are tens of
        #    bills and tens of thousands of rows, not the other way round).
        matchers = []
        ids = budget.bill_merchant_ids(
            conn, [b for b in bills if b["id"] in keep])
        for b in bills:
            if b["id"] in keep:
                braw = as_dict(b["raw"])
                # a tie between two bills is broken by the distance to the
                # nearest amount each bill knows — its old prices included,
                # as the ledger matcher does — so a charge at one bill's
                # old price is not handed to the other for sitting nearer
                # its current one
                bands = budget.bill_amount_bands(b["amount"], braw)
                matchers.append((b["id"], keep[b["id"]],
                                 (lambda bands: lambda amt: budget.amount_gap(
                                     bands, amt))(bands),
                                 _bill_row_matcher(b["payee"], b["merchant"],
                                                   b["amount"], braw,
                                                   ids.get(b["payee"] or ""))))
                # the fees that ride with this bill's payment are the
                # bill's too — the $1 convenience charge beside the water
                # bill is water, not "general services"
                for c in companions_of(braw):
                    matchers.append((
                        b["id"], keep[b["id"]],
                        (lambda ref: lambda amt: abs(abs(amt) - ref))(
                            abs(float(c["amount"]))),
                        (lambda c: lambda text, amt, merchant_id=None, date=None:
                            amt > 0 and companion_matches(
                                c, budget._tokens(text), amt))(c)))
        stats["bills"] = len(matchers)
        since_sql, since_args = "", []
        if days is not None:
            since_sql = " AND t.date >= %s"
            since_args = [localtime.household_day(conn)
                          - dt.timedelta(days=days)]
        rows = conn.execute(
            f"""SELECT t.id, t.amount, t.date, t.category_override, t.override_source,
                      {budget.MATCH_PAYEE_SQL} AS raw_payee, t.name,
                      t.merchant_id::text AS merchant_id,
                      m.bill_id AS mark_bill, m.category AS mark_cat,
                      (m.transaction_id IS NOT NULL AND m.bill_id IS NULL) AS user_set
                 FROM transactions t
                 LEFT JOIN manual_categories m ON m.transaction_id = t.id
                WHERE t.removed = 0{budget.PERSONAL_ONLY_SQL}{since_sql}""",
            since_args).fetchall()
        from . import categories as _cats
        # the scan read the rows before the reverts above are written:
        # read each reverted row as it will stand once its mark is gone
        reverting = {t for t, _, _ in reverts}
        stamps = []
        for r in rows:
            if r["id"] in reverting:
                r = dict(r, mark_bill=None, mark_cat=None)
                if r["override_source"] == "bill":
                    r.update(category_override=None, override_source=None)
            if r["user_set"]:
                continue                       # a person's answer wins
            # nor does a bill's stamp overwrite an item match — the store's
            # own record of what was bought outranks a bill's blanket
            # category (its "Unmatched" is no record and yields)
            if not _cats.override_outranks(r["override_source"], "bill",
                                           r["category_override"]):
                continue
            text = budget.match_text(r["raw_payee"], r["name"])
            amt = r["amount"] or 0
            hits = [(gap(amt), bid, cat)
                    for bid, cat, gap, ok in matchers
                    if ok(text, amt, r["merchant_id"], r["date"])]
            if not hits:
                continue
            _, bid, cat = min(hits)            # closest amount, then id
            if r["mark_bill"] == bid and r["mark_cat"] == cat \
                    and r["category_override"] == cat:
                continue                       # already right
            # the mark the stamp may replace: the one scanned, or none for
            # a row whose mark this pass takes back first
            seen = ((None, None) if r["id"] in reverting
                    else (r["mark_bill"], r["mark_cat"]))
            stamps.append((r["id"], cat, bid, seen))
        _lock_rows(conn, reverting | {t for t, _, _, _ in stamps})
        _revert_marks(conn, reverts, stats)
        for tid, cat, bid, (seen_bill, seen_cat) in stamps:
            # Every write is a compare-and-write on what the pass read: the
            # bills were read before this transaction and the ledger scan
            # takes seconds, so the bill may have been archived or given
            # another category since (its own pass has already marked its
            # rows), and the row's mark may have moved. The stamp lands
            # only while the bill still stamps this category, and only over
            # no mark or the mark scanned — never over a person's (bill_id
            # NULL). A row changed in between is left for the next pass.
            # No bill row is locked: the bill writers (`run` among them)
            # take the bills in their own order.
            n = conn.execute(
                """INSERT INTO manual_categories
                       (transaction_id, category, set_at, bill_id)
                   SELECT %s, %s, now(), %s
                    WHERE EXISTS (SELECT 1 FROM bills b
                                   WHERE b.id = %s
                                     AND COALESCE(b.active, 0) <> 0
                                     AND btrim(b.raw->>'txn_category',
                                               E' \\t\\n\\r') = %s)
                   ON CONFLICT (tenant_id, transaction_id) DO UPDATE SET
                       category=EXCLUDED.category, set_at=now(),
                       bill_id=EXCLUDED.bill_id
                   WHERE manual_categories.bill_id IS NOT NULL
                     AND manual_categories.bill_id = %s
                     AND manual_categories.category = %s""",
                (tid, cat, bid, bid, cat, seen_bill, seen_cat)).rowcount
            if n:
                conn.execute(
                    """UPDATE transactions SET category_override=%s,
                                               override_source='bill'
                        WHERE id=%s AND EXISTS (SELECT 1 FROM manual_categories m
                                                WHERE m.transaction_id=%s
                                                  AND m.bill_id=%s
                                                  AND m.category=%s)""",
                    (cat, tid, tid, bid, cat))
                stats["applied"] += 1
    return stats


def _kept_categories(bills) -> dict[str, str]:
    """Bill id → the transaction category it stamps, for the active bills
    that carry one."""
    keep: dict[str, str] = {}
    for b in bills:
        tc = as_dict(b["raw"]).get("txn_category")
        tc = tc.strip() if isinstance(tc, str) else ""
        if b["active"] and tc:
            keep[b["id"]] = tc
    return keep


def _lock_rows(conn, txn_ids) -> None:
    """Lock the charges' rows for the rest of the transaction, in id
    order — the order every multi-row category writer takes them in."""
    if txn_ids:
        conn.execute("SELECT 1 FROM transactions WHERE id = ANY(%s) "
                     "ORDER BY id FOR UPDATE", (sorted(txn_ids),))


def _revert_marks(conn, reverts, stats) -> None:
    """Take back the bill marks in `reverts` ((transaction id, bill id,
    category as scanned)), their rows already locked."""
    for txn_id, bid, cat in reverts:
        # re-check in the write: a no-op if a person claimed the row in the
        # meantime (their write nulls bill_id), another bill's pass
        # restamped it (bill_id moved), or this bill's own save stamped
        # its new category (category moved) — only the mark as scanned is
        # reverted. The bill is read again here too: the pass's bills read
        # is older than its marks scan, so a save that committed between
        # them looks like a stale mark to it; a mark the bill stamps NOW
        # is never taken back.
        n = conn.execute(
            "DELETE FROM manual_categories WHERE transaction_id=%s "
            "AND bill_id=%s AND category=%s AND NOT EXISTS ("
            "SELECT 1 FROM bills b WHERE b.id=%s "
            "AND COALESCE(b.active, 0) <> 0 "
            "AND btrim(b.raw->>'txn_category', E' \\t\\n\\r') = %s)",
            (txn_id, bid, cat, bid, cat)).rowcount
        if n:
            # only the BILL's own override, as scanned, is taken back: an
            # item match or a person's pin that landed on the row since
            # stays
            conn.execute("UPDATE transactions SET category_override=NULL, "
                         "override_source=NULL WHERE id=%s "
                         "AND override_source IS NOT DISTINCT FROM 'bill' "
                         "AND category_override IS NOT DISTINCT FROM %s",
                         (txn_id, cat))
            stats["reverted"] += 1


def archive_bill(conn, payee: str) -> int:
    """Soft-remove by the household: the row survives with active=0
    (history), restorable, marked `archived_by: user` — the household said
    it does not want this merchant tracked, and the nightly pass will not
    offer this bill's own series again while the archive row stands
    (_declined_bills). A pending offer to ADD the same merchant, in the
    same direction, is withdrawn with it, and the withdrawn ids are kept on
    the bill so restoring or deleting it can release them: offer ids are
    deterministic and filing is insert-or-nothing, so a withdrawn row left
    behind would block that offer for good."""
    n = conn.execute(
        "UPDATE bills SET active=0, synced_at=now(), "
        "raw = COALESCE(raw, '{}'::jsonb) || '{\"archived_by\": \"user\"}'::jsonb "
        "WHERE payee=%s", (payee,)).rowcount
    if n:
        b = conn.execute("SELECT payee, merchant, amount, raw FROM bills "
                         "WHERE payee=%s", (payee,)).fetchone()
        # the bill's own text rule (an offer is read by its payee alone),
        # not every word of its merchant: an offer for a different merchant
        # sharing one word stays standing, and an income series keys on its
        # employer, never on a payroll word every paycheck carries
        match = budget.merchant_matcher(b["merchant"], _rule_key(b))
        income = (b["amount"] or 0) > 0
        withdrew = []
        for p in conn.execute("SELECT id, payee, evidence FROM bill_proposals "
                              "WHERE status='pending' AND kind='add'").fetchall():
            if (bool(as_dict(p["evidence"]).get("income")) == income
                    and match(p["payee"] or "")):
                if conn.execute(
                        "UPDATE bill_proposals SET status='superseded', "
                        "decided_at=now() WHERE id=%s AND status='pending'",
                        (p["id"],)).rowcount:
                    withdrew.append(p["id"])
        if withdrew:
            # appended, never replaced: the nightly pass may have added its
            # own withdrawals to this list since it was read. A delete
            # landing since the archive leaves no row to record on: the
            # withdrawn offers then go back to standing rather than being
            # listed nowhere. (Not one locked transaction instead: that
            # would hold the bill before the offers, the nightly's order
            # reversed.)
            if not conn.execute(
                    "UPDATE bills SET raw = raw || jsonb_build_object("
                    "'archive_withdrew', COALESCE(raw->'archive_withdrew', "
                    "'[]'::jsonb) || %s::jsonb) WHERE payee=%s",
                    (jsonb(sorted(set(withdrew))), payee)).rowcount:
                conn.execute("UPDATE bill_proposals SET status='pending', "
                             "decided_at=NULL WHERE id = ANY(%s) "
                             "AND status='superseded'", (withdrew,))
    return n


def _release_withdrawn(conn, raw) -> None:
    """Let go of the offers recorded on a bill — the ones archiving it
    withdrew, and the ones the nightly superseded because the bill covered
    them — once the bill is restored, revived or deleted: the rows are
    removed so the nightly pass, or the next Plaid sync, can file the same
    deterministic offer again if nothing then covers the merchant."""
    ids = [i for i in (as_dict(raw).get("archive_withdrew") or [])
           if isinstance(i, str)]
    if ids:
        conn.execute("DELETE FROM bill_proposals WHERE id = ANY(%s) "
                     "AND kind='add' AND status='superseded'", (ids,))


def restore_bill(conn, payee: str) -> int:
    """Lift the archive. The withdrawn list is read under the row lock, in
    the same transaction that strips it: read unlocked, a nightly pass
    still appending its own withdrawals would have them stripped here and
    never released, and those offers could not be filed again.

    Bringing an archived bill back adds an active one, so it is held to
    the same ceiling as a save: otherwise archiving and restoring would
    walk a household past it. Raises ValueError(TOO_MANY_BILLS).

    A restored bill claims charges again, so it takes the household's
    bill-claim lock first, as an add does, then the ceiling lock."""
    own_claims = _claims_first(conn)
    with conn.transaction():
        if own_claims:
            hold_bill_claims(conn)
        lock_active_bills(conn)
        b = conn.execute("SELECT raw, active FROM bills WHERE payee=%s "
                         "FOR UPDATE", (payee,)).fetchone()
        if b is None:
            return 0
        if (not b["active"]
                and active_bill_count(conn) >= MAX_ACTIVE_BILLS):
            raise ValueError(TOO_MANY_BILLS)
        n = conn.execute(
            "UPDATE bills SET active=1, synced_at=now(), "
            "raw = COALESCE(raw, '{}'::jsonb) - 'archived_by' "
            "- 'archive_withdrew' WHERE payee=%s", (payee,)).rowcount
        if n:
            _release_withdrawn(conn, b["raw"])
    return n


def delete_bill(conn, payee: str) -> int:
    """Hard delete — only reachable from the archived list. The withdrawn
    list released is the one the deleted row version carried (RETURNING),
    so withdrawals a nightly pass recorded while this waited on its lock
    are released too."""
    with conn.transaction():
        gone = conn.execute("DELETE FROM bills WHERE payee = %s RETURNING raw",
                            (payee,)).fetchall()
        for b in gone:
            _release_withdrawn(conn, b["raw"])
        if gone:
            # nothing names a deleted bill: its payee-keyed config goes too
            # (settings lock last, as on the rename)
            with budget.config_txn(conn) as cfg:
                drop_payee_config(cfg, payee)
    return len(gone)


# The archived bills that are the HOUSEHOLD's decision: archived with the
# Archive button (`archived_by: user`). A bill the nightly retired through
# an approved offer to remove it — a one-time bill past its date, a
# subscription that stopped charging — is marked `detection` and decides
# nothing: a new series from that merchant is news. A bill archived before
# the mark existed is the household's unless an approved offer to remove
# it says the pass retired it.
_DECLINED_BILLS_SQL = """
    SELECT b.payee, b.merchant, b.amount, b.raw FROM bills b
     WHERE b.active = 0
       AND (b.raw->>'archived_by' = 'user'
            OR (b.raw->>'archived_by' IS NULL
                AND NOT EXISTS (SELECT 1 FROM bill_proposals p
                                 WHERE p.kind = 'remove'
                                   AND p.status = 'approved'
                                   AND p.payee = b.payee)))"""


def _declined_bills(conn) -> list:
    return conn.execute(_DECLINED_BILLS_SQL).fetchall()


def _rule_key(b) -> str | None:
    """The text key a bill's rule falls back on when it has no merchant
    identity. An income series keys on its employer token
    (_income_key strips payroll noise): 'ACH PAYROLL ACME' leads with
    'payroll', and that word as the rule would claim every other
    employer's paycheck too."""
    payee = b["payee"] or ""
    if (b["amount"] or 0) > 0:
        return _income_key(payee)
    return budget._key_token(payee)


def _offer_key(payee: str, income: bool) -> str | None:
    """An offer's text key in its direction: a paycheck offer keys on its
    employer (_income_key), as an income bill's rule does (_rule_key)."""
    return _income_key(payee) if income else budget._key_token(payee)


def _declined_matchers(conn, declined) -> list:
    """(matcher, is_income) per declined bill: the bill's OWN rule — its
    merchant identity when it has one, else its merchant text — so the
    silence covers that bill's series and not every merchant sharing a
    word with it."""
    ids = budget.bill_merchant_ids(conn, declined) if declined else {}
    return [(budget.merchant_matcher(b["merchant"], _rule_key(b),
                                     ids.get(b["payee"] or "")),
             (b["amount"] or 0) > 0) for b in declined]


def _withdraw_declined_offers(conn, declined_rows, declined, rows,
                              today: dt.date) -> int:
    """Withdraw each pending offer to ADD a series that a declined bill
    (_declined_bills, matchers from _declined_matchers) has already
    decided: same direction, and every ledger row printed under the
    offer's payee is one that bill's own rule claims — the rows
    _propose_new and _propose_income set aside, so an offer they would no
    longer file is not left standing. An offer whose payee prints on no
    row (a Plaid stream's name) is read as text. A bill of another
    merchant sharing a word claims none of the rows, and a bill detection
    retired is not declined, so neither withdraws anything. The withdrawn
    ids are kept on the bill, as archive_bill keeps them, so restoring or
    deleting it releases them. Returns how many were withdrawn."""
    if not declined:
        return 0
    pending = conn.execute(
        "SELECT id, payee, evidence FROM bill_proposals "
        "WHERE status='pending' AND kind='add'").fetchall()
    if not pending:
        return 0
    by_payee: dict[bool, dict[str, list]] = {False: {}, True: {}}
    # keyed on the cut spelling: an offer files its payee cut
    # (_offer_text), a feed row's payee keeps the bank's whole number
    for r in rows:
        by_payee[False].setdefault(card_number.cut(r["payee"]), []).append(r)
    income_loaded = False
    withdrew: dict[str, list[str]] = {}
    for p in pending:
        income = bool(as_dict(p["evidence"]).get("income"))
        rules = [(b["payee"], m) for b, (m, inc) in zip(declined_rows, declined)
                 if inc == income]
        if not rules:
            continue
        if income and not income_loaded:
            for r in _income_rows(conn, today):
                by_payee[True].setdefault(card_number.cut(r["payee"]),
                                          []).append(r)
            income_loaded = True
        mine = by_payee[income].get(card_number.cut(p["payee"] or ""))
        owner = None
        for bill_payee, m in rules:
            if mine:
                hit = all(m(r["text"], r.get("tokens"), r.get("merchant_id"))
                          for r in mine)
            else:
                hit = m(p["payee"] or "")
            if hit:
                owner = bill_payee
                break
        if owner is None:
            continue
        if conn.execute("UPDATE bill_proposals SET status='superseded', "
                        "decided_at=now() WHERE id=%s AND status='pending'",
                        (p["id"],)).rowcount:
            withdrew.setdefault(owner, []).append(p["id"])
    n = 0
    for payee, ids in withdrew.items():
        # The bill was read without a lock, and a restore or delete may
        # have landed since: then the record matches no row, and an offer
        # left superseded with its id listed nowhere could never be
        # released or filed again. Such an offer goes back to standing.
        if conn.execute(
                "UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || "
                "jsonb_build_object('archive_withdrew', "
                "COALESCE(raw->'archive_withdrew', '[]'::jsonb) || %s::jsonb) "
                "WHERE payee=%s AND active=0",
                (jsonb(sorted(ids)), payee)).rowcount:
            n += len(ids)
        else:
            conn.execute("UPDATE bill_proposals SET status='pending', "
                         "decided_at=NULL WHERE id = ANY(%s) "
                         "AND status='superseded'", (ids,))
    return n


def _merchant_names(names) -> list[str]:
    """A bill's attached merchant names, normalised: strings only, trimmed,
    deduplicated, bounded in COUNT, sorted — the same list whichever door
    wrote it. A name is never cut short: it is the key the bill matches its
    merchant by, and a shortened one names no merchant, so the bill would
    quietly stop matching its own charges."""
    out: list[str] = []
    seen: set[str] = set()
    for n in names or []:
        if not isinstance(n, str):
            continue
        n = n.strip()
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return sorted(out[:20])


def _identity(conn, items, *, backed_only: bool = False) -> dict:
    """The two raw keys a bill's identity is stored under, from names or
    refs: `merchant_refs` (id + name — the id is the key that follows a
    rename or merge, the name the fallback across instances) and
    `merchant_names` (the names alone, what the clients read and edit).
    Names are resolved to live merchants here (budget.resolve_refs)."""
    refs = []
    for it in items or []:
        if isinstance(it, dict) and isinstance(it.get("name"), str):
            refs.append({"id": (str(it["id"]) if it.get("id") else None),
                         "name": it["name"].strip()})
        elif isinstance(it, str) and it.strip():
            # the full name: resolve_refs matches it exactly, and an
            # imported descriptor can run past any display cap
            refs.append({"id": None, "name": it.strip()})
    refs = [r for r in refs if r["name"]][:20]
    refs = budget.resolve_refs(conn, refs)
    if backed_only:
        # discovery names a display; only a display that IS a merchant row
        # can be an identity (a raw descriptor no merchant claims is not)
        refs = [r for r in refs if r["id"]]
    return {"merchant_refs": refs,
            "merchant_names": _merchant_names(r["name"] for r in refs)}


# a detected bill whose match key or identity names may spell a number:
# four digits anywhere, a probe the cut itself then decides on (in Python,
# never handing stored text to the SQL cut, sync.card_number)
_KEY_ROWS_SQL = """
    SELECT tenant_id, id, merchant, raw FROM bills
     WHERE raw->>'source' IS DISTINCT FROM 'manual'
       AND (COALESCE(merchant, '') ~ '[0-9]{4}'
            OR jsonb_typeof(raw->'merchant_refs') = 'array'
               AND (raw->'merchant_refs')::text ~ '[0-9]{4}'
            OR jsonb_typeof(raw->'merchant_names') = 'array'
               AND (raw->'merchant_names')::text ~ '[0-9]{4}')"""


def _cut_ref_name(name, live: set) -> object:
    """A stored identity name cut, unless a live merchant of the household
    still answers to it whole (a person's name, which migration 204 kept):
    then the name is what finds that merchant, and it stays."""
    if not isinstance(name, str) or name.strip().lower() in live:
        return name
    return card_number.cut(name)


def follow_cut_payees(conn) -> int:
    """Re-key every PAYEE_KEYED_CONFIG entry that names a detected bill
    by the card number its payee was cut from onto the payee it reads now,
    over every household `conn` sees.

    A migration that renames a bill must move these as rename_bill does
    (move_payee_config), every PAYEE_KEYED_CONFIG entry included (dismissed
    hints and health pills too): an entry left under the old name re-shows
    a dismissed hint and keeps the uncut card number in settings and
    exports. An entry moves only where its
    own name names no bill, its cut does, and that bill is a detected one
    (a cut renames no bill a person made); an entry naming no bill either
    way stays, as a rename would leave it. Where the cut name already has
    its own entry that one is the newer choice and stays, and the whole
    one goes. Each household is read and written
    under its settings row lock. Idempotent: a cut name is "…" and
    four digits, which no cut changes again. Returns the households
    written."""
    import copy
    rows = conn.execute(
        "SELECT tenant_id, config FROM tenant_settings"
        " WHERE config ?| %s AND config::text ~ '[0-9]{4}'",
        (list(PAYEE_KEYED_CONFIG),)).fetchall()
    if not rows:
        return 0
    live: dict[str, dict] = {str(r["tenant_id"]): {} for r in rows}
    for b in conn.execute(
            "SELECT tenant_id, payee, raw->>'source' IS DISTINCT FROM"
            " 'manual' AS detected FROM bills"
            " WHERE tenant_id = ANY(%s::uuid[])", (sorted(live),)).fetchall():
        live[str(b["tenant_id"])][b["payee"]] = b["detected"]
    def follow(tid) -> bool:
        """Move one household's entries under its settings row lock, so a
        settings save made while the app serves waits for this one."""
        held = live[str(tid)]
        with conn.transaction():
            r = conn.execute(
                "SELECT config FROM tenant_settings WHERE tenant_id = %s"
                " FOR UPDATE", (tid,)).fetchone()
            if r is None:
                return False
            cfg = copy.deepcopy(as_dict(r["config"]))
            names = set()
            for key in PAYEE_KEYED_CONFIG:
                val = cfg.get(key)
                if isinstance(val, (list, dict)):
                    names.update(x for x in val if isinstance(x, str))
            changed = False
            for old in sorted(names):
                new = card_number.cut(old)
                if old in held or new == old or not held.get(new):
                    continue
                for key in PAYEE_KEYED_CONFIG:
                    val = cfg.get(key)
                    if isinstance(val, list) and old in val and new in val:
                        cfg[key] = [p for p in val if p != old]
                    elif isinstance(val, dict) and old in val and new in val:
                        del val[old]
                move_payee_config(cfg, old, new)
                changed = True
            if not changed:
                return False
            conn.execute(
                "UPDATE tenant_settings SET config = %s::jsonb,"
                " updated_at = now() WHERE tenant_id = %s",
                (jsonb(cfg), tid))
            return True

    n = sum(1 for r in rows if follow(r["tenant_id"]))
    return n


def cut_detected_keys(conn) -> int:
    """Cut every card or account number out of what a DETECTED bill
    matches and names its merchants by — `bills.merchant` (the match key)
    and the names in raw.merchant_refs / raw.merchant_names — over every
    household `conn` sees. A bill a person made (raw.source 'manual')
    keeps its key as typed. A key matches the same rows cut or whole
    (budget._phrase_in compares both sides cut), and a ref is followed by
    its id, so nothing a bill pays changes. An identity name stays whole
    where a live merchant still holds that whole name (_cut_ref_name).

    Each row is written only if it still reads as it was read, so a save
    landing between the read and the write is never overwritten; such a
    row is left for the next run. Idempotent: a cut name is "…" and four
    digits, which no cut changes again. Returns the bills written."""
    # the settings that name a detected bill follow the name a cut gave it
    follow_cut_payees(conn)
    rows = conn.execute(_KEY_ROWS_SQL).fetchall()
    if not rows:
        return 0
    tenants = sorted({str(r["tenant_id"]) for r in rows})
    live: dict[str, set] = {t: set() for t in tenants}
    for m in conn.execute(
            "SELECT tenant_id, lower(btrim(name)) AS n FROM merchants"
            " WHERE merged_into IS NULL AND name ~ '[0-9]{4}'"
            "   AND tenant_id = ANY(%s::uuid[])", (tenants,)).fetchall():
        live[str(m["tenant_id"])].add(m["n"])
    n = 0
    for r in rows:
        raw = as_dict(r["raw"])
        have = live[str(r["tenant_id"])]
        merchant = card_number.cut(r["merchant"])
        new_raw = dict(raw)
        refs = raw.get("merchant_refs")
        if isinstance(refs, list):
            new_raw["merchant_refs"] = [
                {**x, "name": _cut_ref_name(x.get("name"), have)}
                if isinstance(x, dict) else x for x in refs]
        names = raw.get("merchant_names")
        if isinstance(names, list):
            out, seen = [], set()
            for x in names:
                x = _cut_ref_name(x, have)
                if isinstance(x, str):
                    if x in seen:
                        continue
                    seen.add(x)
                out.append(x)
            new_raw["merchant_names"] = out
        if merchant == r["merchant"] and new_raw == raw:
            continue
        n += conn.execute(
            "UPDATE bills SET merchant = %s, raw = %s::jsonb, synced_at = now()"
            " WHERE tenant_id = %s AND id = %s"
            "   AND merchant IS NOT DISTINCT FROM %s AND raw = %s::jsonb",
            (merchant, jsonb(new_raw), r["tenant_id"], r["id"],
             r["merchant"], jsonb(raw))).rowcount
    return n


def _words(text: str | None) -> set[str]:
    """Every alphanumeric run of a name, lowercased — the words a person
    reads, short ones included."""
    return set(re.findall(r"[a-z0-9]+",
                          budget.join_apostrophes((text or "").lower())))


def attachable(conn, payee: str, merchant: str | None, names,
               *, offer: bool = False) -> list[str]:
    """Which of the display names the ledger offered a bill (budget.bill_displays)
    may become its identity. Discovery claims a name when the bill's words
    appear in a merchant key under it, which is also how a brand bill is
    offered its fuel arm and a one-word bill its longer siblings ("Acme"
    → Acme Store, "Oakmere" → Oakmere Health). Once attached, identity
    takes EVERY row of that merchant, so the offer must be tighter than
    the claim:

    * a name that is a CHILD (an outlet, `parent_id`) is the bill's only
      when the bill names what makes it a child (the child's tokens beyond
      its parent's — gas, fuel, carwash);
    * when the ledger offers exactly ONE name the bill's words are not
      ambiguous and it stands (a rename, a merge, Plaid's canonical name:
      "Northwind Insurance" for a "Northwind" bill) — UNLESS a merchant
      named by the bill's own words exists at all, however long ago it was
      last seen. Discovery looks back a fixed window, so an "Acme" bill
      whose plain Acme rows aged out is offered Acme Store alone, and
      a lone sibling is not a rename: it is the shortening's absence. Such
      a name is never taken silently; with `offer=True` it is returned so
      the nightly can put it to the person instead;
    * when it offers several, the bill's words fit more than one merchant,
      and only a name whose own tokens are all among the bill's stands
      ("Acme" among Acme, Acme Store, Acme One) — a shortening,
      never a longer sibling.

    Names that are no merchant row at all are dropped: a raw descriptor
    no merchant claims cannot be an identity."""
    names = sorted({n for n in names if n})
    if not names:
        return []
    # whole words of any length, not the matcher's four-letter tokens: the
    # word that makes "Northwind Club Gas" a child ("gas") or "Acme One" a
    # sibling ("one") is exactly the short one the matcher ignores
    bill_toks = _words(merchant) | _words(payee)
    rows = {r["name"]: r for r in conn.execute(
        """SELECT m.name, p.name AS parent
             FROM merchants m LEFT JOIN merchants p ON p.id = m.parent_id
            WHERE m.merged_into IS NULL AND m.name = ANY(%s)""",
        (names,)).fetchall()}
    keep = []
    for n in names:
        r = rows.get(n)
        if r is None:
            continue
        if r["parent"]:
            own = _words(n) - _words(r["parent"])
            if own and not (own & bill_toks):
                continue
        keep.append(n)
    # a bill that names the child is the child's, not also its parent's:
    # a "Northwind Club Gas" bill takes the pump, never the warehouse beside it
    parents = {rows[n]["parent"] for n in keep if rows[n]["parent"]}
    keep = [n for n in keep if n not in parents]
    shortenings = [n for n in keep if _words(n) and _words(n) <= bill_toks]
    if len(keep) != 1:
        return shortenings
    if shortenings:
        return shortenings
    # the lone name is longer than the bill's words: a rename, unless the
    # ledger knows a merchant the bill's words name exactly (any age)
    named = conn.execute(
        f"""SELECT 1 AS one FROM merchants
            WHERE merged_into IS NULL AND name <> ALL(%s)
              AND regexp_split_to_array(
                      {budget.apostrophes_joined_sql("lower(name)")},
                      '[^a-z0-9]+') <@ %s::text[]
              AND lower(name) ~ '[a-z0-9]'
            LIMIT 1""", (keep, sorted(bill_toks))).fetchone()
    if named is None:
        return keep
    return keep if offer else []


# The bootstrap decides on a snapshot read without a lock, and a person
# may pin a list (save_bill: FOR UPDATE, `merchant_pinned`) while the loop
# is still working through the other bills. So the two facts it decided on
# — nobody has pinned this bill, it still has no identity — are re-checked
# by the UPDATE itself; a stale snapshot writes nothing rather than
# refilling a list its owner had just emptied. jsonb comparison, not a
# boolean cast: `raw` can arrive verbatim from a restore ZIP, and a
# non-boolean there must skip the write, not raise.
_UNCLAIMED = (" WHERE id=%s"
              " AND COALESCE(raw->'merchant_pinned', 'false'::jsonb) = 'false'::jsonb"
              " AND COALESCE(raw->'merchant_refs', '[]'::jsonb) = '[]'::jsonb"
              " AND COALESCE(raw->'merchant_names', '[]'::jsonb) = '[]'::jsonb")


def reconcile_bill_merchants(conn, today: dt.date | None = None) -> dict:
    """Nightly: every active bill has an identity, and gains none silently.

    A bill with no identity — no `merchant_names` key (made before bills
    carried one), or an empty one (made before its charges existed) — is
    bootstrapped from the ledger: the merchants its words name on the
    ledger's own authority (budget.bill_displays). Not a list a PERSON
    wrote (`merchant_pinned`, set by the bill form), empty included: that
    is their answer, and the ledger may only offer additions to it. A bill
    that has its identity is only OFFERED a name the ledger newly files
    its charges under (the aggregator renamed the payee, the person merged
    two spellings): an attach proposal, approve-gated like every other
    change to a bill, so a rename never silently breaks the bill and
    never silently widens it. A rejected offer is not made again.

    When the ledger's only offer is one the bill may not take silently (a
    lone longer sibling, see attachable), the bill is not bootstrapped at
    all: it is OFFERED that name and marked `merchant_offered`, which
    gives it an EMPTY identity meanwhile (budget.bill_merchant_ids) rather
    than the text fallback. Text is the rule only for a bill the ledger
    shows nothing for; here it showed something, and matching by letters
    would hand the bill exactly the sibling's rows the offer is asking
    about — an "Acme" bill paid by every Acme Store charge, which is
    the outcome the identity is for. The mark is dropped the moment the
    bill is bootstrapped or a list is pinned."""
    today = today or localtime.household_day(conn)
    stats = {"bootstrapped": 0, "proposed_merchant": 0}
    rows = conn.execute(
        "SELECT id, payee, merchant, amount, raw FROM bills WHERE active = 1 "
        + _BILL_ORDER).fetchall()
    if not rows:
        return stats
    found = budget.bill_displays(conn, rows, today)
    stats["refreshed"] = 0
    for r in rows:
        raw = as_dict(r["raw"])
        payee = r["payee"] or ""
        offered = found.get(payee, frozenset())
        names = set(attachable(conn, payee, r["merchant"], offered))
        refs = budget.bill_refs(raw)
        # no identity yet — made before bills carried one, or made before
        # its charges existed and bootstrapped to nothing — takes the
        # ledger's word silently; an identity is OFFERED additions only
        # once it has one, or a bill matching by text would be offered the
        # very merchant its text already claims
        if not refs and not raw.get("merchant_pinned"):
            # nothing may be taken, but something was offered: put it to the
            # person and hold the bill at an empty identity until they
            # answer (see the docstring) — never text, which would take the
            # offered rows without asking
            wider = set() if names else set(
                attachable(conn, payee, r["merchant"], offered, offer=True))
            if wider:
                if not raw.get("merchant_offered"):
                    conn.execute(
                        "UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || %s::jsonb" + _UNCLAIMED,
                        (jsonb({"merchant_offered": True}), r["id"]))
                for name in sorted(wider):
                    if _insert_proposal(
                            conn, pid=_sig("merchant", payee, name), kind="merchant",
                            payee=name, amount=abs(r["amount"] or 0),
                            evidence={"bill_payee": payee, "merchant_name": name}):
                        stats["proposed_merchant"] += 1
                continue
            if names or ("merchant_refs" not in raw and "merchant_names" not in raw):
                # the guard, not the snapshot, decides whether this counts
                stats["bootstrapped"] += conn.execute(
                    "UPDATE bills SET raw = "
                    "(COALESCE(raw, '{}'::jsonb) - 'merchant_offered') "
                    "|| %s::jsonb"
                    + _UNCLAIMED,
                    (jsonb(_identity(conn, sorted(names), backed_only=True)),
                     r["id"])).rowcount
            continue
        # bookkeeping, not a change of identity: an id whose merchant was
        # renamed or merged shows its current name; a name that arrived
        # without an id (a restore) gains the id of the merchant it names
        # here
        ident = _identity(conn, refs)
        if ident["merchant_refs"] != refs:
            # same unlocked snapshot as the bootstrap: write only while the
            # refs are still the ones that were resolved, so a save landing
            # mid-loop is not reverted to the list it replaced
            stats["refreshed"] += conn.execute(
                "UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || %s::jsonb WHERE id=%s"
                " AND raw->'merchant_refs' IS NOT DISTINCT FROM %s::jsonb",
                (jsonb(ident), r["id"],
                 jsonb(raw["merchant_refs"]) if "merchant_refs" in raw
                 else None)).rowcount
        have = set(ident["merchant_names"])
        # a lone longer sibling is never taken silently, but it may be
        # the right answer — the person decides
        wider = set(attachable(conn, payee, r["merchant"], offered, offer=True))
        for name in sorted((names | wider) - have):
            if _insert_proposal(
                    conn, pid=_sig("merchant", payee, name), kind="merchant",
                    payee=name, amount=abs(r["amount"] or 0),
                    evidence={"bill_payee": payee, "merchant_name": name}):
                stats["proposed_merchant"] += 1
    return stats


# ---- a merchant renamed or merged on the Merchants page ------------------
# A bill names its merchants twice over (merchant_refs: id + name). The id
# already follows a merge (resolve_refs walks merged_into), but the name is
# what a ref falls back on when its id is not known here (a bill copied or
# restored from another instance), what the clients list, and what the
# person reads on the bill — and after a merge no live merchant answers to
# the old name. So the moment a display name is folded into another, every
# bill that pays it is re-pointed at the survivor in the same transaction,
# and leaves a note of what it held so the rename's undo can put it back.
# The bill's `payee` is the person's label and is never touched: matching
# reads the identity, not the label.

_MERGE_NOTES = 20

# A note is one payee the bill was given and the bank strings that were his:
# {"from": his name, "into": where those strings are filed now, "raws",
# "had_into": the bill pays that merchant in its own right too}. Every rename
# moves the strings in the notes and every undo moves one back, so what the
# bill pays is always where the strings of its payees are filed, in whatever
# order the renames are undone. `via` marks a part of a split merchant the
# bill only paid because another payee had been merged into it. `own` says the
# strings are his alone; an older release left it out, and named in each note
# every string of the merchant renamed (`_notes_of` reads those).


def _move_notes(notes: list, display: str, into: str, raws, had: bool,
                split: bool = False, own=None) -> list:
    """The notes once the strings `raws` of `display` are filed as `into`:
    the payees already noted there go along, and `display` itself is noted
    when the bill paid it in its own right, by its `own` strings (all of
    them, unless given). `had` says the bill has a ref to
    `into`, which is its own unless a note put it there."""
    raws, low, to_low = set(raws), display.lower(), into.lower()
    at = [n for n in notes if n["into"].lower() == to_low]
    if at and to_low != low:
        had = at[0]["had_into"]
    out, known, guest = [], set(), False
    for n in notes:
        known.update(n["raws"])
        mine = [r for r in n["raws"] if r in raws]
        if n["into"].lower() != low or not mine:
            out.append(n)
            continue
        guest = guest or not n["had_into"]
        rest = [r for r in n["raws"] if r not in raws]
        if rest:
            out.append({**n, "raws": rest})
        out.append({**n, "into": into, "raws": mine, "had_into": had})
    rest = sorted((raws if own is None else raws & set(own)) - known)
    if rest and (split or not guest):
        out.append({"from": display, "into": into, "raws": rest,
                    "had_into": had, "own": True,
                    **({"via": True} if guest else {})})
    return out


def _own_strings(conn, display: str, raws: list, before=None,
                 some: bool = True) -> list:
    """Of the strings a merchant is made of, the ones that were its own when
    its bills were given to it: not those an older merge that can still be
    undone brought in. Of a merchant made by renames only, the first's.
    `before` is the journal id of the rename that is asked about, when it is
    not the one being made; with `some` false none may be left."""
    came: dict = {}
    for r in conn.execute(
            "SELECT raw_merchant AS raw, min(at) AS at FROM merchant_renames "
            "WHERE raw_merchant = ANY(%s) AND to_canonical = %s "
            "  AND from_canonical IS DISTINCT FROM to_canonical "
            "  AND (%s::bigint IS NULL OR id < %s) "
            "GROUP BY 1", (list(raws), display, before, before)).fetchall():
        came[r["raw"]] = r["at"]
    own = [r for r in raws if r not in came]
    first = min(came.values(), default=None)
    return own or [r for r in raws if some and came[r] == first]


def _valid_notes(raw: dict) -> list:
    out = []
    for n in raw.get("merchant_merges") or []:
        if isinstance(n, dict) and isinstance(n.get("raws"), list) and all(
                isinstance(n.get(k), str) for k in ("from", "into")):
            out.append({**n, "had_into": bool(n.get("had_into")),
                        "raws": [r for r in n["raws"] if isinstance(r, str)]})
    return out


def _notes_of(conn, raw: dict) -> tuple:
    """(a bill's notes, whether they are sure, when the first rename an older
    release noted on it was made).

    A note without `own` was written by an older release: one per rename the
    bill followed, naming every string of the merchant renamed. Whose each
    string was is read back from the rename journal, by making the same moves
    again: a string an older merge had brought in was not the renamed payee's,
    nor was one that already stood for the target. A note whose rename the
    journal no longer has leaves it open, and the notes are not sure."""
    notes = _valid_notes(raw)
    old = [n for n in notes if not n.get("own")]
    if not old:
        return notes, True, None
    steps: dict = {}
    for r in conn.execute(
            "SELECT id, raw_merchant AS raw, from_canonical AS was, "
            "       to_canonical AS now, at FROM merchant_renames "
            "WHERE raw_merchant = ANY(%s) ORDER BY id",
            (sorted({r for n in old for r in n["raws"]}),)).fetchall():
        steps.setdefault((r["at"], r["now"]), []).append(r)
    order = sorted(steps.values(), key=lambda rows: rows[0]["id"])
    # the latest note is of the latest rename that fits it, and so on back
    found, end = {}, len(order)
    for i in range(len(old) - 1, -1, -1):
        n = old[i]
        for j in range(end - 1, -1, -1):
            rows = [r for r in order[j] if r["raw"] in n["raws"]]
            if rows and rows[0]["now"].lower() == n["into"].lower() and any(
                    r["was"] is None or r["was"].lower() == n["from"].lower()
                    for r in rows):
                found[i], end = rows, j
                break
    # every rename of a noted string from its first note on left a note too, or
    # the older release lost one while undoing in another order
    sure = len(found) == len(old) and len(notes) < _MERGE_NOTES
    noted = {r["id"] for rows in found.values() for r in rows}
    since = set()
    for rows in order:
        for r in rows:
            if r["id"] in noted:
                since.add(r["raw"])
            elif r["raw"] in since and r["was"] != r["now"]:
                sure = False
    paid = {r["name"].lower() for r in budget.bill_refs(raw)}
    back = set()
    out: list = []
    for i, n in enumerate(old):
        if i not in found:
            out = _move_notes(out, n["from"], n["into"], n["raws"],
                              n["had_into"])
            continue
        first = min(r["id"] for r in found[i])
        raws = [r for r in n["raws"] if r not in {
            x["raw"] for x in found[i] if x["was"] == x["now"]}]
        # the merchant renamed was itself on the bill only for a payee
        # merged into it earlier: its other strings are nobody's here
        guest = any(o["into"].lower() == n["from"].lower()
                    and not o["had_into"] for o in out)
        # a payee on the bill beside the note of his own rename had it undone
        # for his own strings: those the note still names were others'
        names = {n["from"].lower()} | {
            (r["was"] or "").lower() for rows in order for r in rows
            if r["id"] < first and r["raw"] in raws}
        own = [] if guest else _own_strings(
            conn, n["from"], raws, before=first, some=not names & paid)
        if not own and not guest:
            back |= names & paid
        out = _move_notes(out, n["from"], n["into"], raws, n["had_into"],
                          own=own)
    out = [{**n, "had_into": True} if n["into"].lower() in back else n
           for n in out]
    return [*out, *(n for n in notes if n.get("own"))], sure, min(
        (r["at"] for rows in found.values() for r in rows), default=None)


def _merchant_of_raw(conn, raw_key: str):
    """The live merchant (id, name) a raw string's rows now belong to."""
    from . import merchant_identity
    row = conn.execute(
        "SELECT merchant_id FROM merchant_canonical WHERE raw_merchant=%s",
        (raw_key,)).fetchone()
    mid = merchant_identity._survivor(conn, row["merchant_id"]) \
        if row and row["merchant_id"] else None
    if mid is None:
        return None
    m = conn.execute("SELECT id::text AS id, name FROM merchants WHERE id=%s",
                     (mid,)).fetchone()
    return (m["id"], m["name"]) if m else None


def _write_identity(conn, bill_id: str, refs: list, notes: list) -> None:
    ident = _identity(conn, refs)
    conn.execute(
        "UPDATE bills SET raw = (COALESCE(raw, '{}'::jsonb) - 'merchant_merges') "
        "|| %s::jsonb, synced_at = now() WHERE id = %s",
        (jsonb({**ident, **({"merchant_merges": notes[-_MERGE_NOTES:]}
                            if notes else {})}), bill_id))


def _rename_hits(conn, raw: dict, old_ids: set, low: str):
    """A bill's refs, and those of them a rename of `low` re-points."""
    refs = budget.bill_refs(raw)
    ids = [r["id"] for r in refs if r["id"]]
    known = {r["id"] for r in conn.execute(
        "SELECT id::text AS id FROM merchants WHERE id::text = ANY(%s)",
        (ids,)).fetchall()} if ids else set()
    return refs, [r for r in refs if r["id"] in old_ids
                  or (r["name"].lower() == low and r["id"] not in known)]


def _rename_locks(conn, display: str, old_ids) -> tuple[list, list]:
    """Lock what a rename of `display` rewrites: the pending merchant offers
    naming it, then the bills that pay it. Returns (offers, bills).

    Lock order matches apply_proposal and rename_bill: the pending
    proposals first, then the bills, and both before any transaction row
    (an approval stamps its bill's category onto the rows the bill now
    matches while it holds both). Taking them in another order would wait
    on a lock an approval already holds while that approval waits on ours,
    a cycle Postgres breaks by killing one side, which for the nightly
    repair rolls back every merge of the night.

    Only the bills this rename re-points are locked, read once unlocked
    to find them and again under the lock (in id order, so two renames
    never take the same bills in opposite orders): a household's every
    bill held for the rest of a long repair transaction would stall every
    bill edit behind it. Taking these locks twice in one transaction is
    free, so a caller may take them early (`lock_merchant_rename`) and
    `follow_merchant_rename` takes them again to read what is there now."""
    old_ids = {str(i) for i in old_ids if i}
    low = display.lower()
    offers = conn.execute(
        "SELECT id, payee, evidence FROM bill_proposals "
        "WHERE status='pending' AND kind='merchant' "
        "AND lower(COALESCE(evidence->>'merchant_name', payee)) = %s "
        "ORDER BY id FOR UPDATE", (low,)).fetchall()
    hit_ids = [b["id"] for b in conn.execute(
        "SELECT id, raw FROM bills WHERE raw ? 'merchant_refs' "
        "OR raw ? 'merchant_names'").fetchall()
        if _rename_hits(conn, as_dict(b["raw"]), old_ids, low)[1]]
    locked = (conn.execute(
        "SELECT id, raw FROM bills WHERE id = ANY(%s) ORDER BY id "
        "FOR UPDATE", (hit_ids,)).fetchall() if hit_ids else [])
    return offers, locked


def lock_merchant_rename(conn, display: str, old_ids) -> None:
    """Take the offer and bill locks a rename of `display` will need, before
    the rename moves any transaction row (see `_rename_locks`)."""
    _rename_locks(conn, display, old_ids)


def lock_bills_paying(conn, merchant_ids, wait: bool = True) -> list:
    """Lock, in id order, every bill whose identity names one of these
    merchants by id, and return them as (id, raw). A caller that will move
    those merchants' rows takes this BEFORE the rows, for the reason
    `_rename_locks` gives. Without `wait`, one somebody else holds is left
    out."""
    ids = sorted({str(i) for i in merchant_ids if i})
    if not ids:
        return []
    return conn.execute(
        "SELECT id, raw FROM bills "
        " WHERE raw -> 'merchant_refs' @> ANY(ARRAY(SELECT jsonb_build_array("
        "       jsonb_build_object('id', x)) FROM unnest(%s::text[]) x)) "
        " ORDER BY id FOR UPDATE" + ("" if wait else " SKIP LOCKED"),
        (ids,)).fetchall()


def _offers_naming(conn, names, wait: bool = True) -> list:
    """The pending offers to add one of these merchant names to a bill,
    locked in id order — the same rows `_rename_locks` takes for a rename.
    Without `wait`, one somebody is deciding is left out."""
    low = sorted({(n or "").lower() for n in names if n})
    if not low:
        return []
    return conn.execute(
        "SELECT id, payee, amount, evidence FROM bill_proposals "
        "WHERE status='pending' AND kind='merchant' "
        "AND lower(COALESCE(evidence->>'merchant_name', payee)) = ANY(%s) "
        "ORDER BY id FOR UPDATE" + ("" if wait else " SKIP LOCKED"), (low,)).fetchall()


def lock_merchant_split(conn, merchant_ids) -> None:
    """Take what a split of these merchants rewrites, in the order a rename
    takes it (`_rename_locks`): the pending offers naming them, then the
    bills that pay them, both before any transaction row moves."""
    ids = sorted({str(i) for i in merchant_ids if i})
    if not ids:
        return
    names = [r["name"] for r in conn.execute(
        "SELECT name FROM merchants WHERE id::text = ANY(%s)",
        (ids,)).fetchall()]
    _offers_naming(conn, names)
    lock_bills_paying(conn, ids)


def follow_merchant_split(conn, old_id, old_name: str, parts: list,
                          keep_old: bool, wait: bool = True) -> int:
    """A string clean split one merchant into several (or moved part of it
    away): every bill that paid the old merchant pays EVERY part from now
    on, because a recompute must never change which charges a bill covers.
    `parts` is [(survivor id, survivor name, raw strings it took)]. The old
    ref stays while the old merchant still has rows (`keep_old`). Each part
    is noted the way a rename notes its merge, so undoing one string of it
    gives that part's chip back. Returns how many bills changed.

    The caller locked what this rewrites before the rows moved
    (`lock_merchant_split`). A caller that has written rows since passes
    `wait` false: an offer or bill that came to name the merchant in between
    and is being approved now is left as it is, for the approval waits for
    those rows."""
    old_id = str(old_id)
    changed = 0
    for b in lock_bills_paying(conn, [old_id], wait):
        raw = as_dict(b["raw"])
        refs = budget.bill_refs(raw)
        if not any(r["id"] == old_id for r in refs):
            continue
        rest = refs if keep_old else [r for r in refs if r["id"] != old_id]
        have = {r["id"] for r in budget.resolve_refs(conn, rest)}
        notes, sure, _since = _notes_of(conn, raw)
        if not sure:
            notes = _valid_notes(raw)
        add = []
        for sid, sname, raws in parts:
            sid = str(sid)
            if sure:
                notes = _move_notes(notes, old_name, sname, raws, sid in have,
                                    split=True)
            else:
                notes.append({"from": old_name, "into": sname,
                              "had_into": sid in have, "raws": sorted(raws)})
            if sid not in have:
                add.append({"id": sid, "name": sname})
                have.add(sid)
        _write_identity(conn, b["id"], rest + add, notes)
        changed += 1
    # A pending offer to add the old merchant to a bill is an offer to add
    # what the old merchant was — so it becomes an offer of every part, as
    # the bill above came to pay every part. A part the bill already pays
    # is not offered; an offer id already decided keeps the person's
    # answer (the insert never overwrites). The original stays pending
    # while the old merchant keeps rows and is superseded once its every
    # string has moved: nothing would answer to its name.
    for p in _offers_naming(conn, [old_name], wait):
        ev = as_dict(p["evidence"])
        bill_payee = ev.get("bill_payee") or ""
        bill = conn.execute("SELECT raw FROM bills WHERE payee=%s",
                            (bill_payee,)).fetchone()
        have = ({r["id"] for r in budget.resolve_refs(
            conn, budget.bill_refs(bill["raw"]))} if bill else set())
        for sid, sname, _raws in parts:
            if str(sid) in have:
                continue
            _insert_proposal(
                conn, pid=_sig("merchant", bill_payee, sname),
                kind="merchant", payee=sname, amount=p["amount"],
                evidence={**ev, "merchant_name": sname})
        if not keep_old:
            conn.execute("UPDATE bill_proposals SET status='superseded', "
                         "decided_at=now() WHERE id=%s", (p["id"],))
    return changed


def follow_merchant_rename(conn, display: str, old_ids, raws: list[str],
                           survivor: tuple) -> int:
    """Re-point every bill that pays `display` at the merchant its rows were
    just filed under. Called by merchant_dedup.rename after the rows moved,
    inside its transaction. `old_ids` are the merchants that displayed the
    name before the move; `raws` are the strings that were its own and moved
    to `survivor`, (id, name): what an undo can put back. Returns how many
    bills changed.

    A ref is the old merchant's when it carries one of those ids, or when
    it carries only the old name (no id, or an id nothing here answers
    to). The survivor joins the list once, never as a second chip beside
    one the bill already had."""
    old_ids = {str(i) for i in old_ids if i}
    low = display.lower()
    own = _own_strings(conn, display, raws)
    changed = 0
    offers, locked = _rename_locks(conn, display, old_ids)
    for b in locked:
        raw = as_dict(b["raw"])
        refs, hit = _rename_hits(conn, raw, old_ids, low)
        if not hit:
            continue
        rest = [r for r in refs if r not in hit]
        had_into = any(r["id"] == survivor[0] for r in budget.resolve_refs(conn, rest))
        notes, sure, _since = _notes_of(conn, raw)
        if sure:
            notes = _move_notes(notes, display, survivor[1], raws, had_into,
                                own=own)
        else:
            # noted as the unread ones are, so an undo still says to look
            notes = [*_valid_notes(raw), {
                "from": display, "into": survivor[1], "had_into": had_into,
                "raws": sorted(raws)}]
        _write_identity(conn, b["id"],
                        rest + [{"id": survivor[0], "name": survivor[1]}], notes)
        changed += 1
    # a pending offer to add the old name to a bill now offers the survivor,
    # or is moot when the bill already pays it
    for p in offers:
        ev = as_dict(p["evidence"])
        bill = conn.execute("SELECT raw FROM bills WHERE payee=%s",
                            (ev.get("bill_payee") or "",)).fetchone()
        have = budget.resolve_refs(conn, budget.bill_refs(bill["raw"])) if bill else []
        if any(r["id"] == survivor[0] for r in have):
            conn.execute("UPDATE bill_proposals SET status='superseded', "
                         "decided_at=now() WHERE id=%s", (p["id"],))
        else:
            conn.execute(
                "UPDATE bill_proposals SET payee=%s, "
                "evidence = evidence || %s::jsonb WHERE id=%s",
                (survivor[1], jsonb({"merchant_name": survivor[1]}), p["id"]))
    return changed


def _journal_whole(conn, since) -> bool:
    """Has nothing been undone since the rename made at `since`? The activity
    log says so where it reaches back that far; it is kept for a while only.
    Else a rename's journal rows are numbered in a row, and a number that is
    missing is one undone, or another household's."""
    r = conn.execute(
        "SELECT min(at) <= %(since)s::timestamptz + interval '1 minute' "
        "         AS reaches, "
        "       count(*) FILTER (WHERE kind = 'merchant' "
        "         AND action = 'undone' AND at >= %(since)s) AS undone "
        "  FROM activity_log", {"since": since}).fetchone()
    if r["undone"] or r["reaches"]:
        return not r["undone"]
    r = conn.execute(
        "SELECT count(*) AS n, min(id) AS first, "
        "       (SELECT last_value FROM merchant_renames_id_seq) AS last "
        "  FROM merchant_renames WHERE at >= %s", (since,)).fetchone()
    return bool(r["n"]) and r["n"] == r["last"] - r["first"] + 1


def settle_merge_notes(conn, raw_key: str) -> list[str]:
    """Called by an undo of `raw_key` before its rename leaves the journal:
    the bills with a note an older release wrote about that string get it
    rewritten as `_notes_of` reads it, for the journal says less with every
    undo. The older note may have brought a merchant to the bill only because
    another payee's strings were counted as its own; it goes now. Returns the
    bills for a person to look at: those where the journal no longer tells,
    which stay as they are, and those the older release may have undone a
    change of in another order, which can have lost or gained a merchant
    then."""
    ask = []
    for b in conn.execute(
            "SELECT id, payee, raw FROM bills WHERE raw ? 'merchant_merges' "
            "ORDER BY id FOR UPDATE").fetchall():
        raw = as_dict(b["raw"])
        old = [n for n in _valid_notes(raw) if not n.get("own")]
        if not old:
            continue
        notes, sure, since = _notes_of(conn, raw)
        # asked once, at the first undo since the update: later ones leave
        # holes in the journal themselves
        whole = old[0].get("whole")
        if whole is None:
            whole = since is not None and _journal_whole(conn, since)
            stored = [n if n.get("own") else {**n, "whole": whole}
                      for n in _valid_notes(raw)]
            conn.execute(
                "UPDATE bills SET raw = raw || %s::jsonb WHERE id = %s",
                (jsonb({"merchant_merges": stored}), b["id"]))
        if not any(raw_key in n["raws"] for n in old):
            continue
        if not (sure and whole):
            ask.append(b["payee"])
        if not sure:
            continue
        kept = {n["into"].lower() for n in notes}
        first: dict = {}
        for n in old:
            first.setdefault(n["into"].lower(), n["had_into"])
        gone = {into for into, had in first.items()
                if not had and into not in kept}
        refs = budget.bill_refs(raw)
        _write_identity(conn, b["id"], [
            r for r in refs if r["name"].lower() not in gone] or refs, notes)
    return ask


def unfollow_merchant_rename(conn, raw_key: str) -> int:
    """The undo of follow_merchant_rename for one raw string whose rename
    was just reversed: every bill with a note of that string pays the
    merchant it is filed under again. The merchant it left leaves the bill
    unless the bill pays it in its own right or a string of another noted
    payee is still filed there (an undo runs one string at a time). A bill
    whose list was edited since carries no note and is left as the person
    set it, as is one with a note `settle_merge_notes` could not read.
    Returns how many bills changed."""
    back = _merchant_of_raw(conn, raw_key)
    if back is None:
        return 0
    low = back[1].lower()
    # home for good only when no older rename of the string can be undone:
    # until then the note stays, to take the bill along again
    done = conn.execute("SELECT 1 FROM merchant_renames "
                        "WHERE raw_merchant = %s LIMIT 1",
                        (raw_key,)).fetchone() is None
    changed = 0
    for b in conn.execute(
            "SELECT id, raw FROM bills WHERE raw ? 'merchant_merges' "
            "ORDER BY id FOR UPDATE").fetchall():
        raw = as_dict(b["raw"])
        notes = _valid_notes(raw)
        mine = next((n for n in notes
                     if n.get("own") and raw_key in n["raws"]), None)
        if mine is None:
            continue
        was = mine["into"].lower()
        keep = []
        for n in notes:
            rest = [r for r in n["raws"] if r != raw_key]
            if rest:
                keep.append({**n, "raws": rest})
        refs = [r for r in budget.bill_refs(raw) if r["name"].lower() != was]
        # looked up again: the merchant itself may be the one the string is
        # back with, and the strings that stay then have another
        stay = next((m for m in (_merchant_of_raw(conn, r) for n in keep
                                 if n["into"].lower() == was
                                 for r in n["raws"]) if m), None)
        if stay is None and mine["had_into"]:
            stay = next(((r["id"], r["name"]) for r in budget.bill_refs(raw)
                         if r["name"].lower() == was), None)
        if stay is not None and stay[0] != back[0]:
            refs.append({"id": stay[0], "name": stay[1]})
        there = [n for n in keep if n["into"].lower() == low]
        own = (there[0]["had_into"] if there else
               any(r["id"] == back[0]
                   for r in budget.resolve_refs(conn, refs)))
        if low == mine["from"].lower() and done:
            if not mine.get("via"):
                own = True
                keep = [{**n, "had_into": True} if n in there else n
                        for n in keep]
        else:
            keep.append({**mine, "into": back[1], "raws": [raw_key],
                         "had_into": own})
            own = True
        if own or there:
            refs.append({"id": back[0], "name": back[1]})
        _write_identity(conn, b["id"], refs, keep)
        changed += 1
    return changed


def get_bill(conn, payee: str):
    return conn.execute("SELECT * FROM bills WHERE payee = %s",
                        (payee,)).fetchone()


def named_bill(conn, payee: str | None):
    """The bill a REQUEST names, or None — the one lookup every door that
    takes a bill's name from a client goes through.

    A stored name can carry leading, trailing or doubled whitespace (an
    older write, a feed's display name, a restored file that cut a name
    mid-word). The list prints the name as stored and a client sends back
    what it was shown, but a request body is read trimmed, so the string
    alone finds no row for a bill that is on the page. The exact name is
    tried first; failing that, the row under the name's slug (which is
    blind to whitespace) is the bill when its name differs from the one
    asked for by whitespace only. The caller then acts under the row's own
    `payee`: everything kept by a bill's name (the pause list, caps,
    dismissed hints) is kept under the stored one."""
    if not payee:
        return None
    row = get_bill(conn, payee)
    if row is None:
        held = conn.execute("SELECT * FROM bills WHERE id = %s",
                            (_slug(payee),)).fetchone()
        if held is not None and (held["payee"] or "").split() == payee.split():
            row = held
    return row


# ---- proposals ----------------------------------------------------------


# the offers that change a bill the household has, named by its payee
_BILL_NAMED_KINDS = ("remove", "frequency_change", "amount_change",
                     "type_change", "amount_drift")
# the offers that join something to a bill, named in evidence.bill_payee
_HOST_NAMED_KINDS = ("attach", "merchant")
# a cadence's length in days, for the lapse rule (the longest month)
_CYCLE_UNIT_DAYS = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 31, "YEARLY": 366}


def card_payment_offer(payee: str | None, evidence: dict | None) -> bool:
    """An offer to add a spending bill for what is a credit-card payment.
    The card machinery already pays card debt, and the card's purchases
    are already spending, so such a bill would count the same money twice.
    Read by the bill rule (budget._card_pay_bill) and by the charges'
    own category."""
    ev = evidence or {}
    if ev.get("income"):
        return False
    if budget._card_pay_bill({"payee": payee or ""}):
        return True
    cat = str(ev.get("category") or "").upper().replace(" ", "_")
    return cat.startswith("LOAN_PAYMENTS_CREDIT_CARD")


def offer_cycle_days(p, ev: dict) -> int | None:
    """One cycle of an offer's cadence, in days: the detector's measured
    cycle when it recorded one, else the cadence's own length. A cycle
    longer than any bill may repeat on (MAX_CYCLE_DAYS — a restored or
    hand-edited row) is no cycle."""
    c = ev.get("cycle_days")
    if isinstance(c, int) and not isinstance(c, bool) and c > 0:
        return c if c <= MAX_CYCLE_DAYS else None
    unit = _CYCLE_UNIT_DAYS.get((p["frequency"] or "").upper())
    if unit is None:
        return None
    iv = p["interval"] if isinstance(p["interval"], int) and p["interval"] > 0 else 1
    return unit * iv if unit * iv <= MAX_CYCLE_DAYS else None


def offer_lapsed(p, ev: dict, today: dt.date) -> bool:
    """An unanswered offer to add a bill whose expected date is a full
    cycle past. Detection refreshes a standing offer's next date every
    night its series is still charging (_insert_proposal), so a date that
    far behind means no charge came: the series stopped, or it now bills
    at another price and has an offer of its own."""
    if p["kind"] != "add" or not p["next_due"]:
        return False
    cycle = offer_cycle_days(p, ev)
    if cycle is None:
        return False
    try:
        return today > as_date(p["next_due"]) + dt.timedelta(days=cycle)
    except (OverflowError, ValueError):
        # a date no lapse can be measured from: the offer stays listed
        return False


def _twin_key(p, ev: dict) -> tuple:
    """Offers to add one series: same direction, same merchant key."""
    income = bool(ev.get("income"))
    key = _offer_key(p["payee"] or "", income) or (p["payee"] or "").casefold()
    return (income, key)


def pending_proposals(conn, today: dt.date | None = None) -> list[dict]:
    """The offers a person is shown — the one list the Bills page, its
    history page, approve-all, the mail and the Today count read.

    An offer is left out (never deleted: it simply waits unanswered) when
    it could not be acted on as written or has gone stale:
      - an offer about a bill (remove it, change its cadence or amount)
        whose bill is no longer an active one — archived, renamed, never
        a bill at that name;
      - an offer to add a fee or a merchant to a bill that is not active;
      - an offer to add a credit-card payment as a bill
        (card_payment_offer);
      - an offer to add a bill whose expected date is a full cycle past
        (offer_lapsed).
      - an offer to add a spending bill an active bill already covers
        (approving it would be withdrawn as already tracked).
    Several offers to add one series (the same merchant at several
    amounts) are shown as the one with the latest expected date
    (_twin_key). Turning it down turns down its twins (apply_proposal);
    approving it makes a bill that covers them."""
    rows = conn.execute(
        """SELECT * FROM bill_proposals WHERE status = 'pending'
           ORDER BY CASE kind WHEN 'add' THEN 0 WHEN 'remove' THEN 1 ELSE 2 END,
                    ABS(amount) DESC""").fetchall()
    if not rows:
        return rows
    if today is None:
        today = localtime.now_local(budget.load_config(conn)).date()
    active = conn.execute(
        "SELECT payee, merchant, amount FROM bills WHERE active = 1").fetchall()
    live = {r["payee"] for r in active}
    # the keys an active spending bill already claims: an offer to add one
    # of them would be withdrawn as already tracked when approved
    # (_apply_approved), so it is not listed (the nightly retires it)
    covered = _cover_keys([r for r in active if (r["amount"] or 0) <= 0])
    kept, best = [], {}
    for p in rows:
        ev = as_dict(p["evidence"]) or {}
        if p["kind"] in _BILL_NAMED_KINDS and p["payee"] not in live:
            continue
        if p["kind"] in _HOST_NAMED_KINDS and ev.get("bill_payee") not in live:
            continue
        if p["kind"] == "add":
            if card_payment_offer(p["payee"], ev) or offer_lapsed(p, ev, today):
                continue
            if not ev.get("income") \
                    and budget._key_token(p["payee"] or "") in covered:
                continue
            k = _twin_key(p, ev)
            rank = (as_date(p["next_due"]) if p["next_due"] else dt.date.min,
                    int(ev.get("hits") or 0)
                    if isinstance(ev.get("hits"), int) else 0,
                    abs(p["amount"] or 0))
            if k in best and best[k][0] >= rank:
                continue
            best[k] = (rank, p["id"])
        kept.append(p)
    winners = {pid for _, pid in best.values()}
    return [p for p in kept if p["kind"] != "add" or p["id"] in winners]


# what approving an offer does, in the words both clients print
_CHANGE_WORDS = {"remove": "stop tracking", "attach": "fee",
                 "merchant": "add merchant", "amount_change": "amount change",
                 "amount_drift": "amount change",
                 "frequency_change": "cadence change",
                 "type_change": "type change"}
# the advisory tag (llm_categorize.PROPOSAL_TAGS) said as what it means
_TAG_WORDS = {"subscription": "looks like a subscription",
              "bill": "looks like a bill",
              "habit": "looks like everyday spending, not a bill",
              "one-off streak": "looks like a few one-off charges, not a bill"}


# an envelope offered for a shop where the household buys everyday things
EVERYDAY_SHOPPING_WORDS = "Everyday shopping — usually not a bill"


def everyday_shopping_offer(p, ev: dict) -> bool:
    """Is this offer an envelope for everyday shopping rather than a bill?

    The finder offers an envelope for any merchant charged steadily month
    after month, and a general store is charged steadily because a
    household shops there — approving it would move that spending out of
    the budgets and into the bills. Decided here, from the evidence's
    `category` (the merchant's most common one), so every pending offer
    is read the same way however long ago it was filed. A food envelope
    is offered only on refill-like amounts, on purpose, and is not one of
    these."""
    return (p["kind"] == "add" and p["bill_type"] == "envelope"
            and not ev.get("income")
            and budget._cat_norm(str(ev.get("category") or ""))
            == "general merchandise")


def offer_words(p, ev: dict) -> dict:
    """An offer's words, written once for the web and the phone:

    - change_text: what approving it does ("new bill", "new income",
      "new envelope", "stop tracking", "fee", "add merchant", …);
    - tag_text: the advisory tag in plain words, or None;
    - cadence_text: the offer's cadence ("every 2 weeks", "twice a month
      (1st and 15th)"), "varies month to month" for an envelope, or None
      for an offer about something that has no cadence of its own (a fee,
      a merchant, an offer to stop tracking a bill)."""
    from .activity import _cadence_words
    kind = p["kind"] or ""
    envelope = p["bill_type"] == "envelope"
    if kind == "add":
        change = ("new income" if ev.get("income")
                  else "new envelope" if envelope else "new bill")
    else:
        change = _CHANGE_WORDS.get(kind, kind.replace("_", " "))
    if kind in ("remove", "attach", "merchant"):
        cadence = None
    elif envelope:
        cadence = "varies month to month"
    elif p["frequency"]:
        cadence = _cadence_words(p["frequency"], p["interval"], offer_days(p))
    else:
        cadence = None
    everyday = everyday_shopping_offer(p, ev)
    return {"change_text": change,
            "tag_text": _TAG_WORDS.get((p["llm_tag"] or "").strip().lower()),
            "cadence_text": cadence,
            # left out of a bulk approve (the approve-all door); the row
            # says why in these words
            "everyday_shopping": everyday,
            "everyday_text": EVERYDAY_SHOPPING_WORDS if everyday else None}


def offer_upcoming_due(p, today: dt.date) -> dt.date | None:
    """When an offer's next charge is expected, never a day already past:
    the finder's date rolled forward by the offer's cadence to the first
    occurrence on or after `today`. None for an offer with no date of its
    own — a fee, a merchant, an offer to stop tracking, an envelope (it
    pools by month) — and for a one-time offer whose date has gone by.
    Both clients print it as the row's "next" date."""
    kind = p["kind"] or ""
    if kind in ("remove", "attach", "merchant") \
            or p["bill_type"] == "envelope" or not p["next_due"]:
        return None
    try:
        due = as_date(p["next_due"])
    except (TypeError, ValueError):
        return None
    if due is None or due >= today:
        return due
    if not p["frequency"]:
        return None
    days = offer_days(p)
    rec = {"frequency": p["frequency"], "interval": p["interval"] or 1,
           **({"byMonthDay": days} if days else {})}
    try:
        return _next_occurrence(rec, due, today)
    except (TypeError, ValueError, OverflowError):
        return None


def proposal_twins(conn, p) -> list[str]:
    """The other pending offers to add the same series as offer `p`."""
    if p["kind"] != "add":
        return []
    key = _twin_key(p, as_dict(p["evidence"]) or {})
    return [r["id"] for r in conn.execute(
        "SELECT id, payee, evidence FROM bill_proposals "
        "WHERE status = 'pending' AND kind = 'add' AND id <> %s",
        (p["id"],)).fetchall()
        if _twin_key(r, as_dict(r["evidence"]) or {}) == key]


def merchant_offer_summary(conn, p) -> str:
    """What approving a merchant proposal would change, in numbers.

    The row reads "<merchant> — add to bill <bill>", and a bill is often
    named like the merchant it pays, so the names alone cannot say what
    is at stake: how many charges would start counting toward the bill,
    and which merchants it counts today."""
    return merchant_offer_summaries(conn, [p])[p["id"]]


def merchant_offer_summaries(conn, proposals) -> dict:
    """merchant_offer_summary for every proposal given, by proposal id, in
    two queries however many there are. The charges counted are the
    ledger's live rows: one the feed withdrew or a re-link superseded
    (removed) and the second feed of a linked card (links.shadow_ids) are
    on no total, so they are not among the n nor its "last"."""
    if not proposals:
        return {}
    from . import links
    evs = {p["id"]: as_dict(p["evidence"]) or {} for p in proposals}
    names = {p["id"]: evs[p["id"]].get("merchant_name") or p["payee"]
             for p in proposals}
    seen = {r["name"]: r for r in conn.execute(
        "SELECT m.name, count(*) AS n, max(t.date) AS last"
        "  FROM transactions t JOIN merchants m ON m.id = t.merchant_id"
        " WHERE m.name = ANY(%s) AND t.amount > 0 AND t.removed = 0"
        "   AND NOT (t.account_id = ANY(%s))"
        " GROUP BY m.name",
        (sorted({n for n in names.values() if isinstance(n, str)}),
         links.shadow_ids(conn))).fetchall()}
    payees = {pid: ev.get("bill_payee") or "" for pid, ev in evs.items()}
    # a restored raw may hold anything here: only its strings are names
    counts = {r["payee"]: [n for n in as_dict(r["raw"]).get("merchant_names")
                           if isinstance(n, str)]
              if isinstance(as_dict(r["raw"]).get("merchant_names"), list)
              else []
              for r in conn.execute(
                  "SELECT payee, raw FROM bills WHERE payee = ANY(%s)",
                  (sorted({v for v in payees.values()
                           if isinstance(v, str)}),)).fetchall()}
    out = {}
    for pid, name in names.items():
        row = seen.get(name) if isinstance(name, str) else None
        n = row["n"] if row else 0
        bits = [f"{n} charge{'' if n == 1 else 's'} under {name}"
                + (f", last {as_date(row['last']):%m/%d/%y}"
                   if n and row["last"] else "")]
        have = (counts.get(payees[pid]) if isinstance(payees[pid], str)
                else None) or []
        if have:
            bits.append("the bill counts " + ", ".join(have) + " today")
        out[pid] = " · ".join(bits)
    return out


def recent_auto_changes(conn, days: int = 1) -> list[dict]:
    """Auto-applied amount drifts for the email digest and the Today alert.

    CONDITION-AWARE. Amount drift is applied without asking, so this
    notice is the only word the user gets that their plan moved — and it
    must not keep repeating after they have dealt with it, merely because
    the window has not aged out.

    So a drift stops being news once the user has been to the bill and
    decided, by either of the two marks a decision leaves:

    1. The amount no longer matches what the drift wrote — they changed it
       to something else. Comparing the amount rather than `synced_at` is
       deliberate: the auto-apply writes `synced_at` itself, so "changed
       since decided_at" cannot tell the drift's own write apart from a
       human's, while the amount can.
    2. `raw.manual_edited_at` is on or after the drift's day — they hand
       edited it, even if they landed on exactly the drifted figure, which
       is the common case when the alert is what sent them there. Only
       hand edits set that stamp; machine paths carry the old one forward.

    (2) cannot false-positive on a fresh drift: a hand-edited amount is
    drift-immune for GRACE_DAYS, so a drift can never be applied to a bill
    that was edited the same day.

    A bill since deleted or deactivated also drops out: an even more
    definitive way of having dealt with it.
    """
    return conn.execute(
        """SELECT p.* FROM bill_proposals p
           WHERE p.status = 'auto'
             AND p.decided_at >= now() - make_interval(days => %s)
             AND EXISTS (SELECT 1 FROM bills b
                          WHERE b.payee = p.payee AND b.active = 1
                            AND round(abs(b.amount)::numeric, 2)
                                = round(p.amount::numeric, 2)
                            AND COALESCE(b.raw ->> 'manual_edited_at', '')
                                < p.decided_at::date::text)
           ORDER BY p.decided_at DESC""", (days,)).fetchall()


# The offers whose payee is the ledger's own spelling of a series (a new
# bill, a fee to attach), read off the rows the pass grouped. Every other
# kind names a bill or a merchant by the name it is stored under, and the
# offer finds it again by that exact string.
_LEDGER_NAMED_KINDS = ("add", "attach")


def _offer_text(kind, payee, evidence):
    """An offer's payee and evidence as they are filed: a card or account
    number the ledger spelled in full is cut to its last four
    (sync.card_number) wherever the offer names the series in the ledger's
    words, so approving it never makes a bill named by the whole number.
    The id was already made from the uncut words, so a pass that finds
    the same series again finds the same offer."""
    if kind in _LEDGER_NAMED_KINDS:
        payee = card_number.cut(payee)
    ev = dict(evidence or {})
    if isinstance(ev.get("description"), str):
        ev["description"] = card_number.cut(ev["description"])
    return payee, ev


# The offers the detection pass in flight has found, by id (run sets it;
# None outside a pass). Whatever a complete pass did not find again is
# withdrawn at its end (_withdraw_unfound_offers).
_PASS_FOUND: contextvars.ContextVar = contextvars.ContextVar(
    "bill_pass_found", default=None)

# The evidence key a withdrawn-as-no-longer-found offer carries, so the
# pass that finds it again reopens it — and only it: an offer superseded
# for another reason (a bill now covers it, an archive withdrew it, a
# twin was approved) is never reopened by being found.
UNFOUND_MARK = "withdrawn_not_found"


def _insert_proposal(conn, *, pid, kind, payee, amount, bill_type="occurrence",
                     frequency=None, interval=1, next_due=None, evidence=None,
                     status="pending") -> bool:
    # an offer is approved into save_bill, which refuses a cadence past
    # twenty years; one is never filed that could not be approved
    if frequency and cadence_too_long(frequency, interval):
        return False
    # a card payment is never offered as a bill (card_payment_offer)
    if kind == "add" and card_payment_offer(payee, evidence):
        return False
    found = _PASS_FOUND.get()
    if found is not None:
        found.add(pid)
    payee, evidence = _offer_text(kind, payee, evidence)
    now = dt.datetime.now(dt.timezone.utc)
    # An offer to add a series that is still pending takes the series'
    # new next date and evidence each time the pass finds it again: its
    # date then stays current while the series charges, and goes a cycle
    # stale only once it stops (offer_lapsed). True only for a new row.
    #
    # The pass runs in one long transaction, so the refresh takes a row
    # lock only when something changed, and skips an offer a person is
    # deciding right now (the next pass refreshes it): ON CONFLICT DO
    # UPDATE would lock every re-found offer, matched or not, and hold
    # Approve / "Not a bill" on it until the whole pass committed.
    due, ev = as_date(next_due), jsonb(evidence or {})
    row = conn.execute(
        """INSERT INTO bill_proposals
               (id, kind, bill_type, payee, amount, frequency, interval, next_due,
                evidence, status, created_at, decided_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (tenant_id, id) DO NOTHING
           RETURNING id""",
        (pid, kind, bill_type, payee, amount, frequency, interval,
         due, ev, status, now, now if status == "auto" else None)).fetchone()
    if row:
        return True
    # an offer the finder withdrew because it stopped finding it is
    # offered again, with today's figures, once it is found again
    if status == "pending" and conn.execute(
            """UPDATE bill_proposals SET status = 'pending', decided_at = NULL,
                      payee = %s, amount = %s, bill_type = %s, frequency = %s,
                      interval = %s, next_due = %s, evidence = %s,
                      created_at = %s
               WHERE id = (SELECT id FROM bill_proposals
                           WHERE id = %s AND kind = %s
                             AND status = 'superseded'
                             AND jsonb_exists(evidence, %s)
                           FOR UPDATE SKIP LOCKED)""",
            (payee, amount, bill_type, frequency, interval, due, ev, now,
             pid, kind, UNFOUND_MARK)).rowcount:
        return True
    if kind == "add":
        conn.execute(
            """UPDATE bill_proposals SET next_due = %s, evidence = %s
               WHERE id = (SELECT id FROM bill_proposals
                           WHERE id = %s AND status = 'pending'
                             AND kind = 'add'
                             AND (next_due IS DISTINCT FROM %s
                                  OR evidence IS DISTINCT FROM %s)
                           FOR UPDATE SKIP LOCKED)""",
            (due, ev, pid, due, ev))
    return False


# Plaid stream frequency → our (frequency, interval). SEMI_MONTHLY has no
# shape here (the stream names no paydays; detection reads them off the
# ledger, _twice_monthly_days) and UNKNOWN says nothing
_PLAID_FREQ = {"WEEKLY": ("WEEKLY", 1), "BIWEEKLY": ("WEEKLY", 2),
               "MONTHLY": ("MONTHLY", 1), "ANNUALLY": ("YEARLY", 1)}


def propose_from_plaid_streams(conn, streams: list[dict],
                               today: dt.date | None = None) -> dict:
    """Plaid's recurring streams as a CROSS-CHECK for detection: a mature,
    active stream whose merchant no active bill covers — and no pending
    proposal of ours already names — becomes a pending proposal with the
    evidence saying it came from Plaid (stream id, status, dates, how many
    charges Plaid saw). Approve/reject like any other; never auto-applied,
    because Plaid's amount is an average and its merchant grouping is its
    own. Idempotent per stream (the proposal id is the stream id)."""
    today = today or localtime.household_day(conn)
    stats = {"streams": len(streams), "proposed": 0, "covered": 0, "skipped": 0}
    # active bills, and the ones the household archived by hand: a stream
    # for such a merchant is one it declined to track. A bill detection
    # retired is not a decision and covers nothing (_declined_bills).
    bills = conn.execute(
        "SELECT payee, merchant, amount, raw FROM bills WHERE active = 1"
    ).fetchall() + _declined_bills(conn)
    # an income bill keys on its employer (_rule_key), never on a payroll
    # word another employer's stream carries too
    matchers = [(budget.merchant_matcher(b["merchant"], _rule_key(b)),
                 (b["amount"] or 0) > 0) for b in bills]
    # a stream whose merchant is one a bill already pays is that bill's,
    # whatever its words: by identity first, the words as the fallback
    ids_by_bill = budget.bill_merchant_ids(conn, bills)
    covered_ids = {(mid, (b["amount"] or 0) > 0)
                   for b in bills for mid in (ids_by_bill.get(b["payee"] or "") or ())}
    stream_names = sorted({(st.get("merchant") or "").strip()
                           for st in streams if (st.get("merchant") or "").strip()})
    stream_ids = {r["lname"]: r["id"] for r in conn.execute(
        """SELECT DISTINCT ON (lower(name)) lower(name) AS lname, id::text AS id
             FROM merchants WHERE merged_into IS NULL AND lower(name) = ANY(%s)
            ORDER BY lower(name), (plaid_entity_id IS NULL), created_at""",
        ([n.lower() for n in stream_names],)).fetchall()} if stream_names else {}
    # Keyed by (payee token, DIRECTION). Payee alone collides across the
    # two directions: a household that both pays and is paid by the same
    # counterparty (a rent payment and a roommate's reimbursement, a card
    # bill and its refund stream) would get one proposal for whichever
    # direction was seen first and silently lose the other. `income` is absent on
    # bill proposals and True on income ones, which is what the matcher
    # loop above compares against too.
    # An income offer is keyed on its employer for the same reason.
    pending_keys = set()
    for r in conn.execute("SELECT payee, evidence FROM bill_proposals "
                          "WHERE status='pending' AND kind='add'").fetchall():
        inc = bool(as_dict(r["evidence"]).get("income"))
        pending_keys.add((_offer_key(r["payee"] or "", inc), inc))
    for st in streams:
        if not st.get("is_active") or st.get("status") not in ("MATURE", "EARLY_DETECTION"):
            stats["skipped"] += 1
            continue
        fq = _PLAID_FREQ.get((st.get("frequency") or "").upper())
        if not fq or not st.get("amount"):
            stats["skipped"] += 1
            continue
        text = f"{st.get('merchant','')} {st.get('description','')}".lower()
        income = st.get("direction") == "inflow"
        smid = stream_ids.get((st.get("merchant") or "").strip().lower())
        if (smid and (smid, income) in covered_ids) or any(
                m(text) and inc == income for m, inc in matchers):
            stats["covered"] += 1
            continue
        payee = merchant_dedup.canonical_merchant(st.get("merchant") or st.get("description") or "") \
            or (st.get("merchant") or "?")
        key = _offer_key(payee, income)
        if key and (key, income) in pending_keys:
            stats["covered"] += 1
            continue
        pid = "prop:plaid:" + str(st.get("stream_id") or _sig("plaid", payee, st["amount"]))[:32]
        ok = _insert_proposal(
            conn, pid=pid, kind="add", payee=payee, amount=float(st["amount"]),
            frequency=fq[0], interval=fq[1],
            next_due=st.get("predicted_next_date"),
            evidence={"source": "plaid_recurring", "stream_id": st.get("stream_id"),
                      "status": st.get("status"), "first_date": st.get("first_date"),
                      "last_date": st.get("last_date"), "last_seen": st.get("last_date"),
                      "n": len(st.get("transaction_ids") or []),
                      "description": st.get("description"),
                      "category": st.get("category"), "income": income,
                      "item_id": st.get("item_id")})
        if ok:
            stats["proposed"] += 1
            if key:
                pending_keys.add((key, income))
    return stats


CLAIM_LOCK = "oikonome:bill-claims:{}"

# Does THIS session hold the household's bill-claim lock? One read of
# pg_locks narrowed to this backend; a held advisory lock shows once
# whatever its count, its bigint key (hashtext's signed int4 widened) split
# into classid (high half, all ones for a negative hash) and objid (low).
_CLAIMS_HELD_SQL = """SELECT EXISTS (
    SELECT 1 FROM pg_locks l,
           (SELECT hashtext('oikonome:bill-claims:' || coalesce(
                current_setting('app.tenant_id', true), ''))::bigint AS h) k
     WHERE l.locktype = 'advisory' AND l.granted
       AND l.pid = pg_backend_pid() AND l.objsubid = 1
       AND l.classid = ((k.h >> 32) & 4294967295)::oid
       AND l.objid = (k.h & 4294967295)::oid) AS held"""


def _claims_first(conn) -> bool:
    """Called first thing by save_bill, rename_bill and restore_bill, so a
    door that forgets the claim lock fails in every test that runs it
    instead of racing in production. Returns True when the writer must
    take the lock itself.

    - No transaction open (every tenant connection is autocommit): the
      caller holds no row lock yet, so the writer's own transaction takes
      the claim lock as its first statement and the order is right by
      construction. Seeding paths and the tests' fixtures write this way.
    - A transaction open that holds the claim lock: nothing to do.
    - A transaction open WITHOUT it: refused. Taking it now, after
      whatever the caller already locked, would invert the lock order
      (erasure.py), so the caller must open its transaction with
      bill_write instead."""
    from psycopg.pq import TransactionStatus
    if conn.info.transaction_status == TransactionStatus.IDLE:
        return True
    if not conn.execute(_CLAIMS_HELD_SQL).fetchone()["held"]:
        raise RuntimeError(
            "a bill write inside a transaction that does not hold the "
            "household's bill-claim lock; open it with bills.bill_write")
    return False


@contextlib.contextmanager
def bill_write(conn):
    """The one way into a transaction that adds a bill, renames one,
    brings one back or changes what it claims: opens the transaction and
    takes the household's bill-claim lock as its first waited-on lock;
    the ceiling lock follows inside the writer.

    Nested inside a transaction that already holds the claim lock it is a
    savepoint and free. Nested inside one that does NOT, it is refused as
    the writers refuse: taking the lock that late is the inversion the
    guard exists to stop, and a savepoint would only hide it. The lock is
    transaction-scoped, so it goes with the outermost commit or rollback;
    there is nothing to release."""
    own = _claims_first(conn)
    with conn.transaction():
        if own:
            hold_bill_claims(conn)
        yield conn


def hold_bill_claims(conn) -> None:
    """Inside the caller's transaction: wait until no other approval in
    the household is between its check for a bill already claiming these
    charges (covering_bill) and the commit of the bill it creates. Two
    approvals of different offers for one merchant ("ACME.COM" and
    "Acme", or one renamed onto the other's charges) would each check
    before the other's bill was visible and both create one, and the plan
    would count the charge twice. Household-wide rather than per charge:
    what a bill claims includes its merchant's names, which are not known
    until the check reads them. Re-entrant within one transaction.

    Keyed by the connection's household; a connection with none set (an
    owner or admin connection) is refused, not given one key shared by
    every such caller across all households."""
    tid = conn.execute("SELECT current_setting('app.tenant_id', true) AS t"
                       ).fetchone()["t"]
    if not tid:
        raise RuntimeError("the bill-claim lock needs a household "
                           "connection")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                 (CLAIM_LOCK.format(tid),))


def apply_proposal(conn, pid: str, action: str, roll: bool = True) -> dict:
    """action = approve | reject. Approving mutates the recurring table.

    The status read and the act on it are one transaction over a LOCKED
    row. As a plain read followed by a write, two clicks on Approve (a
    double-tap, or the same proposal open in two tabs) would both see
    'pending' and both run `_apply_approved`, creating an added bill twice
    or applying an amount change twice.

    A decision that empties the queue also retires the 'proposals' alert,
    here rather than in each door (the app, approve-all, the form page,
    the email button), so none of them can forget to."""
    with conn.transaction():
        # every door (the app, the form page, the email button) gets the
        # claim lock here, before the row lock, as _decide_proposal takes
        # it. A reject takes it too: it answers the offer's twins, and an
        # approval of one of them must commit before the reject reads
        # which twins are still pending, or it would overwrite that answer
        hold_bill_claims(conn)
        # An offer to add a merchant to a bill is rewritten by a rename of
        # that merchant, which holds identity, then the offers, bills and
        # rows. Holding the offer alone, this would wait on a bill the
        # rename holds while the rename waits on the offer: so it takes its
        # turn on identity first, and then reads the offer as renamed.
        kind = conn.execute("SELECT kind FROM bill_proposals WHERE id = %s",
                            (pid,)).fetchone()
        if kind and kind["kind"] == "merchant":
            from ..sync.reanchor import bounded_lock_wait
            from .merchant_identity import _lock_identity
            with bounded_lock_wait(conn):
                _lock_identity(conn)
        p = conn.execute(
            "SELECT * FROM bill_proposals WHERE id = %s FOR UPDATE",
            (pid,)).fetchone()
        if not p or p["status"] not in ("pending",):
            return {"error": "unknown or already-decided proposal"}
        if action == "reject":
            # the list shows one offer per series, so "not a bill" answers
            # the series: its twins at other amounts go with it
            conn.execute("UPDATE bill_proposals SET status='rejected', "
                         "decided_at=now() WHERE id = ANY(%s) "
                         "AND status = 'pending'",
                         ([pid] + proposal_twins(conn, p),))
            r = {"rejected": p["payee"]}
        elif action != "approve":
            return {"error": f"unknown action {action!r}"}
        else:
            try:
                r = _apply_approved(conn, p, as_dict(p["evidence"]), roll)
            except ValueError as e:  # slug collision / bad amount
                # Deliberately swallowed, not raised: the proposal must
                # survive as pending so it can be fixed and re-approved.
                # Nothing else in this block has written yet when
                # _apply_approved raises.
                return {"error": str(e)}
    if not r.get("error") or proposal_superseded(conn, pid):
        # a withdrawn offer (its bill was already tracked) leaves the queue
        # as surely as an approved one
        settle_proposals_alert(conn)
    return r


def proposal_superseded(conn, pid: str) -> bool:
    """Was this offer withdrawn because what it offered already exists?
    An approval that finds its bill already tracked answers an error AND
    withdraws the offer: what the person asked for has happened, so every
    door reports it as settled, not as a failure to retry."""
    row = conn.execute("SELECT status FROM bill_proposals WHERE id=%s",
                       (pid,)).fetchone()
    return bool(row and row["status"] == "superseded")


def settle_proposals_alert(conn) -> bool:
    """Retire the 'proposals' alert once no offer is listed
    (pending_proposals: an unlisted one waits where no page shows it, and
    the alert counts the list). Without this
    the alert stays lit until the next Today build rewrites the snapshot,
    and the person who just worked the queue comes back to find it still
    asking. Best effort, in its own savepoint: the decision has already
    been made and must not be reported as failed over its alert."""
    from . import alerts
    try:
        with conn.transaction():
            if pending_proposals(conn):
                return False
            return alerts.retire(conn, "proposals") > 0
    except Exception as e:                                 # noqa: BLE001
        log.warning("bills: could not settle the proposals alert: %s", e)
        return False


def covering_bill(conn, payee: str, *, besides: str | None = None
                  ) -> str | None:
    """The active bill that already claims the charges a bill named `payee`
    would match (its own key token, or its merchant's tokens; see
    _cover_keys), other than the bill named `besides`, or None. An exact
    name is the narrow case: a second bill keyed on the same token takes
    the same rows, and the plan counts the charge twice."""
    key = budget._key_token(payee or "")
    if not key:
        return None
    cover = _cover_keys(conn.execute(
        "SELECT payee, merchant FROM bills WHERE active = 1"
        " AND payee IS DISTINCT FROM %s", (besides,)).fetchall())
    return cover.get(key)


def _offered_days(ev: dict) -> list[int] | None:
    """The monthly days an offer asks for, as the list save_bill takes as an
    instruction: a single day offered is the bill's whole rule, even when it
    is one of the days the bill is on now."""
    days = ev.get("by_month_day")
    return [days] if isinstance(days, int) and days else (days or None)


def _kept_day(days: list[int], due: dt.date | None) -> int:
    """The one day a rule on `days` keeps when its bill stays due on `due`:
    its only day, whatever date a short month cut it to; of several (a rule
    leaving them for a longer cadence), the one `due` stands for."""
    if len(days) == 1 or due is None:
        return days[0]
    last = calendar.monthrange(due.year, due.month)[1]
    return next((d for d in days
                 if (min(d, last) if d > 0 else last + 1 + d) == due.day),
                due.day)


def _monthly_rule_days(given, day, interval, prev_rec) -> list[int]:
    """The byMonthDay a monthly save writes (see save_bill's `by_month_day`):
    the list it was given, else the bill's several days, else the one day."""
    if isinstance(given, list):
        days = [d for d in given
                if isinstance(d, int) and not isinstance(d, bool)]
        if days:
            return days
    kept = budget.monthly_rule_days(prev_rec if isinstance(prev_rec, dict)
                                    else {})
    if kept and interval == 1:
        return kept
    return [day or 1]


def _payments_a_month(rec) -> float | None:
    """How many payments a rule makes in an average month, or None when the
    rule cannot be read (a restored row can hold anything)."""
    rec = rec if isinstance(rec, dict) else {}
    freq = str(rec.get("frequency") or "").upper()
    try:
        interval = int(rec.get("interval") or 1)
    except (TypeError, ValueError, OverflowError):
        return None
    if freq not in PER_YEAR or interval < 1:
        return None
    return (_monthly(1.0, freq, interval)
            * max(1, len(budget.monthly_rule_days(rec))))


def _kept_amount_on_new_cadence(kept: float, p, ev: dict, old_rec) -> float:
    """The per-payment amount a cadence offer writes when the bill's own
    amount is kept instead of the offer's (a pin, or an offer with no
    starting amount to check against).

    The amount is stored per payment, so it can mean two things across a
    change in how many payments a month there are: the price of a payment,
    which stands, or the bill's share of the month, which has to be divided
    among the new payments or the bill changes size by itself ($4,000 a month
    on two days would be $8,000). The charges the offer read say which: the
    reading nearer the offered amount wins, and an even call keeps the month.
    """
    interval = p["interval"] or 1
    before = _payments_a_month(old_rec)
    after = _payments_a_month(
        {"frequency": p["frequency"], "interval": interval,
         "byMonthDay": _monthly_rule_days(_offered_days(ev), None, interval,
                                          old_rec)})
    offered = abs(float(p["amount"] or 0))
    if not before or not after or not offered:
        return kept
    same_month = round(kept * before / after, 2)
    return kept if abs(offered - kept) < abs(offered - same_month) else same_month


def due_off_rule(prev_raw: dict, frequency, interval, given,
                 next_due) -> str | None:
    """Why a person may not set this due date, or None when they may.

    A bill on several days of the month has nowhere to store one moved
    occurrence: its due date is always one of the rule's days, so a date
    typed off them is refused rather than dropped or turned into a new rule.
    A deposit a few days off its payday still matches. The date the bill
    already holds is not a move, wherever it sits: a form echoing it back
    has nothing to be refused for, and save_bill puts it on the rule."""
    due = as_date(next_due) if next_due else None
    if due is None or str(frequency or "").upper() != "MONTHLY":
        return None
    if due.isoformat() == prev_raw.get("dueOn"):
        return None
    rule = {"frequency": "MONTHLY", "interval": interval,
            "byMonthDay": _monthly_rule_days(given, None, interval,
                                             prev_raw.get("recurrence"))}
    days = budget.monthly_rule_days(rule)
    if not days or due in budget._occurrences_in_month(
            {"recurrence": rule, "anchor": due}, due.year, due.month):
        return None
    return (f"This is paid on the {budget.month_days_words(days)} of each "
            "month, so its next date has to be one of those days. A payment "
            "a few days either side still counts. To change the days, pick "
            "another cadence.")


def roll_passed_due(conn, payee: str) -> None:
    """Move one bill's due date on to its series' next occurrence when the
    date it holds has already passed — what the nightly roll would do
    tonight, done at the moment the bill is created."""
    import collections
    _advance_due_dates(conn, localtime.household_day(conn),
                       collections.Counter(), payee=payee)


def _apply_approved(conn, p, ev, roll: bool = True) -> dict:
    note = None
    if p["kind"] == "add":
        # An offer made before the person added the bill themselves (the
        # detection pass and a hand save can cross) must not create a
        # second bill for the same charge, nor overwrite the hand-entered
        # one with the detected amount and cadence. The nightly would
        # retire the offer as superseded; approving it early does the same.
        # The withdrawn id is recorded on the covering bill, as every
        # other withdrawal is: archived and deleted, that bill releases it
        # (_release_withdrawn) — unrecorded, the deterministic id would
        # block the same offer for good. A bill gone since the read covers
        # nothing, and the offer is approved as asked.
        by = covering_bill(conn, p["payee"] or "")
        if by is not None and conn.execute(
                "UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || "
                "jsonb_build_object('archive_withdrew', "
                "COALESCE(raw->'archive_withdrew', '[]'::jsonb) || %s::jsonb) "
                "WHERE payee=%s AND active=1",
                (jsonb([p["id"]]), by)).rowcount:
            conn.execute("UPDATE bill_proposals SET status='superseded', "
                         "decided_at=now() WHERE id=%s", (p["id"],))
            return {"error": f"'{by}' is already tracked — this offer "
                             "was withdrawn"}
        save_bill(conn, payee=p["payee"], amount=p["amount"],
                  bill_type=p["bill_type"], frequency=p["frequency"],
                  interval=p["interval"] or 1, next_due=p["next_due"],
                  category=ev.get("category"), source="detected",
                  last_seen=ev.get("last_seen"),
                  by_month_day=_offered_days(ev),
                  income=bool(ev.get("income")), manual_touch=False,
                  # approving an offer to add the bill is the explicit ask
                  # for it, even when an archived bill of that name exists
                  revive=True)
        # The offer dated its next charge when it was written, from charges
        # that may be weeks old. Approved after that date has passed, the
        # bill would open "overdue" for a day it was not yet a bill; the
        # nightly roll would move it on tonight, so it is moved on now.
        # A caller about to change the cadence rolls afterwards, on the
        # cadence the bill ends up with.
        if roll:
            roll_passed_due(conn, p["payee"])
    elif p["kind"] == "remove":
        # retired by detection's own offer — not a decision about the
        # merchant (_declined_bills), so it silences nothing
        # a bill the household already archived by hand keeps that mark: a
        # stale remove offer approved afterwards must not turn their
        # decision into detection's and bring its offers back
        #
        # Retired by detection, the bill lets go of the offers that would
        # stop its merchant being offered again when the series resumes:
        # the ones recorded on it (_release_withdrawn), and the approved
        # offer that created it — offer ids are deterministic, so a
        # resumed series at the same price and cadence derives that very
        # id, and the approved row would swallow the new offer.
        prev = conn.execute("SELECT raw FROM bills WHERE payee=%s "
                            "AND active = 1 FOR UPDATE",
                            (p["payee"],)).fetchone()
        n = conn.execute("UPDATE bills SET active=0, synced_at=now(), "
                         "raw = CASE "
                         "WHEN raw->>'archived_by' = 'user' THEN raw "
                         "ELSE (COALESCE(raw, '{}'::jsonb) - 'archive_withdrew') "
                         "|| '{\"archived_by\": \"detection\"}'::jsonb END "
                         "WHERE payee=%s AND active = 1", (p["payee"],)).rowcount
        if n and prev is not None \
                and as_dict(prev["raw"]).get("archived_by") != "user":
            _release_withdrawn(conn, prev["raw"])
            conn.execute("DELETE FROM bill_proposals WHERE kind='add' "
                         "AND status='approved' AND payee=%s", (p["payee"],))
        if n == 0:
            if conn.execute("SELECT 1 FROM bills WHERE payee=%s",
                            (p["payee"],)).fetchone():
                # already archived (by hand, before or after this offer):
                # the offer is moot, and approving it must not stamp the
                # bill as retired by detection — that would undo a
                # household's archive written before the mark existed
                conn.execute("UPDATE bill_proposals SET status='superseded', "
                             "decided_at=now() WHERE id=%s", (p["id"],))
                return {"ok": True, "superseded": True}
            # bill renamed/deleted since — don't mark this approved
            return {"error": f"bill '{p['payee']}' no longer exists"}
    elif p["kind"] == "attach":
        # a fee joins the bill it rides with: the proposal's payee is the
        # fee's own label, the evidence names the bill. The host row is
        # LOCKED for the read-modify-write of its companions list: two
        # attach proposals for the same bill are two proposal rows, so the
        # proposal lock above never contends, and without this lock the
        # later write would replace the whole companions key with a list
        # computed before the first landed — one fee silently lost.
        host = conn.execute("SELECT * FROM bills WHERE payee = %s FOR UPDATE",
                            (ev.get("bill_payee") or "",)).fetchone()
        if host is None or not host["active"]:
            return {"error": f"bill '{ev.get('bill_payee')}' no longer exists"}
        raw = as_dict(host["raw"])
        have = companions_of(raw)
        new = {"tokens": str(ev.get("tokens") or p["payee"]),
               "amount": abs(float(p["amount"] or 0)),
               "window_days": int(ev.get("window_days")
                                  or COMPANION_WINDOW_DAYS)}
        if not any(c["tokens"] == budget._tokens(new["tokens"]) for c in have):
            companions = ([{"tokens": c["label"], "amount": c["amount"],
                            "window_days": c["window_days"]}
                           for c in have] + [new])
            # merge just the companions key — a whole-raw overwrite from an
            # unlocked read would race a concurrent save of the host
            conn.execute("UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || %s::jsonb, "
                         "synced_at=now() WHERE id=%s",
                         (jsonb({"companions": companions}), host["id"]))
            apply_txn_categories(conn, bill_id=host["id"])
    elif p["kind"] == "merchant":
        # a merchant joins the bill's identity: the proposal's payee is the
        # merchant's display name, the evidence names the bill. Locked
        # read-modify-write of the names list, as for a fee.
        host = conn.execute("SELECT * FROM bills WHERE payee = %s FOR UPDATE",
                            (ev.get("bill_payee") or "",)).fetchone()
        if host is None or not host["active"]:
            return {"error": f"bill '{ev.get('bill_payee')}' no longer exists"}
        raw = as_dict(host["raw"])
        ident = _identity(conn, budget.bill_refs(raw) + [p["payee"]])
        # they accepted an identity change: the list is theirs from here,
        # so the nightly's "waiting on the person" mark is answered
        ident["merchant_pinned"] = True
        conn.execute("UPDATE bills SET raw = "
                     "(COALESCE(raw, '{}'::jsonb) - 'merchant_offered') "
                     "|| %s::jsonb, synced_at=now() WHERE id=%s",
                     (jsonb(ident), host["id"]))
        apply_txn_categories(conn, bill_id=host["id"])
    elif p["kind"] == "amount_change":
        # locked: the staleness check below and the write are one decision
        bill = conn.execute("SELECT * FROM bills WHERE payee = %s FOR UPDATE",
                            (p["payee"],)).fetchone()
        if bill is None or not bill["active"]:
            return {"error": f"bill '{p['payee']}' no longer exists"}
        old = as_dict(bill["raw"])
        # The offer was "this amount -> that one". If the person has since
        # typed a different amount in, or pinned the amount, approving the
        # old offer would overwrite their answer with the machine's: it is
        # withdrawn instead, as the nightly withdraws an offer the bill has
        # moved past.
        try:
            offered_from = round(abs(float(ev.get("old"))), 2)
        except (TypeError, ValueError, OverflowError):
            offered_from = None
        if (old.get("lock_amount") or offered_from is None
                or abs(abs(float(bill["amount"] or 0)) - offered_from) > 0.005):
            conn.execute("UPDATE bill_proposals SET status='superseded', "
                         "decided_at=now() WHERE id=%s", (p["id"],))
            return {"error": f"'{p['payee']}' has changed since this offer "
                             "was made — it was withdrawn"}
        rec = _recurrence.of(old)
        bmd = rec.get("byMonthDay") or []
        # the schedule stays; only the amount moves, and save_bill files
        # the amount it replaces under the bill's history so the earlier
        # payments stay recognised. manual_touch=False: approving a
        # machine proposal is not a hand-edit of the amount.
        save_bill(conn, payee=p["payee"], amount=p["amount"],
                  bill_type=old.get("bill_type", "occurrence"),
                  frequency=rec.get("frequency"),
                  interval=rec.get("interval") or 1, next_due=bill["due_on"],
                  category=bill["category"], source=old.get("source", "detected"),
                  last_seen=ev.get("charged_on") or old.get("lastDueOn"),
                  by_month_day=bmd[0] if bmd else None,
                  income=(bill["amount"] or 0) > 0, manual_touch=False)
    elif p["kind"] in ("frequency_change", "type_change"):
        # locked after the proposal row (the order every approval and rename
        # takes): the staleness check below and the write are one decision
        bill = conn.execute("SELECT * FROM bills WHERE payee = %s FOR UPDATE",
                            (p["payee"],)).fetchone()
        # an archived bill is out of the schedule, as for the remove,
        # attach and merchant kinds: a cadence change approved from a stale
        # list must not edit, or bring back, a bill the person archived
        if bill is None or not bill["active"]:
            return {"error": f"bill '{p['payee']}' no longer exists"}
        old = as_dict(bill["raw"])
        # The offer carries the amount and due date it was worked out from.
        # An amount typed in since, a drift, or a due date typed in since
        # all mean the bill has moved past the offer: approving it would
        # write the offer's stale amount over the person's or their date.
        # It is withdrawn instead; the nightly offers it again from the
        # bill as it is now if the cadence still fits. The nightly rolling
        # the due date along the bill's own schedule is not such a move
        # (see _rolled_on): the approval keeps the later date. A pinned price is
        # not such a move — the pin is about the amount, the offer about
        # the cadence — so it only changes what the approval writes
        # (below), never whether it may.
        pinned = bool(old.get("lock_amount"))
        if _cadence_offer_is_stale(bill, old, ev):
            conn.execute("UPDATE bill_proposals SET status='superseded', "
                         "decided_at=now() WHERE id=%s", (p["id"],))
            return {"error": f"'{p['payee']}' has changed since this offer "
                             "was made — it was withdrawn"}
        amount = p["amount"]
        if p["kind"] == "frequency_change" and (
                pinned or ev.get("old_amount") is None):
            # the pin owns the amount, and the machine's figure does not move
            # it: the bill costs what it did, on the new cadence. An offer
            # filed before it recorded its starting amount cannot be checked
            # against the bill, so it changes the cadence alone too. Not for
            # a type change — there the amount changes meaning (one charge's
            # price against a month's pool), so the pinned price written
            # as the new figure would be wrong in kind: a $6 coffee pinned
            # per charge would become a $6-a-month envelope overrun every
            # month, which drift never corrects on a pinned bill. The
            # offer's own figure is written and the pin is dropped (below).
            kept = abs(float(bill["amount"] or 0))
            if kept:
                amount = _kept_amount_on_new_cadence(
                    kept, p, ev, old.get("recurrence"))
                if pinned and abs(amount - kept) > 0.005:
                    note = (f"the pinned ${kept:,.2f} is now ${amount:,.2f} a "
                            "payment, so the bill comes to the same each "
                            "month — the pin stays")
        # never earlier than the bill's own due date: an offer without a
        # recorded starting date must not undo a roll the nightly made
        next_due = stored_date(p["next_due"])
        if bill["due_on"] and (next_due is None or next_due < bill["due_on"]):
            next_due = bill["due_on"]
        # manual_touch=False: approving a machine proposal is not a hand-edit
        # of the AMOUNT — it must not (re)start the drift grace window
        save_bill(conn, payee=p["payee"], amount=amount,
                  bill_type=p["bill_type"], frequency=p["frequency"],
                  interval=p["interval"] or 1, next_due=next_due,
                  category=bill["category"], source=old.get("source", "detected"),
                  last_seen=ev.get("last_seen") or old.get("lastDueOn"),
                  by_month_day=_offered_days(ev),
                  income=(bill["amount"] or 0) > 0, manual_touch=False)
        if pinned and p["kind"] == "type_change":
            # the pin was on a per-charge price, which a pool has no longer;
            # carried onto the machine's pool figure it would stop drift from
            # ever correcting a number the person never set
            conn.execute("UPDATE bills SET raw = raw - 'lock_amount' "
                         "WHERE id=%s", (bill["id"],))
            note = ("the pinned amount was a per-charge price, so the pin "
                    "was cleared — pin the new amount if it is right")
    conn.execute("UPDATE bill_proposals SET status='approved', "
                 "decided_at=now() WHERE id=%s", (p["id"],))
    out = {"approved": p["payee"], "kind": p["kind"]}
    if note:
        out["note"] = note
    return out


# ---- ledger scan --------------------------------------------------------


def _ledger_rows(conn, today: dt.date, *, include_pending: bool = False,
                 merchant_ids: list[str] | None = None,
                 tokens: bool = True) -> list[dict]:
    """Candidate spend rows: same universe as the budget's spend definition,
    limited to depository/credit accounts.

    `merchant_ids` narrows the universe to the rows of those merchants —
    what a schedule made only of identity bills can ever match, a few
    hundred rows of a multi-year ledger instead of all of it. `tokens`
    off leaves each row's word set unbuilt (None): an identity matcher
    reads the merchant id alone, and tokenising thousands of descriptors
    for it was most of the Bills page's cost; a text matcher builds the
    set the first time it needs it."""
    from . import links
    since = today - dt.timedelta(days=LOOKBACK_MONTHS * 31)
    shadows = links.shadow_ids(conn)              # linked non-primaries
    narrow = ("AND t.merchant_id::text = ANY(%s)" if merchant_ids is not None
              else "")
    narrow_p = (merchant_ids,) if merchant_ids is not None else ()
    out = []
    for r in conn.execute(
            # Raw descriptor, deliberately: detection matches on the tokens
            # the bank sends, and the payee it lands on becomes the bill's
            # match key (budget._key_token(payee)) — a display rename here
            # would create bills whose key matches no transaction text.
            f"""SELECT t.id, t.date, t.amount, {budget.MATCH_PAYEE_SQL} AS payee,
                       t.name, t.account_id,
                       COALESCE(t.category_override, t.category_primary, '') AS category,
                       {budget.FOOD_SQL} AS is_food,
                       -- and the merchant the ledger files it under: a
                       -- bill pays merchants, not letters
                       t.merchant_id::text AS merchant_id
                FROM transactions t JOIN accounts a ON a.id = t.account_id
                WHERE t.removed = 0 AND (t.pending = 0 OR %s) AND t.amount > 0
                  AND a.type IN ('depository', 'credit')
                  AND COALESCE(t.category_detailed,'') != 'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT'
                  AND COALESCE(t.category_override, t.category_primary, '') NOT IN
                      ('TRANSFER_OUT','TRANSFER_IN','INCOME','BANK_FEES')
                  -- exclude linked shadow accounts, else a
                  -- multi-source account's duplicated charges look like a
                  -- denser series → phantom bills / wrong cadence
                  AND NOT (t.account_id = ANY(%s))
                  -- business spend must not become a PERSONAL bill.
                  -- Entity money is its own section; without this an
                  -- entity's recurring charges would read as personal bills.
                  {budget.PERSONAL_ONLY_SQL}
                  {narrow}
                  AND t.date >= %s AND t.date <= %s
                ORDER BY t.date, t.id""",
            (bool(include_pending), shadows, *narrow_p, since, today)).fetchall():
        text = budget.match_text(r["payee"], r["name"])
        out.append({"id": r["id"],
                    "date": as_date(r["date"]), "amount": r["amount"],
                    "payee": r["payee"] or "?", "category": r["category"],
                    # the bank's own line, beside the payee: the month's
                    # bill matching reads the two together (_sibling_claims)
                    "name": r["name"],
                    "account_id": r["account_id"],
                    "merchant_id": r["merchant_id"],
                    "is_food": bool(r["is_food"]), "text": text,
                    "tokens": budget._tokens(text) if tokens else None,
                    # the lead token groups rows for DETECTION; health
                    # never reads it, so it rides with the word sets
                    "key": budget._key_token(r["payee"] or "") if tokens else None})
    return out


def _events(rows: list[dict]) -> list[dict]:
    """Merge same-day rows for one merchant into one event. `txns` keeps
    the charges behind it ({txn_id, amount}) where the rows carry their
    id, so whose a payment was can be asked of the charges themselves."""
    by_day: dict[dt.date, dict] = {}
    for r in rows:
        e = by_day.setdefault(r["date"], {"date": r["date"], "amount": 0.0,
                                          "payee": r["payee"],
                                          "category": r["category"],
                                          "is_food": r["is_food"],
                                          "txns": []})
        e["amount"] += r["amount"]
        if r.get("id") is not None:
            e["txns"].append({"txn_id": str(r["id"]), "amount": r["amount"]})
    return sorted(by_day.values(), key=lambda e: e["date"])


def _withdrawn_rows(conn, today: dt.date) -> list[dict]:
    """Posted charges the bank feed later took back, shaped like
    _ledger_rows' rows so a bill's matcher reads them unchanged.

    They are loaded by the budget's own reader (budget.withdrawn_rows) —
    the evidence the overdue line uses to say "withdrawn by the bank feed",
    with the same excluded accounts and account types — so the Bills page
    and Today cannot disagree about which charges were withdrawn. They are
    never spend and never a match: only proof that a bill WAS charged."""
    since = today - dt.timedelta(days=LOOKBACK_MONTHS * 31)
    out = []
    for r in budget.withdrawn_rows(conn, since, today + dt.timedelta(days=1),
                                   budget.load_config(conn)):
        text = budget.match_text(r["payee"], r["name"])
        out.append({"date": as_date(r["date"]), "amount": float(r["amount"]),
                    "payee": r["payee"] or "?", "category": r["category"],
                    "is_food": bool(r["is_food"]),
                    "merchant_id": r["merchant_id"], "text": text,
                    "tokens": budget._tokens(text)})
    return out


def _withdrawn_after(gone: list[dict], match, after: dt.date,
                     bands) -> list[dt.date]:
    """Dates of the withdrawn charges that would have paid this bill after
    its last live charge, oldest first. A withdrawn twin of a charge that
    is still live sits on or before that charge and says nothing. `bands`
    is budget.bill_amount_bands: a charge withdrawn at the price the bill
    had then is proof the merchant charged, as a live one is for `paid`."""
    return [e["date"] for e in _events(
                [r for r in gone
                 if r["date"] > after
                 and match(r["text"], r["tokens"], r["merchant_id"])])
            if budget.amount_fits(bands, e["amount"], e["date"])]


def _run_from_end(dates: list[dt.date], cycle: int) -> list[dt.date]:
    """Longest consecutive on-cycle run ending at the latest event. Events
    closer than a cycle are skipped (extra charges); a gap beyond tolerance
    ends the run."""
    tol = max(4, round(cycle * 0.22))
    run = [dates[-1]]
    for d in reversed(dates[:-1]):
        gap = (run[-1] - d).days
        if abs(gap - cycle) <= tol:
            run.append(d)
        elif gap < cycle - tol:
            continue
        else:
            break
    return list(reversed(run))


def _twice_monthly_days(run: list[dt.date]) -> list[int] | None:
    """The two days of the month a 14-day run is really paid on (`[15, -1]`:
    -1 is the last day), or None when it is what it looks like. A true
    14-day series stays in phase with its own last date however long it
    runs, and a twice-a-month one cannot: 24 payments a year against 26. So
    a run still in phase is never re-read, and one out of phase must land
    every hit near one payday of a single pair, one hit per payday. Only the
    recent run is judged, so an employer that moved its paydays years ago
    still reads."""
    recent = run[-12:]
    if len(recent) < TWICE_MONTHLY_MIN_HITS:
        return None
    tol = TWICE_MONTHLY_DAY_TOL
    phase = [(recent[-1] - d).days % 14 for d in recent]
    if all(min(g, 14 - g) <= tol for g in phase):
        return None
    months, y, m = [], recent[0].year, recent[0].month
    y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    while y * 12 + m <= recent[-1].year * 12 + recent[-1].month + 1:
        months.append((y, m))
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    fits: dict[tuple[int, int], int] = {}
    for first in range(1, 17):
        for second in range(first + 12, min(first + 18, 31) + 1):
            paydays = [dt.date(y, m, min(a, calendar.monthrange(y, m)[1]))
                       for y, m in months for a in (first, second)]
            miss, seen = 0, set()
            for d in recent:
                near = min(paydays, key=lambda p: abs((p - d).days))
                off = abs((near - d).days)
                if off > tol or near in seen:
                    break
                seen.add(near)
                miss += off
            else:
                fits[(first, second)] = miss
    if not fits:
        return None
    first, second = min(fits, key=fits.get)
    # Month-end paydays moved off weekends cluster on no one day. Any late
    # second day the last day also fits IS the last day (31 clamps to it, and
    # -1 says so plainly).
    if second >= 28 and (first, 31) in fits:
        second = 31
    return [first, -1 if second == 31 else second]


def _fit_cycle(dates: list[dt.date]) -> tuple[tuple, list[dt.date]] | None:
    """Best (cycle_def, run) across supported cycles, longest run wins;
    shorter cycle breaks ties. A 14-day run that is really two fixed days of
    the month comes back as TWICE_MONTHLY.

    Density guard: a run is only valid if the merchant's TOTAL events inside
    the run's span roughly equal the run length — otherwise the skip-close
    logic can thread a 6-month 'cycle' through dense shopping noise."""
    best = None
    for cyc in CYCLES:
        if len(dates) < 2:
            break
        run = _run_from_end(dates, cyc[0])
        if len(run) < 2:
            continue
        span_events = sum(1 for d in dates if run[0] <= d <= run[-1])
        if span_events > len(run) + max(1, len(run) // 3):
            continue
        if best is None or len(run) > len(best[1]):
            best = (cyc, run)
    if best and best[0][0] == 14 and _twice_monthly_days(best[1]):
        best = (TWICE_MONTHLY, best[1])
    return best


def _amount_core(events: list[dict]) -> tuple[list[dict], float]:
    """Events within bill-matching tolerance of the median amount — outliers
    (a bonus paycheck, a one-off big charge) don't break the chain."""
    med = statistics.median(e["amount"] for e in events)
    tol = DETECT_TOL(med)
    return [e for e in events if abs(e["amount"] - med) <= tol], med


def _month_key(d: dt.date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _complete_months(today: dt.date, n: int) -> list[str]:
    """The last n COMPLETE calendar months, oldest first."""
    first = today.replace(day=1)
    out = []
    for _ in range(n):
        first = (first - dt.timedelta(days=1)).replace(day=1)
        out.append(_month_key(first))
    return list(reversed(out))


def _covered_months(conn, months: list[str], today: dt.date) -> float:
    """How many of these complete months the ledger covers (a partial
    first month counts its share), never under one."""
    first = budget.ledger_start(
        conn, budget.excluded_account_ids(budget.load_config(conn)))
    return max(1.0, sum(budget.month_coverage(first, int(m[:4]), int(m[5:]),
                                              today) for m in months))


def _monthly_totals(events, months: list[str]) -> tuple[list[float], list[int]]:
    tot = {m: 0.0 for m in months}
    cnt = {m: 0 for m in months}
    for e in events:
        m = _month_key(e["date"])
        if m in tot:
            tot[m] += e["amount"]
            cnt[m] += 1
    return [tot[m] for m in months], [cnt[m] for m in months]


def _stable(values: list[float], frac: float = ENV_MAD_FRAC) -> bool:
    """Max deviation from the median within frac. (MAD is useless at n=3.)"""
    med = statistics.median(values)
    if med <= 0:
        return False
    return max(abs(v - med) for v in values) <= frac * med


# ---- detection ----------------------------------------------------------


def _cycle_to_proposal(cyc, run, med, events):
    days, freq, iv = cyc
    last = run[-1]
    by_month_day = None
    if cyc == TWICE_MONTHLY:
        by_month_day = _twice_monthly_days(run)
        # past the payday the last deposit paid, which it can land after or
        # before; the next payday is at least thirteen days on
        nxt = _next_occurrence(
            {"frequency": freq, "interval": iv, "byMonthDay": by_month_day},
            last, last + dt.timedelta(days=TWICE_MONTHLY_DAY_TOL + 1))
    elif freq == "MONTHLY":
        # a bill on the 31st posts on the last day of a shorter month: where
        # every date is one day cut to its month's length, that is the day
        by_month_day = max(d.day for d in run)
        if any(d.day != min(by_month_day,
                            calendar.monthrange(d.year, d.month)[1])
               for d in run):
            by_month_day = int(statistics.median(d.day for d in run))
        nxt = (last.replace(day=1) + dt.timedelta(days=32 * iv)).replace(day=1)
        nxt = nxt.replace(day=min(
            by_month_day, calendar.monthrange(nxt.year, nxt.month)[1]))
    else:
        nxt = last + dt.timedelta(days=days)
    return {"cycle_days": days, "frequency": freq, "interval": iv,
            "next_due": nxt.isoformat(), "amount": round(med, 2),
            "by_month_day": by_month_day, "last_seen": last.isoformat(),
            "dates": [d.isoformat() for d in run[-6:]],
            "hits": len(run)}


DETECT_LOCK = "oikonome:bills-detect:{}"


def run_single_flight(conn, today: dt.date | None = None, *,
                      propose: bool = True, wait: bool = False) -> dict | None:
    """`run`, one at a time per household.

    The pass reads the whole multi-year ledger and holds its pooled
    connection throughout, so parallel requests each doing the same pass
    drain the pool every other household reads through. Every entry (the
    on-demand doors and the nightly) goes through this session-level lock
    on the household's key. With `wait=False` a second entrant gets None
    and does no work — the doors answer 409; `wait=True` (the nightly)
    queues behind the pass in flight and then runs its own, since that
    pass may have started before the night's sync landed."""
    from ..db import tenancy
    tid = conn.execute("SELECT current_setting('app.tenant_id', true) AS t"
                       ).fetchone()["t"]
    if not tid:
        raise RuntimeError("bill detection needs a household connection")
    key = DETECT_LOCK.format(tid)
    if wait:
        tenancy.take_lock(conn, "SELECT pg_advisory_lock(hashtext(%s))",
                          (key,))
    elif not tenancy.take_lock(
            conn, "SELECT pg_try_advisory_lock(hashtext(%s)) AS ok",
            (key,))["ok"]:
        return None
    try:
        return run(conn, today, propose=propose)
    finally:
        tenancy.release_lock(conn, key)


def run(conn, today: dt.date | None = None, *, propose: bool = True) -> dict:
    """Nightly detection pass. Returns counters.

    `propose=False` keeps the upkeep of the bills a household already has
    (due dates rolled, amount drift, stopped-bill and changed-cadence
    offers, the merchant names a bill gained) and skips only the search for
    NEW bills and income — for a household that enters its bills by hand
    and has said it does not want those offers every morning."""
    cfg = budget.load_config(conn)
    today = today or localtime.now_local(cfg).date()
    stats = {"proposed_add": 0, "proposed_remove": 0, "proposed_change": 0,
             "proposed_income": 0,
             "drift_applied": 0, "superseded": 0, "due_advanced": 0, "groups": 0}

    rows = _ledger_rows(conn, today)
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if r["key"]:
            groups.setdefault(r["key"], []).append(r)
    stats["groups"] = len(groups)

    # keep each bill's canonical merchant fresh from the feed, give every
    # bill without an identity yet one, and offer the names a payee gained
    backfill_merchants(conn, today=today)
    stats.update(reconcile_bill_merchants(conn, today))
    found: set[str] = set()
    token = _PASS_FOUND.set(found)
    try:
        _detect(conn, rows, groups, today, stats, propose, found)
    finally:
        _PASS_FOUND.reset(token)
    # bills that carry a transaction category stamp the rows they match
    # (and let go of rows they no longer should) — after the maintenance
    # above so a drifted amount's new tolerance is what gets applied
    tc = apply_txn_categories(conn)
    stats["txn_category_applied"] = tc["applied"]
    stats["txn_category_reverted"] = tc["reverted"]
    return stats


def _detect(conn, rows, groups, today, stats, propose, found) -> None:
    """The part of `run` that files and withdraws offers, in one
    transaction. Every offer it files lands in `found`; the ones it
    evaluated and did not find again are withdrawn at its end — and only
    there, so a pass that raises partway withdraws nothing."""
    with conn.transaction():
        # The disabled list is read WITH the rows, in one statement and so one
        # snapshot: read separately, a rename committing between the two reads
        # hands the pass a row under its old name and a config under the new
        # one, and the bill is watched for a night as though it were enabled.
        bills = conn.execute(
            """SELECT b.*,
                      COALESCE((SELECT jsonb_exists(s.config->'disabled_bills',
                                                    b.payee)
                                  FROM tenant_settings s
                                 WHERE jsonb_typeof(s.config->'disabled_bills')
                                       = 'array'), false) AS budget_disabled
                 FROM bills b WHERE b.active = 1
                ORDER BY b.created_on NULLS FIRST, lower(b.payee), b.uid"""
        ).fetchall()
        # what stands before the pass looks: only these can be withdrawn
        # at its end, so an offer that turns pending meanwhile (a restore
        # releasing one) is left for the next pass to judge
        standing = _standing_offers(conn, bills, propose)
        stats["superseded"] += _supersede_covered_offers(conn, bills)
        # A bill the household ARCHIVED is a decision about its series.
        # archive_bill withdraws the standing offer where the button is
        # pressed, but an archived bill a restore writes as data never
        # runs it — so the pass withdraws, too, any pending offer
        # whose rows the archived bill's own rule claims.
        declined_rows = _declined_bills(conn)
        declined = _declined_matchers(conn, declined_rows)
        stats["superseded"] += _withdraw_declined_offers(
            conn, declined_rows, declined, rows, today)

        stats["income_rolled"] = advance_received_income(conn, today)
        _advance_due_dates(conn, today, stats)
        _maintain_bills(conn, bills, rows, today, stats)
        _offer_income_cadence(conn, bills, today, stats)
        # Coverage is read again right before proposing: the maintenance
        # pass above can take seconds on a long fresh history, and a bill
        # the person typed in meanwhile (the setup wizard runs detection as
        # its bills step opens) must count, or the step offers to add the
        # very bill they just added. A save landing after this read is
        # caught when the offer is approved (_apply_approved).
        # Spending bills only: _propose_new looks for spending series, and
        # a paycheck's words ('payroll', its employer) say nothing about
        # whether a debit is already tracked — an income series is covered
        # inside _propose_income.
        active_keys = set(_cover_keys(conn.execute(
            "SELECT payee, merchant FROM bills WHERE active = 1 "
            "AND COALESCE(amount, 0) <= 0 " + _BILL_ORDER).fetchall()))
        if propose:
            # ...and none is filed after: otherwise the morning after
            # archiving a subscription the pass finds the same charges and
            # offers to add it back. Restoring the bill is the way to
            # change that decision.
            _propose_new(conn, groups, active_keys, today, stats,
                         declined=declined)
            _propose_income(conn, today, stats, declined=declined)
        n = _withdraw_unfound_offers(conn, standing, found)
        stats["withdrawn_not_found"] = n
        stats["superseded"] += n


# Only the offers each complete pass judges from the whole history, under
# an id that names the question and nothing that drifts (no rounded amount,
# no month), are swept. A cadence offer (_sig("freq", key, new cycle, old
# cycle)), filed by _maintain_bills / _offer_income_cadence for every bill
# the pass watches, fits the bill's whole matched run.
_UPKEEP_KINDS = ("frequency_change",)
# An attach (_sig("attach", key, bill)) is judged from every fee group in
# the ledger, but only when the pass proposes (_propose_new).
_SEARCH_KINDS = ("attach",)
# Never swept: an add or an amount_change carries a rounded amount or a
# charge month in its id, so a re-reading files a twin under a new id —
# withdrawing the old one would let it come back past a "Not a bill" on
# the twin; a price change is judged only around the due date nearest
# today, so it falls out of view mid-cycle while still true; a removal's
# id carries the month of the last payment and a type change's a rounded
# total. Merchant-name offers and Plaid's streams are other jobs'.


def _standing_offers(conn, bills, propose: bool) -> list[tuple[str, str]]:
    """(id, payee) of each pending offer this pass will judge afresh: a
    cadence offer about a bill the pass watches (active, not paused, with
    a merchant or a word to match by — the bills _maintain_bills walks),
    and, when the pass proposes, every offer to attach a fee."""
    watched = [b["payee"] for b in bills
               if not b["budget_disabled"]
               and (b["merchant"] or budget._key_token(b["payee"] or ""))]
    kinds = list(_UPKEEP_KINDS) + (list(_SEARCH_KINDS) if propose else [])
    return [(r["id"], r["payee"]) for r in conn.execute(
        """SELECT id, payee FROM bill_proposals
            WHERE status = 'pending' AND kind = ANY(%s)
              AND (kind = ANY(%s) OR payee = ANY(%s))""",
        (kinds, list(_SEARCH_KINDS) if propose else [], watched)).fetchall()]


def _withdraw_unfound_offers(conn, standing, found: set) -> int:
    """Withdraw each `standing` offer the pass did not find again: a cadence
    or fee offer on the Bills page is one the finder finds today. Superseded and
    marked (UNFOUND_MARK), so the night it is found again it is offered
    again (_insert_proposal) and a person's Approve on a stale tab is told
    it was withdrawn. Only a row still pending under the same payee
    (a rename moves its offers), whose bill — for an upkeep offer — is
    still watched; a row a person holds right now is skipped (the next
    pass judges it), never waited on: their decision holds the offer while
    waiting on a bill this pass has locked."""
    gone = [(pid, payee) for pid, payee in standing if pid not in found]
    if not gone:
        return 0
    return conn.execute(
        """UPDATE bill_proposals p
              SET status = 'superseded', decided_at = now(),
                  evidence = (CASE WHEN jsonb_typeof(p.evidence) = 'object'
                                   THEN p.evidence ELSE '{}'::jsonb END)
                             || jsonb_build_object(%s::text, true)
            WHERE p.id IN (
                SELECT q.id FROM bill_proposals q
                  JOIN unnest(%s::text[], %s::text[]) AS g(id, payee)
                    ON g.id = q.id AND g.payee IS NOT DISTINCT FROM q.payee
                 WHERE q.status = 'pending'
                   AND (NOT (q.kind = ANY(%s)) OR EXISTS (
                        SELECT 1 FROM bills b
                         WHERE b.payee = q.payee AND b.active = 1
                           AND NOT COALESCE((
                               SELECT jsonb_exists(s.config->'disabled_bills',
                                                   b.payee)
                                 FROM tenant_settings s
                                WHERE jsonb_typeof(s.config->'disabled_bills')
                                      = 'array'), false)))
                 FOR UPDATE OF q SKIP LOCKED)""",
        (UNFOUND_MARK, [g[0] for g in gone], [g[1] for g in gone],
         list(_UPKEEP_KINDS))).rowcount


def _supersede_covered_offers(conn, bills) -> int:
    """Supersede each pending offer to ADD a series one of the active
    `bills` already covers, in the same direction, and record its id on
    that bill the way an archive records what it withdrew: once the bill
    is archived and deleted, delete_bill releases it and the merchant can
    be offered again. Unrecorded, the deterministic offer id would stay superseded
    and block that offer for good. A bill deleted since it was read takes
    no record, and its offer goes back to standing. Returns how many were
    superseded."""
    # Each bill's own text rule, as archive_bill reads an offer (by its
    # payee alone), in its own direction: a paycheck covers paycheck
    # offers only, keyed on its employer (a payroll word would cover every
    # employer's paycheck), and a bill with a merchant covers an offer only
    # when the offer names that whole merchant — one shared word ('City')
    # is another merchant's series.
    # A bill with no merchant yet (typed in by hand, too few charges for
    # one) has only its payee's lead word, and as a token test that word
    # anywhere would take 'Contoso City Life' for a 'City of Springfield' bill:
    # it covers an offer only when the offer leads with the same word.
    rules: dict[bool, list] = {False: [], True: []}
    for b in bills:
        income = (b["amount"] or 0) > 0
        key = _rule_key(b)
        if b["merchant"]:
            m = budget.merchant_matcher(b["merchant"], key)
        elif key:
            def m(text, _key=key, _inc=income):
                return _offer_key(text, _inc) == _key
        else:
            continue
        rules[income].append((b["payee"], m))
    covered: dict[str, list[str]] = {}
    for p in conn.execute("SELECT id, payee, evidence FROM bill_proposals "
                          "WHERE status='pending' AND kind='add'").fetchall():
        income = bool(as_dict(p["evidence"]).get("income"))
        text = p["payee"] or ""
        owner = next((payee for payee, m in rules[income] if m(text)), None)
        if owner is None:
            continue
        if conn.execute("UPDATE bill_proposals SET status='superseded', "
                        "decided_at=now() WHERE id=%s AND status='pending'",
                        (p["id"],)).rowcount:
            covered.setdefault(owner, []).append(p["id"])
    n = 0
    for payee, ids in covered.items():
        # The bills were read without a lock. One the household archived
        # meanwhile keeps the list (restoring or deleting it releases the
        # offer); one detection retired meanwhile has already let go of
        # its list and nothing would release it again, so — like a bill
        # deleted meanwhile — it takes no record and the offer stands.
        if conn.execute(
                "UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || "
                "jsonb_build_object('archive_withdrew', "
                "COALESCE(raw->'archive_withdrew', '[]'::jsonb) || %s::jsonb) "
                "WHERE payee=%s AND (active = 1 "
                "OR raw->>'archived_by' = 'user')",
                (jsonb(sorted(ids)), payee)).rowcount:
            n += len(ids)
        else:
            conn.execute("UPDATE bill_proposals SET status='pending', "
                         "decided_at=NULL WHERE id = ANY(%s) "
                         "AND status='superseded'", (ids,))
    return n


def _cover_keys(bills) -> dict[str, str]:
    """The ledger-group keys the given active bills already cover, each
    mapped to the bill that covers it: a bill's own key token, and its
    merchant's tokens (the bill matcher claims those rows)."""
    out: dict[str, str] = {}
    for b in bills:
        k = budget._key_token(b["payee"] or "")
        if k:
            out.setdefault(k, b["payee"])
        for t in budget._tokens(b["merchant"] or ""):
            out.setdefault(t, b["payee"])
    return out


def _scan_months(rec: dict) -> int:
    """How many months ahead a due-date roll must look to find the NEXT
    occurrence. 14 months covers a yearly bill; a bill on a longer cycle
    (a YEARLY interval of 2, or a MONTHLY interval of 18) has its next
    occurrence 12·N months out, and a fixed 14-month scan would find
    nothing, leaving `due_on` in the past and the Bills page calling a bill
    paid on its day "overdue" every day after."""
    return max(14, budget._cycle_days(rec) // 30 + 3)


def _advance_due_dates(conn, today, stats, payee: str | None = None):
    """Roll each bill's due_on forward to the next projected occurrence once
    it passes (the page's 'Next due' column and the email's 'due within 7
    days' section read due_on directly). `payee` rolls that one bill."""
    for b in conn.execute(
            "SELECT id, due_on, raw FROM bills WHERE active = 1 "
            "AND (%s::text IS NULL OR payee = %s) " + _BILL_ORDER,
            (payee, payee)).fetchall():
        raw = as_dict(b["raw"])
        rec = _recurrence.of(raw)
        # One bill whose stored date or cycle is out of range (written
        # before the twenty-year cycle bound, or by an older install) is
        # left where it is: raising here would roll back the whole night's
        # bill maintenance for the household, every night, over one row.
        try:
            due = as_date(b["due_on"])
            if (raw.get("bill_type") == "envelope" or not due
                    or due >= today or not rec.get("frequency")):
                continue  # envelope/one-time/current bills keep their anchor
            nxt = _next_occurrence(rec, due, today)
            if nxt is not None:
                as_date(nxt)            # a date the product can read back
        except (TypeError, ValueError, OverflowError) as e:
            log.warning("bill %s: due date not rolled (%s)", b["id"], e)
            continue
        if not nxt:
            continue
        delta = {"dueOn": nxt.isoformat()}
        if not raw.get("lastDueOn"):
            # the series' first due date has passed — it has history now, so
            # the new-series floor must not travel forward with the anchor
            delta["lastDueOn"] = due.isoformat()
        # merge only the keys this pass owns — a whole-raw overwrite from
        # the loop's snapshot read would race a user's concurrent save and
        # lose whatever they had just written (lock_amount, companions, …)
        if _roll_due(conn, b, nxt, delta):
            stats["due_advanced"] += 1


def _next_occurrence(rec: dict, due: dt.date,
                     today: dt.date) -> dt.date | None:
    """The first occurrence on or after `today` of a series anchored at
    `due`, or None when the scan finds none."""
    bill = {"recurrence": rec, "anchor": due}
    y, m = today.year, today.month
    for _ in range(_scan_months(rec)):
        for d in budget._occurrences_in_month(bill, y, m):
            if d >= today:
                return d
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    return None


def _roll_due(conn, snap, nxt: dt.date, delta: dict) -> bool:
    """Write a computed due-date roll only if the schedule it was computed
    from is still the bill's schedule. The roll is derived from a snapshot
    read without a lock; a hand edit to the due date or recurrence that
    commits in between must win, not be replaced by a date projected from
    the old anchor — and a slow pass must not write a due date back over a
    roll a later pass already made. Returns whether the row was written."""
    raw = as_dict(snap["raw"])
    cur = conn.execute(
        "UPDATE bills SET due_on=%s, raw = COALESCE(raw, '{}'::jsonb) || %s::jsonb, "
        "synced_at=now() WHERE id=%s AND active = 1 "
        "AND due_on IS NOT DISTINCT FROM %s "
        "AND COALESCE(raw->'recurrence', '{}'::jsonb) = %s::jsonb "
        "AND COALESCE(raw->>'bill_type', '') = %s",
        (nxt, jsonb(delta), snap["id"], as_date(snap["due_on"]),
         jsonb(raw.get("recurrence") or {}), raw.get("bill_type") or ""))
    return cur.rowcount > 0


def advance_received_income(conn, today: dt.date | None = None) -> int:
    """Roll an income series' due_on to the next occurrence the moment its
    deposit posts. Without it, on payday the Next column sits on today's
    date until the nightly pass — a received paycheck due today is stale
    chrome, unlike an unpaid bill due today, which is actionable.

    Evidence bar mirrors match_occurrences: a posted non-transfer inflow
    on a depository account (budget._inflow_rows), amount within
    max($30, 25%), merchant/key-matched, dated inside the occurrence's
    own window and not before the last received occurrence. Called from
    the Bills page load (cheap: income rows only, idempotent) and the
    nightly detect; the nightly _advance_due_dates still rolls unpaid
    past-due rows regardless."""
    today = today or localtime.household_day(conn)
    n = 0
    due_rows = conn.execute(
        "SELECT id, payee, amount, due_on, merchant, raw FROM bills "
        "WHERE active = 1 AND amount > 0 AND due_on IS NOT NULL "
        "AND due_on <= %s", (today,)).fetchall()
    ids = budget.bill_merchant_ids(conn, due_rows)
    for b in due_rows:
        raw = as_dict(b["raw"])
        rec = _recurrence.of(raw)
        due = as_date(b["due_on"])
        if raw.get("bill_type") == "envelope" or not rec.get("frequency"):
            continue
        window = max(3, min(budget.PREPAY_MATCH_DAYS,
                            budget._cycle_days(rec) // 2))
        match = budget.merchant_matcher(
            b["merchant"], budget._key_token(b["payee"] or ""),
            ids.get(b["payee"] or ""))
        tol = budget.bill_tolerance(float(b["amount"]))
        # a stored floor that does not read as a date (a row written before
        # restore learned to drop one) is no floor, never a night lost
        floor = stored_date(raw.get("lastDueOn"))
        received = False
        for r in budget._inflow_rows(conn, due - dt.timedelta(days=window),
                                     min(today, due + dt.timedelta(days=window))
                                     + dt.timedelta(days=1)):
            if floor is not None and as_date(r["date"]) <= floor:
                continue    # that deposit belongs to the previous occurrence
            if abs(float(r["amount"]) - float(b["amount"])) > tol:
                continue
            if match(budget.match_text(r["payee"], r["name"]), None,
                     budget.row_merchant_id(r)):
                received = True
                break
        if not received:
            continue
        bill = {"recurrence": rec, "anchor": due}
        # roll ONE cycle at a time — the first occurrence
        # strictly after the received due, even if that is still in the
        # past. A row multiple cycles behind (missed nightly runs) must not
        # let one deposit vault the schedule to the first future due; the
        # next call rolls again only if THAT occurrence's own deposit
        # evidence exists.
        nxt, (y, m) = None, (due.year, due.month)
        for _ in range(_scan_months(rec)):
            for d in budget._occurrences_in_month(bill, y, m):
                if d > due:
                    nxt = d
                    break
            if nxt:
                break
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        if not nxt:
            continue
        # merge only this pass's keys, and only onto the schedule the roll
        # was computed from — see _roll_due
        if _roll_due(conn, b, nxt, {"lastDueOn": due.isoformat(),
                                    "dueOn": nxt.isoformat()}):
            n += 1
    return n


def _refill_like(events: list[dict]) -> bool:
    """Prepaid-card fingerprint: charges cluster on a few discrete amounts
    (gift-card $30/$50 top-ups). Restaurant/grocery totals almost never
    repeat exactly."""
    amts = [round(e["amount"], 2) for e in events]
    if len(amts) < 4:
        return False
    top2 = sorted((amts.count(v) for v in set(amts)), reverse=True)[:2]
    return sum(top2) >= 0.6 * len(amts)


def _companion_context(conn, groups):
    """What the auto-suggest needs: every active occurrence bill's already
    attached companions (a covered fee is never proposed as its own bill)
    and, per bill, the dates+accounts of the ledger rows its own group
    holds — the charges a fee would ride beside."""
    covered, hosts = [], []
    for b in conn.execute(
            "SELECT payee, amount, raw FROM bills WHERE active=1 AND amount<0 "
            + _BILL_ORDER).fetchall():
        raw = as_dict(b["raw"])
        if raw.get("bill_type") == "envelope":
            continue
        covered.extend(c["tokens"] for c in companions_of(raw))
        key = budget._key_token(b["payee"] or "")
        rows = groups.get(key) if key else None
        if rows:
            hosts.append({"payee": b["payee"],
                          "events": [(r["date"], r.get("account_id"))
                                     for r in rows]})
    return covered, hosts


def _attach_was_rejected(conn, key: str, bill_payee: str) -> bool:
    """Did the household already turn down riding this fee group with this
    bill? The offer's id is worked out from the bill's name, so after a
    rename it is a new id; the decided row itself follows the rename
    (rename_bill moves its `bill_payee`), so the question is asked of the
    row: the bill it names now, and the fee group its own label leads."""
    return any(budget._key_token(r["payee"] or "") == key
               for r in conn.execute(
                   "SELECT payee FROM bill_proposals WHERE kind = 'attach' "
                   "AND status = 'rejected' "
                   "AND jsonb_typeof(evidence) = 'object' "
                   "AND evidence->>'bill_payee' = %s", (bill_payee,)))


def _cadence_was_rejected(conn, payee: str, cyc, old_cycle: int) -> bool:
    """Did the household already turn down moving this bill from its
    `old_cycle` to this cadence? The offer's id carries the bill's lead
    word, which a rename can change; the decided row follows the rename
    (rename_bill moves its payee), so it is looked up by the bill's
    current name and the move it proposed. The new cycle's length is
    compared too: twice a month and once a month are both stored as
    monthly, and turning down one is no answer about the other."""
    return conn.execute(
        "SELECT 1 FROM bill_proposals WHERE kind = 'frequency_change' "
        "AND status = 'rejected' AND payee = %s AND frequency = %s "
        "AND interval = %s AND jsonb_typeof(evidence) = 'object' "
        "AND evidence->>'old_cycle_days' = %s "
        "AND evidence->>'cycle_days' = %s LIMIT 1",
        (payee, cyc[1], cyc[2], str(old_cycle),
         str(cyc[0]))).fetchone() is not None


def _suggest_attach(conn, key, rws, events, med, hosts, stats):
    """A small, fee-shaped group whose charges land within a few days of
    one bill's charges, on the same account, at least three cycles running
    → propose attaching it to that bill instead of proposing it as a bill.
    Returns True when a proposal was made (or already stands)."""
    group_tokens = set().union(*(r["tokens"] for r in rws))
    if not (group_tokens & FEE_WORDS) or med > COMPANION_MAX_AMOUNT:
        return False
    accounts = {r.get("account_id") for r in rws}
    best, best_hits = None, 0
    for h in hosts:
        hits = 0
        for e in events:
            if any(abs((e["date"] - hd).days) <= COMPANION_WINDOW_DAYS
                   and (ha is None or ha in accounts)
                   for hd, ha in h["events"]):
                hits += 1
        if hits > best_hits:
            best, best_hits = h, hits
    if best is None or best_hits < MIN_HITS:
        return False
    label = max((r["payee"] for r in rws),
                key=lambda p: sum(1 for r in rws if r["payee"] == p))
    if _attach_was_rejected(conn, key, best["payee"]):
        return True
    pid = _sig("attach", key, best["payee"])
    if _insert_proposal(conn, pid=pid, kind="attach", payee=label,
                        amount=round(med, 2), frequency=None, interval=1,
                        evidence={"bill_payee": best["payee"],
                                  "tokens": " ".join(sorted(
                                      group_tokens & budget._tokens(label))
                                      or group_tokens),
                                  "window_days": COMPANION_WINDOW_DAYS,
                                  "hits": best_hits,
                                  "last_seen": events[-1]["date"].isoformat()}):
        stats["proposed_attach"] = stats.get("proposed_attach", 0) + 1
    return True


def _propose_new(conn, groups, active_keys, today, stats, declined=()):
    """`declined` is _declined_matchers: the rows an archived bill's own
    rule claims are its series, and are never offered again; the rest of
    the group (another merchant under the same lead word) still is."""
    months4 = _complete_months(today, 4)
    covered, hosts = _companion_context(conn, groups)
    spend_declined = [m for m, inc in declined if not inc]
    for key, rws in groups.items():
        if key in active_keys or "amazon" in key:
            continue
        # an active bill's key anywhere in this merchant's descriptors
        # means the bill matcher already claims these rows — not a new
        # series
        group_tokens = set().union(*(r["tokens"] for r in rws))
        if group_tokens & active_keys:
            continue
        if spend_declined:
            rws = [r for r in rws
                   if not any(m(r["text"], r["tokens"], r.get("merchant_id"))
                              for m in spend_declined)]
            if not rws:
                continue
        # a fee already attached to a bill rides with that bill — it is
        # never a bill of its own
        if any(ct <= group_tokens for ct in covered):
            continue
        events = _events(rws)
        if len(events) < 2:
            continue
        payee = max((e["payee"] for e in events),
                    key=lambda p: sum(1 for e in events if e["payee"] == p))
        cats = [e["category"] for e in events if e["category"]]
        category = max(set(cats), key=cats.count) if cats else None
        food = any(e["is_food"] for e in events)

        # --- occurrence fingerprint (food excluded by policy) ---
        core, med = _amount_core(events)
        # A key is a lead token, and a city-named merchant ("SPRINGFIELD
        # REC CENTER") shares its key with every café in that city. Judging
        # "food" over the whole group would let one lunch veto a steady,
        # exact-amount monthly membership; the policy is about the SERIES,
        # so it is judged on the amount core that would become the bill.
        food_core = (sum(1 for e in core if e["is_food"]) * 2 > len(core)
                     if core else food)
        amt_by_date = {e["date"]: e["amount"] for e in core}
        fit = _fit_cycle([e["date"] for e in core]) if len(core) >= 2 else None
        # A recency-aware second try: when the whole-history core's run
        # went stale (a provider renamed the series, or the price moved out
        # of the old cluster), the current series lives in the recent events.
        if fit and (today - fit[1][-1]).days > fit[0][0] * 1.5 \
                and len(events) >= 6:
            rcore, rmed = _amount_core(events[-8:])
            rfit = (_fit_cycle([e["date"] for e in rcore])
                    if len(rcore) >= 3 else None)
            if rfit and (today - rfit[1][-1]).days <= rfit[0][0] * 1.5:
                core, med, fit = rcore, rmed, rfit
                food_core = sum(1 for e in core if e["is_food"]) * 2 > len(core)
                amt_by_date = {e["date"]: e["amount"] for e in core}
        occ_ok = False
        # a fee that rides with a bill's charges is offered as a companion
        # of that bill, not as a $1 bill of its own
        if _suggest_attach(conn, key, rws, events, med, hosts, stats):
            continue
        if fit and not food_core and med >= 5:
            cyc, run_dates = fit
            need = MIN_HITS_LONG if cyc[0] >= LONG_CYCLE else MIN_HITS
            fresh = (today - run_dates[-1]).days <= cyc[0] * 1.5
            # a long-cycle run at the 2-hit minimum is thin evidence — only a
            # near-exact repeated amount (how real annual bills bill) counts;
            # with 3+ on-cycle hits the cadence itself is the evidence
            exact = True
            if cyc[0] >= LONG_CYCLE:
                # a long cycle is thin evidence at any run length — real
                # semi-annual/annual bills bill near-exact, and two
                # unrelated charges six months apart do not
                tol = max(5.0, med * 0.05) if cyc[0] >= 300 else max(10.0, med * 0.10)
                exact = (med >= 15
                         and all(abs(amt_by_date[d] - med) <= tol for d in run_dates))
                if exact and len(run_dates) == 2:
                    # …and at the 2-hit minimum, the same merchant string
                    # both times — the group key alone is one lead token
                    payees = {e["payee"] for e in core if e["date"] in run_dates}
                    exact = len(payees) == 1
            if len(run_dates) >= need and fresh and exact:
                # The proposal carries the CURRENT price — the median of
                # the last three on-cycle hits — which is exactly what the
                # drift check will compute once the bill is tracked. With
                # the whole-history median, a bill whose price rose over
                # two years would be approved at the old figure and
                # immediately "drift" to the new one on the next pass — an
                # amount change on a ledger that had not changed.
                # Same idea income uses.
                # …read from the proposal's own merchant string when the
                # core also holds a look-alike neighbour (same key, other
                # shop): its dates can sit on-cycle too
                by_date_payee = {e["date"]: e["payee"] for e in core}
                own = [d for d in run_dates if by_date_payee.get(d) == payee]
                recent_dates = (own or run_dates)[-3:]
                recent_amts = [amt_by_date[d] for d in recent_dates
                               if d in amt_by_date]
                cur_amt = (statistics.median(recent_amts)
                           if recent_amts else med)
                ev = _cycle_to_proposal(cyc, run_dates, cur_amt, core)
                ev["category"] = category
                pid = _sig("add", key, "occurrence", cyc[0], round(cur_amt, -1))
                if _insert_proposal(conn, pid=pid, kind="add", payee=payee,
                                    amount=round(cur_amt, 2), frequency=cyc[1],
                                    interval=cyc[2], next_due=ev["next_due"],
                                    evidence=ev):
                    stats["proposed_add"] += 1
                occ_ok = True

        # --- envelope fingerprint (food only with refill-like amounts) ---
        if occ_ok:
            continue
        recent_events = [e for e in events
                         if _month_key(e["date"]) in months4]
        if food and not _refill_like(recent_events):
            continue
        totals, counts = _monthly_totals(events, months4)
        t3, c3 = totals[-3:], counts[-3:]
        # A utility or medical series bills every month at an amount that
        # moves with the season or the visit — an electric bill, a clinic
        # co-pay — which is exactly what an envelope is for, and never a
        # steady occurrence. Those categories get a wider stability band
        # (the pool is a cap; the month's real number lands in it), and the
        # pool is the trailing average rather than the median so a cold
        # month is covered: a monthly utility with a year of hits and no
        # two alike must propose an envelope, never an occurrence.
        variable_kind = (category or "") in ("RENT_AND_UTILITIES", "MEDICAL")
        if variable_kind and not food:
            # judged over six months, because a utility's billing date
            # slips across month ends (two bills in one month, none the
            # next): present in at least four of the last six months, five
            # or more charges, and the pool is the six-month average — a
            # cold month is covered, a mild one leaves headroom. The
            # average is over the months the ledger covers: a month before
            # it starts is no data, not a $0 bill, and dividing four
            # months of bills by six sets the cap a third short, so every
            # month overflows into the variable verdict.
            months6 = _complete_months(today, 6)
            t6, c6 = _monthly_totals(events, months6)
            present = sum(1 for cc in c6 if cc >= 1)
            avg6 = sum(t6) / _covered_months(conn, months6, today)
            if present >= 4 and sum(c6) >= 5 and avg6 >= ENV_MIN_MONTHLY:
                monthly = round(avg6, 2)
                ev = {"monthly_totals": dict(zip(months6, [round(t, 2) for t in t6])),
                      "charges_per_month": dict(zip(months6, c6)),
                      "category": category,
                      "last_seen": events[-1]["date"].isoformat()}
                pid = _sig("add", key, "envelope", "env6", round(monthly, -1))
                if _insert_proposal(conn, pid=pid, kind="add", payee=payee,
                                    amount=monthly, bill_type="envelope",
                                    evidence=ev):
                    stats["proposed_add"] += 1
                continue
        if (all(c >= 1 for c in c3) and _stable(t3)
                and statistics.median(t3) >= ENV_MIN_MONTHLY
                and (sum(c3) / 3 >= 2 or fit is None or len(fit[1]) < MIN_HITS)):
            monthly = round(statistics.median(t3), 2)
            ev = {"monthly_totals": dict(zip(months4, [round(t, 2) for t in totals])),
                  "charges_per_month": dict(zip(months4, counts)),
                  "category": category,
                  "last_seen": events[-1]["date"].isoformat()}
            pid = _sig("add", key, "envelope", "env", round(monthly, -1))
            if _insert_proposal(conn, pid=pid, kind="add", payee=payee,
                                amount=monthly, bill_type="envelope",
                                evidence=ev):
                stats["proposed_add"] += 1


# ACH/payroll descriptors that bury the employer name as the second token
# ("DIR DEP NORTHWIND…", "ACH PAYROLL ACME"). Stripped only for grouping —
# the proposal still keeps the raw payee label.
_INCOME_NOISE = re.compile(
    r"\b(dir|dd|ach|direct|deposit|dep|payroll|salary|wages|ppd|ccd|"
    r"xfer|transfer|dirdep|dirdepst|web|pos|trace)\b", re.I)


def _income_key(payee: str) -> str | None:
    """Distinctive employer token after stripping ACH/payroll noise words."""
    cleaned = _INCOME_NOISE.sub(" ", payee or "")
    return budget._key_token(cleaned) or budget._key_token(payee)


def _propose_income(conn, today, stats, declined=()):
    """Paycheck-series detection: recurring deposits into bank accounts.
    Bonus-sized outliers fall out via the amount-core filter."""
    from . import links
    since = today - dt.timedelta(days=730)
    shadows = links.shadow_ids(conn)              # see _income_rows
    rows = [{"date": as_date(r["date"]), "amount": -r["amount"],
             "payee": r["payee"] or "?", "category": "INCOME", "is_food": False,
             # what a bill's own rule reads (_income_rows does the same):
             # the matching text, and the merchant an identity is keyed on
             "text": budget.match_text(r["payee"], r["name"]),
             "merchant_id": r["merchant_id"]}
            for r in conn.execute(
                # Raw descriptor: paycheck grouping keys off the ACH text
                # (_income_key strips its noise words), and the merchant map
                # is a retail-display tool that never sees payroll strings.
                f"""SELECT t.date, t.amount, {budget.MATCH_PAYEE_SQL} AS payee,
                          t.name, t.merchant_id::text AS merchant_id
                   FROM transactions t
                   JOIN accounts a ON a.id = t.account_id
                   WHERE t.removed = 0 AND t.pending = 0 AND t.amount <= -200
                     AND a.type = 'depository'
                     -- Household paychecks only: an LLC's client deposits
                     -- into an entity checking account would otherwise be
                     -- proposed (and approved) as personal income.
                     {budget.PERSONAL_ONLY_SQL}
                     -- '' too: sparse sources (SimpleFIN) carry NO category,
                     -- and the LLM flow-guard never assigns INCOME — with
                     -- INCOME-only, their paychecks would be undetectable. The
                     -- cadence/amount-core fit + approve gate screen the
                     -- uncategorized noise this lets in.
                     -- case-folded: rows a CSV import filed under its own
                     -- "Income" label before the label was canonicalized
                     AND UPPER(COALESCE(t.category_override, t.category_primary, ''))
                         IN ('INCOME', '')
                     -- A dual-source account would propose a doubled
                     -- paycheck the user could approve as real
                     AND NOT (t.account_id = ANY(%s))
                     AND t.date >= %s
                   ORDER BY t.date, t.id""", (shadows, since)).fetchall()]
    # deposits an income series the household archived claims are that
    # series: declined, not forgotten (only its own rule — an employer
    # sharing a word, or one whose series detection retired, is news).
    # A series with a merchant identity is matched by the deposit's
    # merchant alone, so the rule is handed the row's merchant id.
    income_declined = [m for m, inc in declined if inc]
    if income_declined:
        rows = [r for r in rows
                if not any(m(r["text"], None, r["merchant_id"])
                           for m in income_declined)]
    groups: dict[str, list[dict]] = {}
    for r in rows:
        k = _income_key(r["payee"])
        if k:
            groups.setdefault(k, []).append(r)
    active_income = {_income_key(r["payee"] or "")
                     for r in conn.execute(
                         "SELECT payee FROM bills WHERE active=1 AND amount > 0"
                     ).fetchall()}
    for key, rws in groups.items():
        if key in active_income:
            continue
        events = _events(rws)
        if len(events) < MIN_HITS:
            continue
        # Amount core from RECENT deposits first: a multi-year raise ladder
        # (or sparse bonuses) pulls the all-history median off the current
        # paycheck, then _amount_core keeps too many off-amount hits and
        # density kills the biweekly fit: a paycheck well above its own
        # two-year median would otherwise produce no proposal at all.
        # Anchor on the last ~6mo (or full history if thinner),
        # then re-select every event near that median so the cadence run
        # can still reach back.
        recent_cut = today - dt.timedelta(days=180)
        recent = [e for e in events if e["date"] >= recent_cut] or events
        _, med = _amount_core(recent)
        # A raise ladder — several rungs inside those six months (a new
        # job's starting pay, a raise, then another) — can put even the
        # recent median on a MIDDLE rung with too few deposits at that
        # size to make a core, and the household's current paycheck is
        # never proposed. The latest deposit is tried first as the anchor:
        # it is the paycheck the household lives on now. A bonus-sized
        # latest deposit gathers no core and the median anchor still
        # applies.
        # Each anchor is carried through the WHOLE fit — core, cycle, run
        # length, recency — and the anchor whose core holds the most recent
        # on-cycle deposits wins. The latest deposit alone would hand the
        # series to a same-descriptor stipend or a quarterly bonus paid on a
        # payday (either gathers a core and fits a cycle of its own), and
        # once approved the employer key is taken, so the paycheck would
        # never be proposed again; a latest anchor whose core is an old
        # rung from years back has no recent deposits and loses the same
        # way. A bonus-sized one-off gathers no core and drops out.
        latest = max(events, key=lambda e: e["date"])["amount"]

        def _candidate(anchor):
            tol = DETECT_TOL(anchor)
            core = [e for e in events if abs(e["amount"] - anchor) <= tol]
            if len(core) < MIN_HITS:
                return None
            fit = _fit_cycle([e["date"] for e in core])
            if not fit:
                return None
            cyc, run_dates = fit
            # Recency: allow ~2.5 cycles of silence so biweekly payroll
            # holidays and mid-cycle wizard runs still propose (1.5 cycles
            # would drop a biweekly series after one late payday). Floor
            # 35d keeps short cycles from dying a few days past one missed
            # payday. ledger_fit uses ×2 for the same idea on the bills side.
            max_age = max(35, int(cyc[0] * 2.5))
            if (len(run_dates) < MIN_HITS
                    or (today - run_dates[-1]).days > max_age):
                return None
            if _gaps_hold_same_day_stream(cyc, run_dates, events):
                return None
            on_cycle = set(run_dates)
            recent_hits = sum(1 for e in core
                              if e["date"] >= recent_cut
                              and e["date"] in on_cycle)
            return recent_hits, anchor, core, cyc, run_dates

        cands = [c for c in (_candidate(latest), _candidate(med)) if c]
        if not cands:
            continue
        _hits, med, core, cyc, run_dates = max(cands, key=lambda c: c[0])
        # Prefer a clean employer label — Plaid often leaves ACH memo tails
        # (a scheduled-amount clause, a "~"-separated suffix) as the modal
        # string.
        labels = [e["payee"] for e in events]
        clean = [p for p in labels
                 if "future amount" not in p.lower() and "~" not in p]
        pool = clean or labels
        payee = max(pool, key=lambda p: sum(1 for x in labels if x == p))
        if len(payee) > 48:          # still noisy → first 3 words
            payee = " ".join(payee.split()[:3])
        # Proposal amount = median of the recent on-cycle core hits, not the
        # full-history core (raises land as the current paycheck size).
        recent_run_amts = [
            e["amount"] for e in core
            if e["date"] in set(run_dates[-6:]) and e["date"] >= recent_cut]
        prop_amt = (statistics.median(recent_run_amts)
                    if recent_run_amts else med)
        ev = _cycle_to_proposal(cyc, run_dates, prop_amt, core)
        ev["income"] = True
        pid = _sig("add-income", key, cyc[0], round(prop_amt, -1))
        if _insert_proposal(conn, pid=pid, kind="add", payee=payee,
                            amount=round(prop_amt, 2), frequency=cyc[1],
                            interval=cyc[2], next_due=ev["next_due"], evidence=ev):
            stats["proposed_add"] += 1
            stats["proposed_income"] = stats.get("proposed_income", 0) + 1


def _day_apart(a: dt.date, b: dt.date) -> int:
    """Days from `a` to the nearest date on b's day of the month (a month's
    last day where it is shorter), looked for in a's own month and the two
    beside it: the 30th of a 31-day month and the 2nd are three apart, the
    26th of January and the 1st are six."""
    best = 31
    for k in (-1, 0, 1):
        y, m = divmod(a.year * 12 + a.month - 1 + k, 12)
        day = min(b.day, calendar.monthrange(y, m + 1)[1])
        best = min(best, abs((a - dt.date(y, m + 1, day)).days))
    return best


def _gaps_hold_same_day_stream(cyc, run_dates: list[dt.date],
                               events: list[dict]) -> bool:
    """Every gap of a run on a cycle of whole months longer than one holds
    another deposit on the run's OWN day of the month (within the payday
    tolerance the twice-a-month fit allows, TWICE_MONTHLY_DAY_TOL). Then
    the run and those deposits are one finer same-day stream — a payer who
    sends one deposit a month at varying sizes, every other one of which
    happens to sit near the latest one's size — and the longer cycle is
    an artefact of the amount band, not a paycheck: offered, it would plan
    a check every other month that never comes and take the payer's key.
    Deposits on another day in the gaps (a commission on the 20th beside a
    salary on the 1st, one-offs) are another stream and keep the run."""
    if cyc[1] not in ("MONTHLY", "YEARLY") or cyc[0] <= 31 \
            or cyc == TWICE_MONTHLY or len(run_dates) < 2:
        return False
    on_cycle = set(run_dates)
    for a, b in zip(run_dates, run_dates[1:]):
        if not any(a < e["date"] < b and e["date"] not in on_cycle
                   and min(_day_apart(e["date"], a), _day_apart(e["date"], b))
                   <= TWICE_MONTHLY_DAY_TOL
                   for e in events):
            return False
    return True


def _regular_amounts(amounts) -> bool:
    """Every amount sits inside detection's band (DETECT_TOL) of their
    median. A cadence is a check of about one size on about the same days:
    a monthly paycheck and a few mid-month bonuses of unrelated sizes land
    on two days a month, but the second day is no payday, and the wide
    band a known paycheck accepts (half to twice its amount, so a raise
    still reads) lets those bonuses in. Day regularity alone
    (_twice_monthly_days) cannot tell them apart; the amounts can."""
    if not amounts:
        return False
    med = statistics.median(amounts)
    tol = DETECT_TOL(med)
    return all(abs(a - med) <= tol for a in amounts)


def _payday_slots(cyc, run_dates: list[dt.date]) -> list[int]:
    """Which payday of the cycle each date of a fitted run belongs to: for a
    twice-a-month fit, the day of the month it lands nearest (0 or 1, the
    nearest payday searched in its own month and the two beside it, so a
    check moved across a month end stays with its payday); for every 14
    days, alternate checks. Any other cycle has one payday."""
    if cyc == TWICE_MONTHLY:
        days = _twice_monthly_days(run_dates)
        if days:
            def nearest_slot(d):
                best = None
                for dm in (-1, 0, 1):
                    y, m = d.year, d.month + dm
                    y, m = (y - 1, 12) if m < 1 else (y + 1, 1) if m > 12 \
                        else (y, m)
                    last = calendar.monthrange(y, m)[1]
                    for slot, day in enumerate(days):
                        p = dt.date(y, m, last if day == -1
                                    else min(day, last))
                        off = abs((p - d).days)
                        if best is None or off < best[0]:
                            best = (off, slot)
                return best[1]
            return [nearest_slot(d) for d in run_dates]
    if cyc[0] == 14:
        return [i % 2 for i in range(len(run_dates))]
    return [0] * len(run_dates)


def _regular_per_payday(cyc, run_dates: list[dt.date],
                        matched: list[dict]) -> bool:
    """Each payday of the fitted run carries checks of one size
    (_regular_amounts), judged payday by payday. Pooled, an employer that
    takes its deductions from one of two checks a month (a large check on
    the 1st, a smaller one on the 15th) would read as irregular and never
    be offered its real cadence; per payday it is two regular checks,
    while a paycheck on the 1st beside mid-month bonuses of unrelated
    sizes still is not — its mid-month payday is irregular."""
    groups = _payday_amounts(cyc, run_dates, matched)
    return bool(groups) and all(_regular_amounts(g) for g in groups)


def _payday_amounts(cyc, run_dates: list[dt.date],
                    matched: list[dict]) -> list[list[float]]:
    """The fitted run's amounts grouped by payday (_payday_slots), each
    group oldest first."""
    by_date: dict[dt.date, list[float]] = {}
    for e in matched:
        by_date.setdefault(e["date"], []).append(e["amount"])
    groups: dict[int, list[float]] = {}
    for d, slot in zip(run_dates, _payday_slots(cyc, run_dates)):
        groups.setdefault(slot, []).extend(by_date.get(d, []))
    return list(groups.values())


def _offer_changed_cadence(conn, b, key, payee, cycle, matched, today, stats,
                           *, only_twice_monthly=False):
    """Offer a new cadence when a bill's recent `matched` events fit another.
    `only_twice_monthly` limits the offer to the move between every-14-days
    and twice-a-month, or from one day of the month to twice-a-month."""
    between = {14, TWICE_MONTHLY[0]}

    def is_move(fitted: int) -> bool:
        return ({fitted, cycle} == between
                or (cycle == 30 and fitted == TWICE_MONTHLY[0]))
    fit = _fit_cycle([e["date"] for e in matched[-6:]])
    if fit and is_move(fit[0][0]):
        # the two readings of one run: an offer between them rests on the
        # longer record, and never on too few deposits to tell
        fit = _fit_cycle([e["date"] for e in matched[-12:]])
        if fit and len(fit[1]) < TWICE_MONTHLY_MIN_HITS:
            fit = None
    if not fit:
        return
    cyc, run_dates = fit
    moved = is_move(cyc[0])
    if only_twice_monthly and not moved:
        return
    if moved and not _regular_per_payday(cyc, run_dates, matched):
        return
    if (len(run_dates) >= 4
            and (moved or abs(cyc[0] - cycle) > 0.25 * cycle)
            and (today - run_dates[-1]).days <= cyc[0] * 1.5):
        med = statistics.median(e["amount"] for e in matched[-3:])
        if moved:
            # one amount pays on every payday of the new rule, so it is the
            # mean of each payday's recent check: two unequal checks a
            # month (2,400 and 1,300) come to what lands, not twice the
            # larger one
            groups = _payday_amounts(cyc, run_dates, matched)
            med = statistics.mean(statistics.median(g[-3:]) for g in groups)
        ev = _cycle_to_proposal(cyc, run_dates, med, matched)
        ev["old_cycle_days"] = cycle
        if _cadence_was_rejected(conn, payee, cyc, cycle):
            return
        pid = _sig("freq", key, cyc[0], cycle)
        if _offer_cadence(conn, b, pid=pid, kind="frequency_change",
                          payee=payee, amount=round(med, 2),
                          frequency=cyc[1], interval=cyc[2],
                          next_due=ev["next_due"], evidence=ev):
            stats["proposed_change"] += 1


def _offer_income_cadence(conn, bills, today, stats) -> None:
    """Income series get no drift or removal automation (_maintain_bills),
    but a payroll stored as every 2 weeks that really pays on two days of the
    month schedules 26 checks a year against 24, and one stored on a single
    day schedules 12. The form cannot name days it has never seen, so the
    right shape is offered, from the deposits the series owns. Read only when
    such a series exists."""
    series = []
    for b in bills:
        rec = _recurrence.of(as_dict(b["raw"]))
        if ((b["amount"] or 0) > 0 and not b["budget_disabled"]
                and rec.get("frequency")
                and budget._cycle_days(rec) in (14, TWICE_MONTHLY[0], 30)):
            series.append((b, budget._cycle_days(rec)))
    if not series:
        return
    claims = budget._claim_income_rows(_income_rows(conn, today),
                                       budget._income_claimants(conn, []))
    for b, cycle in series:
        amount = abs(b["amount"])
        # the wide band bill health reads a paycheck with: raises move it
        matched = [e for e in _events(sorted(claims.get(b["payee"]) or (),
                                             key=lambda r: r["date"]))
                   if 0.5 * amount <= e["amount"] <= 2 * amount]
        if len(matched) >= TWICE_MONTHLY_MIN_HITS:
            _offer_changed_cadence(
                conn, b, budget._key_token(b["payee"] or ""), b["payee"],
                cycle, matched, today, stats, only_twice_monthly=True)


def _sibling_claims(conn, bills, matched_of: dict, today: dt.date) -> dict:
    """{id(row): payee} — which bill each payment pays, for the rows that
    more than one active occurrence bill's rule accepts (one store, two
    bills: a plan paid on the 5th and another on the 19th). Decided by the
    month's own bill matching (budget.match_occurrences: nearest due day,
    then nearest amount), over every occurrence the detection window holds,
    so the nightly pass reads a shared store's payments the way the Bills
    page and Today pay them. The bills in the budget match first and a
    paused bill takes only what they leave, as month_occurrence_pass does.

    Empty — and nothing loaded — when no two bills share a payment."""
    owners: dict[int, set] = {}
    for payee, rws in matched_of.items():
        for r in rws:
            owners.setdefault(id(r), set()).add(payee)
    shared = {p for ps in owners.values() if len(ps) > 1 for p in ps}
    if not shared:
        return {}
    paused = {b["payee"] for b in bills if b["budget_disabled"]}
    sched = [dict(b, floor=None) for b in budget._recurring_bills(conn)
             if b["payee"] in shared]
    # only the payments two bills' rules both accept are in question: a
    # row one bill alone accepts is that bill's, whatever the month's
    # matching would make of it
    seen: set[int] = set()
    rows = []
    for p in shared:
        for r in matched_of.get(p, ()):
            if len(owners[id(r)]) > 1 and id(r) not in seen:
                seen.add(id(r))
                rows.append(r)
    if not rows or not sched:
        return {}
    rows.sort(key=lambda r: (r["date"], str(r.get("id") or "")))
    reach = dt.timedelta(days=budget.PREPAY_MATCH_DAYS)
    months = budget._months_between(rows[0]["date"] - reach, today + reach)
    out: dict[int, str] = {}
    left = rows
    for part in ([b for b in sched if b["payee"] not in paused],
                 [b for b in sched if b["payee"] in paused]):
        occs = [o for y, m in months
                for o in budget.month_occurrences(part, y, m)
                if o["due"] <= today + reach]
        if not occs or not left:
            continue
        taken, occs = budget.match_occurrences(left, occs)
        for o in occs:
            # a bill takes only a payment its own rule accepts
            if (o["txn"] is not None
                    and o["bill"]["payee"] in owners.get(id(o["txn"]), ())):
                out[id(o["txn"])] = o["bill"]["payee"]
        left = [r for i, r in enumerate(left) if i not in taken]
    return out


def _maintain_bills(conn, bills, rows, today, stats):
    months3 = _complete_months(today, 3)
    months2 = _complete_months(today, 2)
    # a budget-disabled bill is paused, not watched: no drift corrections
    # and no removal proposals — one tap disabled it, so a standing
    # "remove?" proposal would put the destructive path one tap further.
    # The flag rides on the row (run reads it in the row's own statement),
    # not on a config re-read that a rename can have moved out from under.
    ids = budget.bill_merchant_ids(conn, bills)
    withdrawn: list[list[dict]] = []

    def gone() -> list[dict]:
        # loaded once, and only when a bill is about to be called dead
        if not withdrawn:
            withdrawn.append(_withdrawn_rows(conn, today))
        return withdrawn[0]

    # Each occurrence bill's rows first, paused ones included: when two
    # bills share a store, a payment the other bill pays (its due day, its
    # amount) is not evidence about this one — counted for both, two
    # monthly plans read as one bill charged every two weeks.
    matchers, matched_of = {}, {}
    for b in bills:
        payee = b["payee"] or ""
        key = budget._key_token(payee)
        matchers[payee] = budget.merchant_matcher(b["merchant"], key,
                                                  ids.get(payee))
        if ((b["amount"] or 0) < 0
                and as_dict(b["raw"]).get("bill_type") != "envelope"):
            matched_of[payee] = [
                r for r in rows
                if matchers[payee](r["text"], r["tokens"], r.get("merchant_id"))]
    claimed = _sibling_claims(conn, bills, matched_of, today)

    for b in bills:
        payee = b["payee"] or ""
        if b["budget_disabled"]:
            continue
        raw = as_dict(b["raw"])
        bill_type = raw.get("bill_type", "occurrence")
        key = budget._key_token(payee)
        match = matchers[payee]
        matched = matched_of.get(payee)
        if matched is None:
            matched = [r for r in rows
                       if match(r["text"], r["tokens"], r.get("merchant_id"))]
        if claimed and payee in matched_of:
            # occurrence bills only: a pool on the same store is filled by
            # every charge there, whichever plan it paid
            matched = [r for r in matched
                       if claimed.get(id(r), payee) == payee]
        if not b["merchant"] and not key:
            continue
        events = _events(matched)
        bill_amt = abs(b["amount"] or 0)
        is_income = (b["amount"] or 0) > 0

        if bill_type == "envelope":
            # the pool covers envelope_months — 1 (the month) or 12
            # (the calendar year). Both rules below are PERIOD-relative,
            # because monthly-pool rules are wrong in both directions on an
            # annual pool: a lumpy yearly cost landing twice in a 3-month
            # window would drift the whole year pool down to one charge, and
            # two quiet months — which is 10 months out of 12 for an annual
            # cost, by definition — would propose deleting the bill.
            pool_months = budget.envelope_months(raw)
            this_month = any(_month_key(e["date"]) == _month_key(today)
                             for e in events)

            if pool_months >= 12:
                months12 = _complete_months(today, 12)
                totals12, counts12 = _monthly_totals(events, months12)
                # removal: quiet for a WHOLE pool period, not two months
                if events and all(c == 0 for c in counts12) and not this_month:
                    pid = _sig("remove", key, "env12",
                               _month_key(events[-1]["date"]))
                    if _propose_for(
                            conn, b, pid=pid, kind="remove", payee=payee,
                            amount=bill_amt, bill_type="envelope",
                            evidence={"last_seen": events[-1]["date"].isoformat(),
                                      "pool_months": 12}):
                        stats["proposed_remove"] += 1
                    continue
                # drift: an annual pool is a YEAR's spend, so it tracks the
                # trailing 12-month TOTAL — and only once a full year of this
                # merchant is actually observable, or a half-year of history
                # would ratchet the pool down to half its real size.
                year_covered = (events
                                and (today - events[0]["date"]).days >= 365)
                new_amt = round(sum(totals12), 2)
                if (year_covered and not raw.get("lock_amount")
                        and not in_manual_grace(raw, today)
                        and new_amt >= ENV_MIN_MONTHLY
                        and abs(new_amt - bill_amt) > DRIFT_MIN):
                    _apply_drift(conn, b, new_amt,
                                 {"monthly_totals": dict(zip(months12, totals12)),
                                  "pool_months": 12}, stats, today)
                continue

            totals, counts = _monthly_totals(events, months3)
            # removal: two consecutive complete months with zero charges AND
            # nothing this month either (a merchant that resumed charging
            # yesterday must not get a removal proposal)
            _, c2 = _monthly_totals(events, months2)
            if events and all(c == 0 for c in c2) and not this_month:
                pid = _sig("remove", key, "env",
                           _month_key(events[-1]["date"]))
                if _propose_for(conn, b, pid=pid, kind="remove", payee=payee,
                                    amount=bill_amt, bill_type="envelope",
                                    evidence={"last_seen": events[-1]["date"].isoformat()}):
                    stats["proposed_remove"] += 1
                continue
            # monthly amount auto-tracks the trailing 3-month median, UNLESS
            # amount-locked or hand-edited within the grace window
            new_amt = round(statistics.median(totals), 2) if totals else 0.0
            if (not raw.get("lock_amount") and not in_manual_grace(raw, today)
                    and new_amt >= ENV_MIN_MONTHLY
                    and abs(new_amt - bill_amt) > DRIFT_MIN):
                _apply_drift(conn, b, new_amt, {"monthly_totals":
                                                dict(zip(months3, totals))},
                             stats, today)
            continue

        if is_income:
            continue  # income series: no drift/removal automation

        # occurrence bills ------------------------------------------------
        tol = budget.bill_tolerance(bill_amt)
        amt_matched = [e for e in events if abs(e["amount"] - bill_amt) <= tol]
        # ...and the payments at the amounts the bill had before: they say
        # the bill is alive (removal) but not what it costs now (drift —
        # a median over old and new prices would walk the amount back)
        bands = budget.bill_amount_bands(b["amount"], raw)
        paid = [e for e in events
                if budget.amount_fits(bands, e["amount"], e["date"])]
        rec = _recurrence.of(raw)
        cycle = budget._cycle_days(rec) if rec.get("frequency") else None

        if not rec.get("frequency"):
            # one-time bill: propose removal 60 days after its due date passes
            due = stored_date(raw.get("dueOn"))
            if due and (today - due).days > 60:
                pid = _sig("remove", key, "onetime", due.isoformat())
                if _propose_for(conn, b, pid=pid, kind="remove", payee=payee,
                                    amount=bill_amt,
                                    evidence={"due_on": due.isoformat()}):
                    stats["proposed_remove"] += 1
            continue

        # removal: 2 fully missed cycles (only for bills the ledger has seen),
        # AND the merchant itself must be gone — a merchant still charging at
        # a different price is an amount problem, not a dead bill
        # A charge the bank feed withdrew is proof the merchant DID charge:
        # silence is measured from it, so a withdrawn cycle can never be
        # what makes a bill look dead.
        if (paid and (today - paid[-1]["date"]).days > 2 * cycle
                and (not events or (today - events[-1]["date"]).days > 2 * cycle)
                and not any((today - d).days <= 2 * cycle
                            for d in _withdrawn_after(
                                gone(), match, paid[-1]["date"],
                                bands))):
            pid = _sig("remove", key, cycle, _month_key(paid[-1]["date"]))
            if _propose_for(conn, b, pid=pid, kind="remove", payee=payee,
                                amount=bill_amt,
                                evidence={"last_seen": paid[-1]["date"].isoformat(),
                                          "cycle_days": cycle}):
                stats["proposed_remove"] += 1
            continue

        # price change: the merchant charged on the due date, at an amount
        # outside every band the bill knows, and nothing inside a band
        # landed that cycle. Drift cannot see it (it reads matched charges
        # only), so left alone the bill would read unpaid every month
        # until someone edited it. Proposed, never applied: a one-off at
        # the merchant on the due day looks the same. One proposal per
        # cycle; a rejected one stays rejected (its id is the charge's
        # month). A locked or freshly hand-edited amount is left alone.
        if (cycle and raw.get("dueOn") and events
                and not raw.get("lock_amount")
                and not in_manual_grace(raw, today)):
            occ = stored_date(raw["dueOn"])
            window = max(3, min(budget.PREPAY_MATCH_DAYS, cycle // 2))
            while occ is not None and occ > today + dt.timedelta(days=window):
                occ -= dt.timedelta(days=cycle)
            if occ is not None and (today - occ).days <= cycle + window:
                near = [e for e in events
                        if abs((e["date"] - occ).days) <= window
                        and e["date"] <= today]
                if near and not any(
                        budget.amount_fits(bands, e["amount"], e["date"])
                        for e in near):
                    new_amt = round(near[-1]["amount"], 2)
                    pid = _sig("amount", key, new_amt,
                               _month_key(near[-1]["date"]))
                    ev = {"old": round(bill_amt, 2), "new": new_amt,
                          "charged_on": near[-1]["date"].isoformat(),
                          "due": occ.isoformat()}
                    if not _price_was_rejected(conn, payee, bill_amt,
                                               new_amt) and _propose_for(conn, b, pid=pid, kind="amount_change",
                                    payee=payee, amount=new_amt, evidence=ev):
                        stats["proposed_change"] += 1

        # amount drift: median of the last 3 matched occurrences (auto-apply,
        # unless amount-locked or hand-edited within the grace window).
        # Only once at least one occurrence has landed AFTER the amount was
        # set: on a just-imported ledger there is nothing to drift FROM —
        # every hit the median sees predates the bill, and the amount the
        # person approved a minute ago is the amount.
        # `amount_set_on` is stamped by save_bill; a row without it is not
        # gated.
        # raw is JSON that a restore ZIP can hand us verbatim: a malformed
        # stamp is treated as a missing one (no gate), never a crash of the
        # nightly pass
        set_on = stored_date(raw.get("amount_set_on"))
        since_set = ([e for e in amt_matched if e["date"] > set_on]
                     if set_on else amt_matched)
        if (len(amt_matched) >= 3 and since_set and not raw.get("lock_amount")
                and not in_manual_grace(raw, today)):
            new_amt = round(statistics.median(e["amount"] for e in amt_matched[-3:]), 2)
            if abs(new_amt - bill_amt) > DRIFT_MIN:
                _apply_drift(conn, b, new_amt,
                             {"recent": [(e["date"].isoformat(), round(e["amount"], 2))
                                         for e in amt_matched[-3:]]}, stats, today)

        # frequency change: recent matched events fit a different cycle
        # (≥4 hits — one skipped week shouldn't reshape a bill's schedule)
        if len(amt_matched) >= 4 and cycle and cycle <= 120:
            _offer_changed_cadence(conn, b, key, payee, cycle, amt_matched,
                                   today, stats)

        # type change → envelope: many variable-amount charges, stable total
        totals, counts = _monthly_totals(events, months3)
        if (all(c >= 2 for c in counts) and _stable(totals)
                and len(events) >= 6
                and not _stable([e["amount"] for e in events[-6:]], 0.25)):
            monthly = round(statistics.median(totals), 2)
            ev = {"monthly_totals": dict(zip(months3, [round(t, 2) for t in totals])),
                  "charges_per_month": dict(zip(months3, counts)),
                  "last_seen": events[-1]["date"].isoformat()}
            pid = _sig("type", key, "env", round(monthly, -1))
            if _offer_cadence(conn, b, pid=pid, kind="type_change", payee=payee,
                                amount=monthly, bill_type="envelope", evidence=ev):
                stats["proposed_change"] += 1


# ---- validation & investigation ------------------------------------------


def _income_rows(conn, today: dt.date, *, excluded: list | None = None,
                 memo: dict | None = None) -> list[dict]:
    """Inflow universe for matching income series (amounts flipped positive).

    Shadow-excluded exactly like `_ledger_rows`: without it, two linked
    checking sources feeding one real account turn a $3,000 paycheck into a
    same-day $6,000 event — `_events` sums same-day amounts. That would
    drive income proposals the user could approve ("biweekly $6k" that is
    really $3k×2), income bill-health, and the forecast's paycheck median.

    The Accounts page's excluded accounts are dropped too — the same
    accounts the month's landed income leaves out, so a check landing in
    an excluded twin account is not averaged or sized twice. `excluded`
    is the list of the config being judged (a closed month's snapshot);
    without it the live config's list applies.

    The rows are shared, never mutated: one request reads them from the
    month plan, the forecast, the standing surplus and the Bills headline,
    so they are remembered in the request `memo` and on the checkout until
    a write to what they are read from."""
    if excluded is None:
        excluded = budget.excluded_account_ids(
            budget.load_config(conn, memo=memo))
    key = budget._memo_key("income_rows", today, sorted(excluded))
    if memo is not None and key in memo:
        return memo[key]
    hit = getattr(conn, "memo_get", lambda k: None)(key)
    if hit is None:
        # one read serves the day and the day before it (the forecast's
        # learned facts read the ledger as of yesterday): the scan reaches
        # a day further back, and each day takes its own two years of it
        wide_key = budget._memo_key("income_rows_wide", sorted(excluded))
        wide = (memo.get(wide_key) if memo is not None else None) or \
            getattr(conn, "memo_get", lambda k: None)(wide_key)
        floor = today - dt.timedelta(days=730)
        if wide is None or wide[0] > floor:
            wide = (floor - dt.timedelta(days=1),
                    _income_rows_query(conn, today + dt.timedelta(days=1),
                                       excluded, reach_days=732))
            if memo is not None:
                memo[wide_key] = wide
            if hasattr(conn, "memo_put"):
                conn.memo_put(wide_key, wide, *budget._LEDGER_TABLES,
                              "business_entity", "entity_membership")
        hit = [r for r in wide[1] if r["date"] >= floor]
        if hasattr(conn, "memo_put"):
            conn.memo_put(key, hit, *budget._LEDGER_TABLES,
                          "business_entity", "entity_membership")
    if memo is not None:
        memo[key] = hit
    return hit


def _income_rows_query(conn, today: dt.date, excluded: list, *,
                       reach_days: int = 730) -> list[dict]:
    """_income_rows' one scan of the ledger: deposits from `reach_days`
    before `today` on."""
    from . import links
    since = today - dt.timedelta(days=reach_days)
    shadows = links.shadow_ids(conn) + list(excluded)
    out = []
    for r in conn.execute(
            # Raw descriptor: this is the universe an income bill's key is
            # matched against (same rule as _ledger_rows) — matching text,
            # not a display name.
            f"""SELECT t.id AS txn_id, t.account_id, t.date, t.amount,
                      {budget.MATCH_PAYEE_SQL} AS payee,
                      t.name, COALESCE(t.category_primary,'') AS category,
                      t.merchant_id::text AS merchant_id
               FROM transactions t
               JOIN accounts a ON a.id = t.account_id
               WHERE t.removed = 0 AND t.pending = 0 AND t.amount <= -200
                 AND a.type = 'depository'
                 AND NOT (t.account_id = ANY(%s))
                 AND t.date >= %s"""
            # an entity's deposits are business income, not the
            # owner's paycheck series
            + budget.PERSONAL_ONLY_SQL + " ORDER BY t.date, t.id",
            (shadows, since)).fetchall():
        text = budget.match_text(r["payee"], r["name"])
        out.append({"date": as_date(r["date"]), "amount": -r["amount"],
                    "txn_id": r["txn_id"], "account_id": r["account_id"],
                    "payee": r["payee"] or "?", "category": r["category"],
                    "merchant_id": r["merchant_id"],
                    "is_food": False, "text": text,
                    "tokens": budget._tokens(text),
                    "key": budget._key_token(r["payee"] or "")})
    return out


def ledger_fit(events: list[dict], today: dt.date) -> dict | None:
    """Best description of what the ledger actually shows for a merchant:
    an occurrence fit (cycle + median amount) or an envelope fit (median
    monthly total)."""
    if len(events) < 3:
        return None
    core, med = _amount_core(events)
    fit = _fit_cycle([e["date"] for e in core]) if len(core) >= 2 else None
    if fit and len(fit[1]) >= MIN_HITS and (today - fit[1][-1]).days <= fit[0][0] * 2:
        cyc, run = fit
        p = _cycle_to_proposal(cyc, run, med, core)
        # Amount = the RECENT charges (median of the last 3 occurrences),
        # NOT the full-history median — a bill whose price changed shows its
        # CURRENT amount, not a stale years-old average
        amt_by_date = {}
        for e in events:
            amt_by_date.setdefault(e["date"], e["amount"])
        recent = [amt_by_date[d] for d in run[-3:] if d in amt_by_date]
        amt = round(statistics.median(recent), 2) if recent else p["amount"]
        # how far apart the recent charges sit — the attention queue may
        # only offer "accept this amount" when they agree (a median of
        # 120/150/400 is not a price, it is noise)
        spread = round(max(recent) - min(recent), 2) if len(recent) > 1 else 0.0
        # the rule's days, always as a list. next_due is one of them cut to
        # its month's length, so a form that copied the date alone would
        # move a bill due on the 31st to a short month's last day for good
        days = _offered_days(p)
        how = (f"twice a month on the {budget.month_days_words(days)}"
               if cyc == TWICE_MONTHLY
               else f"about every {cyc[0]} days")
        return {"kind": "occurrence", "amount": amt,
                "cycle_days": cyc[0], "hits": len(run),
                "recent_spread": spread,
                "cadence": f"{cyc[1]}:{cyc[2]}", "by_month_day": days,
                "next_due": p["next_due"],
                "short": f"~${amt:,.0f}/{cyc[0]}d",
                "label": f"~${amt:,.2f} {how} "
                         f"({len(run)} hits, last "
                         f"{dt.date.fromisoformat(p['last_seen']).strftime('%m/%d/%y')})"}
    months3 = _complete_months(today, 3)
    totals, counts = _monthly_totals(events, months3)
    if all(c >= 1 for c in counts):
        monthly = round(statistics.median(totals), 2)
        return {"kind": "envelope", "amount": monthly, "cadence": "ENVELOPE:1",
                "next_due": "", "short": f"~${monthly:,.0f}/mo",
                "label": f"~${monthly:,.2f}/month, "
                + (f"{min(counts)} charge{'' if min(counts) == 1 else 's'}"
                   if min(counts) == max(counts)
                   else f"{min(counts)}–{max(counts)} charges")
                + " a month (no clean cycle → envelope)"}
    return None


def _phase_off_days(raw: dict, fit: dict | None, cycle: int) -> int | None:
    """How far the bill's due-date ANCHOR sits from the ledger's real payment
    phase, folded into [0, cycle/2]. Only DAILY/WEEKLY (day-exact) cadences
    are judged — MONTHLY/YEARLY are anchored by calendar day, so a raw
    day-difference is noisy."""
    rec = _recurrence.of(raw)
    if (rec.get("frequency") or "").upper() not in ("DAILY", "WEEKLY"):
        return None
    if not fit or fit.get("kind") != "occurrence" or not fit.get("next_due"):
        return None
    stored = raw.get("dueOn")
    if not stored or cycle <= 1:
        return None
    try:
        s = dt.date.fromisoformat(stored)
        f = dt.date.fromisoformat(fit["next_due"])
    except ValueError:
        return None
    d = abs((f - s).days) % cycle
    return min(d, cycle - d)


def _fit_suggests_change(raw: dict, fit: dict | None, bill_amt: float) -> bool:
    """True when the ledger fit points at a config change worth surfacing on
    the main Bills page — amount beyond drift tolerance, or a genuinely
    different cadence (fuzzy real-world schedules shouldn't nag)."""
    if not fit or fit.get("kind") != "occurrence":
        return False
    if abs((fit.get("amount") or 0) - bill_amt) > max(DRIFT_MIN, bill_amt * 0.02):
        return True
    rec = _recurrence.of(raw)
    cfg_cycle = budget._cycle_days(rec)
    fc = fit.get("cycle_days")
    if fc and cfg_cycle and abs(fc - cfg_cycle) > max(10, cfg_cycle * 0.25):
        return True
    return False


def _several(fit: dict) -> list | None:
    """The days of a fit on several days of the month, None for any other.
    A single day is not part of what a dismissal covers: the charge's usual
    day drifts by one, and older dismissals stored none."""
    days = fit.get("by_month_day")
    return days if isinstance(days, list) and len(days) >= 2 else None


def fit_matches_dismissal(fit: dict | None, stored: dict | None) -> bool:
    """True when a stored 💡-hint dismissal still covers the current ledger
    fit — same kind + cadence, amount within the surface tolerance. A
    materially different fit re-raises the hint."""
    if not fit or not stored:
        return False
    if fit.get("kind") != stored.get("kind"):
        return False
    if (fit.get("cadence") or "") != (stored.get("cadence") or ""):
        return False
    if _several(fit) != _several(stored):
        return False
    try:
        a = float(fit.get("amount") or 0)
        b = float(stored.get("amount") or 0)
    except (TypeError, ValueError, OverflowError):
        return False          # a malformed dismissal covers nothing
    return abs(a - b) <= max(DRIFT_MIN, 0.02 * max(a, b))


def _suggest(health: str, fit: dict | None, cycle: int | None,
             last_seen_date, today: dt.date) -> dict | None:
    """The ONE action the attention queue may offer for this bill, chosen
    by the same evidence that raised the flag — never a guess.

    Thresholds gate the tap: a confident action appears only when the
    ledger is unambiguous (a stable new amount over several charges, or a
    merchant silent past the removal-proposal threshold). Anything weaker
    degrades to "review", which opens the options instead of acting. Both
    clients render this verbatim so the queue can never disagree with the
    server about what one tap does."""
    if health == "stale":
        if (cycle and last_seen_date
                and (today - last_seen_date).days > 2 * cycle + 5):
            return {"action": "disable", "reason": "silent_two_cycles"}
        return {"action": "review", "reason": "missed_one_cycle"}
    if health == "mismatch":
        # the fit's amount is the median of the last three occurrences —
        # offered only when those three AGREE (same tolerance the drift
        # logic uses), so a stable new price qualifies and 120/150/400
        # does not. A fit already implies MIN_HITS occurrences.
        fc = (fit or {}).get("cycle_days")
        # one tap can only change the AMOUNT — if the ledger's cadence
        # moved too (monthly $50 became weekly $18), accepting $18 on a
        # monthly bill would book a fifth of the real cost; that needs the
        # editor, so it degrades to review
        cadence_ok = not (fc and cycle
                          and abs(fc - cycle) > max(10, cycle * 0.25))
        if (fit and fit.get("kind") == "occurrence"
                and fit.get("hits", 0) >= MIN_HITS and cadence_ok
                and fit.get("recent_spread", 0.0)
                <= max(DRIFT_MIN, 0.02 * abs(fit.get("amount") or 0))):
            return {"action": "accept_amount", "amount": fit["amount"],
                    "reason": "amount_moved"}
        return {"action": "review",
                "reason": "cadence_moved" if not cadence_ok
                else "amount_scattered"}
    if health == "drifting":
        return {"action": "review", "reason": "auto_corrects_tonight"}
    if health == "misdated":
        return {"action": "review", "reason": "anchor_off"}
    return None


def _bill_health(b, raw: dict, events: list[dict], today: dt.date,
                 withdrawn: list[dt.date] = ()) -> dict:
    """Health verdict for one active bill vs the ledger. Stale = 1 missed
    cycle (+ posting grace) — a full cycle of warning before the 2-cycle
    removal proposal fires.

    `withdrawn`: dates of charges that would have paid the bill after its
    last live one but that the bank feed took back (_withdrawn_after).
    When one of them covers the cycle that made the bill stale, the bill
    WAS charged and the verdict is "withdrawn" — a warning, with no
    suggestion to review or remove it. It covers ONE cycle: if the cycle
    after it is missed as well (never charged, or withdrawn again), the
    bill reads stale as before."""
    bill_amt = abs(b["amount"] or 0)
    bill_type = raw.get("bill_type", "occurrence")
    rec = _recurrence.of(raw)
    fit = ledger_fit(events, today)

    if bill_type == "envelope":
        last = events[-1]["date"] if events else None
        if not events:
            health = "off-ledger"
        else:
            # judged over the envelope's own period: a yearly pool used
            # once a year has not missed a cycle two months later
            live = {_month_key(today),
                    *_complete_months(today, budget.envelope_months(raw))}
            health = "ok" if any(_month_key(e["date"]) in live for e in events) else "stale"
        return {"health": health, "last_match": last, "fit": fit,
                "last_match_txns": (events[-1].get("txns") or []) if events else [],
                "matched": len(events), "fit_diverges": False,
                "cycle_days": None,
                "suggestion": _suggest(health, fit, None,
                                       as_date(last), today)}

    is_income = (b["amount"] or 0) > 0
    if is_income:
        # paychecks drift with raises/bonus-splits and have no auto-correct —
        # a wide band beats nagging 'stale' on a grown check
        amt_matched = [e for e in events
                       if 0.5 * bill_amt <= e["amount"] <= 2 * bill_amt]
    else:
        tol = budget.bill_tolerance(bill_amt)
        amt_matched = [e for e in events if abs(e["amount"] - bill_amt) <= tol]
    # payments at the amounts the bill had before count as payments (last
    # match, mismatch, stale); the drift read below stays on the current
    # amount
    bands = budget.bill_amount_bands(b["amount"], raw)
    paid = (amt_matched if is_income else
            [e for e in events if budget.amount_fits(bands, e["amount"], e["date"])])
    last = paid[-1]["date"] if paid else None
    # what that last payment was, to the cent: an income row prints it
    # (row_amount)
    last_amount = round(paid[-1]["amount"], 2) if paid else None
    # the charges behind that last payment: whose it was (the Bills row's
    # people tag when the month on view has no payment yet)
    last_txns = (paid[-1].get("txns") or []) if paid else []

    if not rec.get("frequency"):          # one-time scheduled bill
        due = stored_date(raw.get("dueOn"))
        if paid or (due and due >= today):
            health = "ok"
        elif due and (today - due).days > 30:
            health = "stale"
        else:
            health = "off-ledger" if not events else "ok"
        # A one-time row prints a deposit only when it is the occurrence
        # itself: an earlier, similar deposit from the same payer (last
        # year's refund) is not what this row is waiting for.
        its_own = bool(paid and due and
                       as_date(paid[-1]["date"]) >= due - dt.timedelta(days=ONE_TIME_EARLY_DAYS))
        return {"health": health, "last_match": last, "fit": fit,
                "last_match_amount": last_amount if its_own else None,
                "last_match_txns": last_txns,
                "matched": len(amt_matched),
                "cycle_days": None,
                "suggestion": _suggest(health, fit, None,
                                       as_date(events[-1]["date"])
                                       if events else None, today),
                "fit_diverges": (not is_income
                                 and _fit_suggests_change(raw, fit, bill_amt))}

    cycle = budget._cycle_days(rec)
    withdrawn_on = None
    if not paid:
        # merchant IS in the ledger but never near the configured amount —
        # the case the 'ledger says' prefill exists for. With too few
        # charges for a fit there is no prefill; `last_seen` below still
        # tells the person what the ledger DID show.
        health = "mismatch" if events else "off-ledger"
    else:
        # Stale = the MERCHANT went quiet for a full cycle, judged on ANY
        # matched charge — a usage-varying bill is still active even when the
        # latest charge is off-amount; that's drift, not stale.
        last_seen = events[-1]["date"] if events else last
        if (today - last_seen).days > cycle + 5:
            took = [d for d in withdrawn if d > last_seen]
            if took and (today - took[0]).days <= cycle + 5:
                health, withdrawn_on = "withdrawn", took[0]
            else:
                health = "stale"
        elif not is_income and (today - last).days > 2 * cycle + 5:
            # merchant still charging but nothing near the configured amount
            # for 2+ cycles — a permanent price jump beyond the tolerance
            health = "mismatch"
        elif (not is_income and len(amt_matched) >= 3 and abs(
                statistics.median(e["amount"] for e in amt_matched[-3:]) - bill_amt)
                > DRIFT_MIN):
            health = "drifting"           # self-corrects at the nightly pass
        elif not is_income and (
                (off := _phase_off_days(raw, fit, cycle)) is not None
                and off >= PHASE_TOL):
            health = "misdated"           # anchor day drifted off ledger phase
        else:
            health = "ok"
    return {"health": health, "last_match": last, "fit": fit,
            "last_match_amount": last_amount,
            "last_match_txns": last_txns,
            "matched": len(amt_matched),
            # the date of the withdrawn charge behind a "withdrawn" verdict;
            # last_match stays the last LIVE charge
            "withdrawn_on": withdrawn_on,
            # the newest charge the ledger has for this merchant, whatever
            # its amount — so a "mismatch" can say what it saw
            "last_seen": ({"date": events[-1]["date"],
                           "amount": round(events[-1]["amount"], 2)}
                          if events else None),
            "cycle_days": cycle,
            "suggestion": _suggest(health, fit, cycle,
                                   as_date(events[-1]["date"])
                                   if events else None, today),
            "fit_diverges": (not is_income
                             and _fit_suggests_change(raw, fit, bill_amt))}


def _category_envelope(b) -> bool:
    """A spending envelope whose pool its category's rows fill."""
    raw = as_dict(b["raw"])
    return bool(raw.get("bill_type") == "envelope"
                and raw.get("match_category") and b["category"]
                and (b["amount"] or 0) <= 0)


def analyze_bills(conn, today: dt.date | None = None, *,
                  payee: str | None = None) -> dict[str, dict]:
    """Live per-bill validation for the Bills page health pills.
    `payee` restricts the verdict to that one bill (the history page shows
    a single bill and must not pay for the whole table's matching); the
    ledger universe a bill never looks at is not loaded at all."""
    today = today or localtime.household_day(conn)
    rows = (conn.execute("SELECT * FROM bills WHERE active = 1 AND payee = %s",
                         (payee,)).fetchall() if payee is not None
            else conn.execute("SELECT * FROM bills WHERE active = 1").fetchall())
    # health sees PENDING charges too: a charge that is settling inside the
    # bill's tolerance is evidence the bill is right, not a mismatch to
    # nag about until it posts. Detection (bills.run) stays posted-only —
    # a pending row can still vanish or change amount.
    spend = income = gone = None
    claims = claimed_by = None
    out = {}
    # each bill's merchant identity (the names its rows display under), so
    # a payee the bank renamed keeps matching its own charges
    ids = budget.bill_merchant_ids(conn, rows)
    # a schedule whose spend bills all carry an identity can only ever
    # match the rows of those merchants: load those alone. Word sets are
    # never built up front — an identity bill reads the merchant id and
    # nothing else, and a text bill tokenises a row the first time it
    # looks at it, once for the whole schedule.
    spend_bills = [b for b in rows if (b["amount"] or 0) <= 0]
    # a category envelope reads its category's rows too, which no
    # merchant narrowing would load
    spend_by_id = all(ids.get(b["payee"] or "") is not None
                      and not _category_envelope(b) for b in spend_bills)
    spend_ids = (sorted({i for b in spend_bills
                         for i in (ids.get(b["payee"] or "") or ())})
                 if spend_by_id else None)
    by_mid: dict[int, dict[str, list]] = {}   # universe -> merchant id -> rows
    for b in rows:
        payee_ = b["payee"] or ""
        key = budget._key_token(payee_)
        raw = as_dict(b["raw"])
        if not b["merchant"] and not key:
            continue
        if (b["amount"] or 0) > 0:
            if income is None:
                income = _income_rows(conn, today)
            universe = income
            if claims is None:
                # each deposit has ONE owner among the household's income
                # series — the claim the Bills headline and the month plan
                # read (budget._claim_income_rows) — so two series whose
                # rules both accept a deposit do not both count it here
                claims = budget._claim_income_rows(
                    income, budget._income_claimants(conn, []))
                claimed_by = {id(r): owner for owner, rs in claims.items()
                              for r in rs}
            if payee_ in claims:
                out[payee_] = _bill_health(
                    b, raw, _events(sorted(claims[payee_],
                                           key=lambda r: r["date"])), today)
                continue
        else:
            if spend is None:
                spend = _ledger_rows(conn, today, include_pending=True,
                                     merchant_ids=spend_ids, tokens=False)
            universe = spend
        idset = ids.get(payee_)
        match = budget.merchant_matcher(b["merchant"], key, idset)
        if idset is not None:
            # an identity's rows are exactly its merchants' rows: index
            # the universe by merchant once and read the buckets, rather
            # than asking every row of the ledger whether it is one
            if id(universe) not in by_mid:
                buckets: dict[str, list] = {}
                for r in universe:
                    if r["merchant_id"]:
                        buckets.setdefault(r["merchant_id"], []).append(r)
                by_mid[id(universe)] = buckets
            buckets = by_mid[id(universe)]
            matched = sorted((r for i in idset for r in buckets.get(str(i), [])
                              if match(r["text"], r["tokens"], r["merchant_id"])),
                             key=lambda r: r["date"])
        else:
            # a plain word match needs every token of the bill's merchant
            # in the row's text, so the rows that lack one as a substring
            # are out before anything is tokenised — nearly all of them.
            # The other text forms (alternatives split on '|', a phrase
            # led by a too-short word) keep the full pass.
            merchant = b["merchant"] or ""
            plain = "|" not in merchant and budget._merchant_phrase(merchant) is None
            need = (budget._tokens(merchant) or ({key} if key else set())) if plain else set()
            matched = []
            for r in universe:
                if need and not all(w in r["text"] for w in need):
                    continue
                if r["tokens"] is None:
                    r["tokens"] = budget._tokens(r["text"])
                if match(r["text"], r["tokens"], r["merchant_id"]):
                    matched.append(r)
        if _category_envelope(b):
            # a category pool is filled by its category's rows as well as
            # its merchants' (budget._envelope_bills, match_cat): a pool
            # they fill is on the ledger
            cat = budget._cat_norm(b["category"])
            have = {id(r) for r in matched}
            matched = sorted(matched + [
                r for r in universe if id(r) not in have
                and budget._cat_norm(r["category"]) == cat],
                key=lambda r: r["date"])
        if claimed_by and (b["amount"] or 0) > 0:
            # an income series the claim does not plan (an income
            # envelope, a series with no schedule) still leaves the
            # deposits another series owns to that series
            matched = [r for r in matched
                       if claimed_by.get(id(r), payee_) == payee_]
        verdict = _bill_health(b, raw, _events(matched), today)
        if verdict["health"] == "stale" and verdict.get("cycle_days") \
                and (b["amount"] or 0) <= 0 and verdict["last_match"]:
            # a stale bill only: was the cycle it missed charged and then
            # withdrawn by the feed? The withdrawn rows load once, the
            # first time any bill needs them
            if gone is None:
                gone = _withdrawn_rows(conn, today)
            took = _withdrawn_after(
                gone, match, _events(matched)[-1]["date"],
                budget.bill_amount_bands(b["amount"], raw))
            if took:
                verdict = _bill_health(b, raw, _events(matched), today,
                                       withdrawn=took)
        out[payee_] = verdict
    return out


def _canonical_for(conn, payee: str) -> str | None:
    """The canonical merchant a page-payee refers to: the map's answer for
    that exact raw string when there is one (so a reviewed merge is
    honored), else the deterministic layer-1 form. None when neither
    yields anything usable."""
    try:
        row = conn.execute(
            "SELECT canonical FROM merchant_canonical WHERE raw_merchant=%s",
            (payee,)).fetchone()
    except Exception:                                     # noqa: BLE001
        return None
    if row and row["canonical"]:
        return row["canonical"]
    return merchant_dedup.canonical_merchant(
        payee, merchant_dedup.cities_for(conn)) or None


def _merchant_row_matches(row, text: str, want_display: str,
                          display_bucket: bool, want_canon: str | None,
                          arb_toks: set) -> bool:
    """Does this transaction belong to the merchant page for `want_display`?

    One predicate, used by both the row list and the lifetime aggregate, so
    the total can never disagree with the rows it is totalling. `text` is the
    bank's raw descriptor (lowered); `row["payee"]` is the display name.
    """
    if display_bucket:
        return row["payee"] == want_display
    return bool((want_canon and row["canon"] == want_canon)
                or (arb_toks and arb_toks <= budget._tokens(text)))


def _history_match_sql(is_bill: bool, bill_merchant: str | None,
                       key: str | None, want_cat: str | None,
                       want_display: str, display_bucket: bool,
                       want_canon: str | None,
                       arb_toks: set,
                       bill_ids: frozenset | None = None) -> tuple[str, list]:
    """The page's row predicate, in the part of it SQL can decide.

    A SUPERSET of the Python predicate, never a replacement — everything
    this admits is still put to `_merchant_row_matches` (or the bill's own
    matcher) row by row, so the page's answer is unchanged. Its only job is
    to keep the whole ledger out of the worker: without it both scans below
    fetch every non-removed transaction in the tenant and run the tokenizer
    on each one, which is a full table read and hundreds of milliseconds of
    CPU per request on a large ledger.

    The category-pool branch is the one deliberately loose clause: it drops
    the "no other bill already claims this row" half, which subtracts rows
    and so can only ever widen the candidate set.
    """
    cat_frag = cat_params = None
    if want_cat:
        # _cat_norm collapses every non-alnum run, so a row that normalizes
        # to the wanted category must contain its words, in order, separated
        # by something. Matching that as a LIKE is looser than the Python
        # test and cannot exclude a row the Python test would keep.
        cat_frag = ("lower(COALESCE(t.category_override, t.category_primary, "
                    "'?')) LIKE %s")
        cat_params = ["%" + "%".join(want_cat.split()) + "%"]

    if is_bill and bill_ids is not None:
        # a bill with an identity IS its merchants' rows — the SQL side of
        # merchant_matcher's `ids`; an identity resolving to nothing here
        # is no rows at all
        frag, params = (("t.merchant_id::text = ANY(%s)", [sorted(bill_ids)])
                        if bill_ids else ("FALSE", []))
    elif is_bill:
        frag, params = budget.merchant_match_sql(bill_merchant, key)
    elif display_bucket:
        frag, params = f"{merchant_dedup.DISPLAY_MERCHANT} = %s", [want_display]
    else:
        frags, params = [], []
        if want_canon:
            frags.append("mc.canonical = %s")
            params.append(want_canon)
        if arb_toks:
            f, p = budget.tokens_match_sql(arb_toks)
            frags.append(f)
            params += p
        frag = "(" + " OR ".join(frags) + ")" if frags else "FALSE"

    if cat_frag:
        frag = f"({frag} OR {cat_frag})"
        params = list(params) + cat_params
    return frag, list(params)


# the site-wide timeframe keys the history page's transaction list takes.
# The days each covers are reporting.ledger_ranges' (merchant_history), the
# same days a Cash Flow figure for the key is read over.
HISTORY_WINDOWS = ("cur", "1m", "3m", "6m", "1y", "3y", "5y", "all")


def merchant_history(conn, payee: str, today: dt.date | None = None,
                     months: int | None = 24, *,
                     window: str | None = None) -> dict:
    """Everything a merchant-history page needs: matched transactions,
    monthly totals, lifetime aggregate, and the ledger fit.

    The transaction list is bounded one of two ways. `window`, a key of
    HISTORY_WINDOWS (the site-wide timeframes), is bounded by the ledger's
    own ranges — `reporting.ledger_ranges`, the days Cash Flow's figures
    and the Transactions range buttons cover: "cur" is this month to
    today, every other key complete months ending with last month, "all"
    the whole ledger — so the rows listed for a timeframe are the ones a
    figure for it was read over (specs/ledger-figures.md). An unknown key
    reads as all. Without a `window`, `months` counts back from today
    (None = the whole ledger): the mode of a caller that wants recent
    history rather than a named timeframe. The lifetime aggregate is
    lifetime either way."""
    today = today or localtime.household_day(conn)
    until: dt.date | None = None
    if window is not None:
        from . import reporting
        span = (reporting.ledger_ranges(conn, today).get(window)
                if window in HISTORY_WINDOWS else None)
        if span and span["start"]:
            since = dt.date.fromisoformat(span["start"])
            until = dt.date.fromisoformat(span["end"]) + dt.timedelta(days=1)
        else:
            since = dt.date(1900, 1, 1)
    else:
        # months=None is the whole ledger
        since = (dt.date(1900, 1, 1) if months is None
                 else today - dt.timedelta(days=months * 31))
    row = conn.execute(
        "SELECT merchant, amount, category, raw FROM bills "
        "WHERE payee=%s LIMIT 1", (payee,)).fetchone()
    key = budget._key_token(payee)
    is_bill = row is not None
    bill_merchant = row["merchant"] if is_bill else None
    row_with_payee = {"payee": payee, "raw": row["raw"]} if is_bill else None
    # category-pool envelope (match_category): rows of the bill's effective
    # category belong to it even when their merchants share nothing —
    # that is the whole point of the pool (cash withdrawals, payment-app
    # counterparties). Mirror what actually claims a row ahead of the
    # category tier: another ENVELOPE's merchant match always wins
    # (_claim_envelope), while an occurrence bill only takes the charge it
    # is actually the payment for — inside its amount tolerance. Without
    # that amount gate a $600 one-off to a $200/mo payee would vanish from
    # this page while the engine still spent it out of the pool.
    # A pool in the budget is outbid only by bills in the budget: the
    # claimer gives budget envelopes first refusal over disabled ones, and
    # a disabled bill owns no row the verdict counts, so neither may hide
    # the pool's charges here.
    want_cat = None
    others = []
    if is_bill:
        raw = as_dict(row["raw"])
        if (raw.get("bill_type") == "envelope" and raw.get("match_category")
                and row["category"]):
            want_cat = budget._cat_norm(row["category"])
            off = {(p or "").lower() for p in
                   (budget.load_config(conn).get("disabled_bills") or [])
                   if isinstance(p, str)}
            for b in conn.execute(
                    "SELECT payee, merchant, amount, raw FROM bills "
                    "WHERE active=1 AND amount<0 AND payee!=%s",
                    (payee,)).fetchall():
                if payee.lower() not in off and (b["payee"] or "").lower() in off:
                    continue
                # every price the other bill has had, as its matchers
                # read it: a charge it took at last year's price is its
                # charge, not this pool's
                others.append((
                    budget.merchant_matcher(b["merchant"],
                                            budget._key_token(b["payee"] or "")),
                    as_dict(b["raw"]).get("bill_type") == "envelope",
                    budget.bill_amount_bands(b["amount"], b["raw"])))
    # arbitrary merchant clicked from the Transactions page — `payee` IS a
    # real merchant name, so match on its full token set
    arb_toks = budget._tokens(payee) or ({key} if key else set())
    # one compiled matcher for the bill, not one per ledger row — carrying
    # the bill's merchant identity, so the page lists the charge the bank
    # renamed exactly as the Bills page counts it
    bill_ids = (budget.bill_merchant_ids(conn, [row_with_payee]).get(payee)
                if is_bill else None)
    bill_match = (budget.merchant_matcher(bill_merchant, key, bill_ids)
                  if is_bill else None)
    # Group by the CANONICAL merchant, not the raw descriptor. One payee
    # reaches us under several strings — a feed that sends no merchant at all
    # (the raw bank descriptor, street address and all), a feed that truncates
    # it ('Example Merchant Na'), and a clean one — and the dedup map
    # already knows they are the same business. Matching raw text alone
    # would ignore those merges and list the same merchant as three
    # different histories. Token matching stays as the fallback for
    # anything with no canonical row.
    #
    # The first test is the DISPLAY key itself (merchant_dedup.DISPLAY_MERCHANT
    # over MC_JOIN — the same fragments the ledger, the Merchants catalog and
    # the bulk-recategorize preview render). Both clients link here with
    # exactly the string the ledger printed, and two kinds of merchant cannot
    # be looked up by raw text alone: an OUTLET row (a chain's fuel arm,
    # which the map cannot key because "Northwind Club" is the pump on one
    # row and the warehouse on the next), and a rename whose words are not a token subset
    # of the bank's raw text ("The UPS Store" over "UPS STORE #1234"). Both
    # would return an empty page for a name the ledger had just displayed.
    #
    # And when the name IS a live display bucket, that bucket is the whole
    # answer: the page must show exactly the rows the Merchants catalog counts
    # under it, no more. The token fallback alone cannot say that — asked for
    # "Northwind Club" it also sweeps in every "Northwind Club Gas" pump row,
    # so the history and the catalog would disagree about the same merchant in the other
    # direction. The fallback stays for names that display nowhere: bill
    # payees, older links, and raw descriptors typed or stored before a merge.
    want_display = payee
    # a BILL page is matched by the bill's own matcher alone (below), so the
    # display-bucket probe and the canonical lookup — each a pass over the
    # whole ledger — are only asked for a merchant page
    display_bucket = (False if is_bill
                      else merchant_dedup.display_in_use(conn, payee))
    want_canon = (None if is_bill or display_bucket
                  else _canonical_for(conn, payee))
    # Narrow in SQL what SQL can decide. The Python predicate below still has
    # the last word — this only decides which rows are worth carrying into the
    # worker and tokenizing, and it is a superset of that predicate, so the
    # fuzzy matching that IS the product behaviour is untouched.
    match_frag, match_params = _history_match_sql(
        is_bill, bill_merchant, key, want_cat, want_display, display_bucket,
        want_canon, arb_toks, bill_ids)
    txns = []
    for r in conn.execute(
            f"""SELECT t.id AS txn_id, t.date, t.amount, t.pending,
                      t.account_id,
                      t.merchant_id::text AS merchant_id,
                      {merchant_dedup.DISPLAY_MERCHANT} AS payee,
                      -- what the bank literally sent, kept beside the display
                      -- name: bill matching is defined on the raw descriptor's
                      -- tokens, so it must not start reading a renamed label
                      {budget.MATCH_PAYEE_SQL} AS raw_payee, t.name,
                      mc.canonical AS canon, mm.logo_url AS merchant_logo,
                      REPLACE(COALESCE(t.category_override, t.category_primary,'?'),'_',' ') AS category,
                      t.category_detailed,
                      tn.note AS note,
                      TRIM(COALESCE(i.institution_name,'') || ' ' ||
                           COALESCE(a.display_name, a.name, '')) ||
                        CASE WHEN COALESCE(a.mask,'') != '' THEN ' ' || a.mask ELSE '' END
                        AS account
               FROM transactions t JOIN accounts a ON a.id = t.account_id
                    LEFT JOIN items i ON i.id = a.item_id
                    {merchant_dedup.MC_JOIN}
                    -- the note must not be a CORRELATED subquery: Postgres
                    -- runs one seq scan of transaction_notes PER
                    -- TRANSACTION ROW for that shape, which looks free
                    -- while the table is nearly empty and is
                    -- O(rows x notes) once a ledger is annotated.
                    -- A LEFT JOIN scans it once.
                    LEFT JOIN transaction_notes tn ON tn.txn_id = t.id
               WHERE t.removed = 0 AND t.date >= %s AND t.date < %s
                 AND {match_frag}
               -- id breaks the date tie: without it two charges on one day
               -- come back in whatever order the plan happened to produce,
               -- so the same page reorders itself between requests
               ORDER BY t.date DESC, t.id DESC""",
            (since, until or dt.date(9999, 1, 1), *match_params)).fetchall():
        text = budget.match_text(r["raw_payee"], r["name"])
        ok = (bill_match(text, None, r["merchant_id"]) if is_bill
              else _merchant_row_matches(r, text, want_display, display_bucket,
                                         want_canon, arb_toks))
        if not ok and want_cat:
            ok = (budget._cat_norm(r["category"]) == want_cat
                  and not any(m(text) and (env or budget.amount_fits(
                                    bands, r["amount"], r["date"]))
                              for m, env, bands in others))
        if ok:
            txns.append(r)
    # The list shows every matching row, the twin a linked or hidden account
    # holds included, so it agrees with what a bulk edit from this page
    # would touch. The figures below are money and count each charge once:
    # a linked account's non-primary sources and a hidden account
    # contribute to nothing (links.shadow_ids), as on every other total.
    from . import links
    shadows = links.shadow_ids(conn)
    counted = [r for r in txns if r["account_id"] not in shadows]
    events = _events([{"date": as_date(r["date"]),
                       "amount": r["amount"], "payee": r["payee"] or "?",
                       "category": r["category"], "is_food": False}
                      for r in counted if r["amount"] > 0 and not r["pending"]])

    # direction: an income series (or an inflow-dominant merchant) aggregates
    # its INFLOWS — but transfers/CC-credits are the user's own money and
    # must not count in the majority vote or the displayed events
    def _real_inflow(r):
        cat = (r["category"] or "").replace("_", " ")
        return (r["amount"] < 0 and not r["pending"]
                and "TRANSFER" not in cat and "LOAN PAYMENTS" not in cat)

    inflow = ((is_bill and (row["amount"] or 0) > 0)
              or (not is_bill
                  and sum(1 for r in counted if _real_inflow(r))
                  > sum(1 for r in counted
                        if r["amount"] > 0 and not r["pending"])))
    # The monthly table's rows: one per charge (`events` merges a day's
    # charges to read a cadence), and only what the lifetime aggregate below
    # counts, so the months and the all-time figure beside them agree.
    def _real_outflow(r):
        return (r["amount"] > 0 and not r["pending"]
                and r["category"] not in ("TRANSFER IN", "TRANSFER OUT")
                and (r["category_detailed"] or "")
                != "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")

    shown = [{"date": as_date(r["date"]), "amount": abs(r["amount"])}
             for r in counted
             if (_real_inflow(r) if inflow else _real_outflow(r))]
    # The CURRENT month belongs in the table too — otherwise a bill already
    # paid this month is invisible in the monthly totals while the txn list
    # and lifetime total both show the charge
    months12 = _complete_months(today, 12) + [_month_key(today.replace(day=1))]
    totals, counts = _monthly_totals(shown, months12)
    monthly = [{"month": m, "total": round(t, 2), "count": c}
               for m, t, c in zip(months12, totals, counts) if c or t]
    # lifetime aggregate — ALL history, project spend definition (without it,
    # a transfer/card-payoff payee reads the user's own money movement as
    # hundreds of thousands 'spent all-time')
    life_total = 0.0
    life_count = 0
    life_first = life_last = None
    life_months: set = set()
    amount_side = "amount < 0" if inflow else "amount > 0"
    # a BILL is matched on the raw descriptor and the display name (its
    # merchant identity); a merchant page needs the display name and the
    # canonical for the display-first rule. Both join the merchant.
    if is_bill:
        life_cols = f"{merchant_dedup.DISPLAY_MERCHANT} AS payee, NULL AS canon"
    else:
        life_cols = (f"{merchant_dedup.DISPLAY_MERCHANT} AS payee, "
                     "mc.canonical AS canon")
    life_join = merchant_dedup.MC_JOIN
    for r in conn.execute(
            f"""SELECT t.date, t.amount, t.pending, {life_cols},
                      t.merchant_id::text AS merchant_id,
                      {budget.MATCH_PAYEE_SQL} AS raw_payee, t.name,
                      REPLACE(COALESCE(t.category_override, t.category_primary,'?'),'_',' ') AS category
               FROM transactions t
                    {life_join}
               WHERE t.removed = 0 AND t.{amount_side} AND t.pending = 0
                 AND COALESCE(t.category_detailed,'') != 'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT'
                 AND COALESCE(t.category_override, t.category_primary, '')
                     NOT IN ('TRANSFER_IN','TRANSFER_OUT')
                 AND NOT (t.account_id = ANY(%s))
                 -- the lifetime aggregate is lifetime BY DEFINITION, so it
                 -- cannot take a date bound; the merchant predicate is what
                 -- keeps it off the rest of the ledger
                 AND {match_frag}""", (shadows, *match_params)).fetchall():
        text = budget.match_text(r["raw_payee"], r["name"])
        # same display-first rule as the txn list above: the lifetime
        # aggregate sits beside it, so a different matcher here would print
        # a total that disagrees with the rows it is totalling
        ok = (bill_match(text, None, r["merchant_id"]) if is_bill
              else _merchant_row_matches(r, text, want_display, display_bucket,
                                         want_canon, arb_toks))
        if not ok and want_cat:
            ok = (budget._cat_norm(r["category"]) == want_cat
                  and not any(m(text) and (env or budget.amount_fits(
                                    bands, r["amount"], r["date"]))
                              for m, env, bands in others))
        if ok:
            life_total += abs(r["amount"])
            life_count += 1
            life_months.add((r["date"].year, r["date"].month))
            if life_first is None or r["date"] < life_first:
                life_first = r["date"]
            if life_last is None or r["date"] > life_last:
                life_last = r["date"]
    # mean over months WITH activity, not the whole span — a
    # domain that renews twice a year must not read as "$1.50/mo" because
    # ten empty months watered it down
    lifetime = {"total": round(life_total, 2), "count": life_count,
                "first": life_first, "last": life_last,
                "active_months": len(life_months),
                "avg_monthly_active": (round(life_total / len(life_months), 2)
                                       if life_months else 0.0)}
    # the ledger fit stays SPEND-only: an income page must never grow a
    # "make this an envelope" hint from paycheck deposits
    logo = next((r["merchant_logo"] for r in txns if r["merchant_logo"]), None)
    return {"txns": txns, "monthly": list(reversed(monthly)), "inflow": inflow,
            "lifetime": lifetime, "fit": ledger_fit(events, today),
            "logo": logo}


# The bill row now, with its paused flag tested the way the pass's
# snapshot query tests it (by the row's CURRENT payee, so a rename that
# committed mid-pass is followed too).
_FRESH_BILL_SQL = """
    SELECT b.amount, b.monthly_amount, b.raw, b.active,
           COALESCE((SELECT jsonb_exists(s.config->'disabled_bills', b.payee)
                       FROM tenant_settings s
                      WHERE jsonb_typeof(s.config->'disabled_bills')
                            = 'array'), false) AS budget_disabled
      FROM bills b WHERE b.id=%s"""


def _still_watched(conn, bill_row) -> bool:
    """False once the bill was paused or retired after the pass read it.
    The pass decides from a snapshot taken before any lock, and a Disable
    commits to tenant_settings without touching the bill row — so a
    proposal decided from that snapshot is re-checked here, or a bill the
    person just paused is offered for removal anyway. No row lock: the
    proposal writes nothing to the bill, and a lock held to the end of the
    pass would stall the person's own save behind it."""
    fresh = conn.execute(_FRESH_BILL_SQL, (bill_row["id"],)).fetchone()
    return bool(fresh and fresh["active"] and not fresh["budget_disabled"])


# How near a charge must sit to a price the person already turned down to
# count as that price again: a few cents of tax or usage either side, not
# the bill tolerance — a real later price change of a few dollars must
# still be offered.
REJECTED_PRICE_SLACK = 0.05


def _price_was_rejected(conn, payee: str, bill_amt: float,
                        new_amt: float) -> bool:
    """Did the person already turn down moving this bill, at its current
    amount, to (about) `new_amt`? A proposal's id carries the charge's
    month, so without this a rejected price came back every cycle it was
    charged. The rejection holds only while the bill still has the amount
    it was made against — once that moves, the question is a new one."""
    for r in conn.execute(
            "SELECT amount, evidence FROM bill_proposals "
            "WHERE kind = 'amount_change' AND status = 'rejected' "
            "AND payee = %s", (payee,)).fetchall():
        ev = as_dict(r["evidence"]) if r["evidence"] is not None else {}
        try:
            was = abs(float(r["amount"] or 0))
            made_from = abs(float(ev.get("old")))
        except (TypeError, ValueError, OverflowError):
            continue
        if (abs(made_from - abs(bill_amt)) <= 0.005 and was > 0
                and abs(was - abs(new_amt)) <= max(1.0, was * REJECTED_PRICE_SLACK)):
            return True
    return False


def _cadence_offer_is_stale(bill, raw: dict, ev: dict) -> bool:
    """True when a frequency/type offer no longer describes `bill`: its
    amount or due date is not the one the offer was made from (a due date
    the bill's own schedule rolled on to excepted). A pinned
    amount is not compared — the pin owns the amount and the approval
    keeps the bill's figure — but its due date still is. An offer that recorded
    neither (filed before it kept them) is never stale by this test.

    The cadence the offer was made from is compared too: a cadence the
    person picked by hand since is their answer to the same question, and
    approving would overwrite it — even with the due date untouched. The
    roll test runs on that stamped cadence, not the bill's current one, or
    a hand edit to a longer cycle (whose new due date sits on the NEW
    schedule) would read as the nightly's roll."""
    stamped = ev.get("old_recurrence")
    if stamped is not None:
        if not isinstance(stamped, dict) or _recurrence_stamp(raw) != {
                k: stamped.get(k) for k in ("frequency", "interval",
                                            "bill_type")}:
            return True
        roll_raw = {"recurrence": stamped.get("rule") or {}}
    else:
        roll_raw = raw
    if ev.get("old_amount") is not None and not raw.get("lock_amount"):
        try:
            made_from = round(abs(float(ev["old_amount"])), 2)
        except (TypeError, ValueError, OverflowError):
            return True
        if abs(abs(float(bill["amount"] or 0)) - made_from) > 0.005:
            return True
    if "old_due" in ev:
        try:
            due = as_date(ev["old_due"]) if ev["old_due"] else None
        except (TypeError, ValueError):
            return True
        if due != bill["due_on"] and not _rolled_on(roll_raw, due,
                                                    bill["due_on"]):
            return True
    return False


def _recurrence_stamp(raw: dict) -> dict:
    """The parts of a bill's cadence a frequency/type offer is about, in a
    form two reads of the same bill compare equal."""
    rec = raw.get("recurrence")
    rec = rec if isinstance(rec, dict) else {}
    try:
        interval = int(rec.get("interval") or 1)
    except (TypeError, ValueError, OverflowError):
        interval = None
    freq = rec.get("frequency")
    return {"frequency": freq.upper() if isinstance(freq, str) else None,
            "interval": interval,
            "bill_type": raw.get("bill_type") or "occurrence"}


def _rolled_on(raw: dict, old_due: dt.date | None,
               due: dt.date | None) -> bool:
    """True when `due` is where the bill's own schedule, counted on from
    `old_due`, lands — the nightly roll moved it, not a hand edit. A pending
    offer outlives the roll of the bill it is about; that roll changes
    nothing the offer was worked out from (the approval keeps the later
    date), so it must not withdraw the offer. A date typed off the
    schedule still does."""
    rec = _recurrence.of(raw)
    if not (old_due and due and due > old_due and rec.get("frequency")):
        return False
    try:
        return due in budget._occurrences_in_month(
            {"recurrence": rec, "anchor": old_due}, due.year, due.month)
    except (TypeError, ValueError, OverflowError):
        return False


def _offer_cadence(conn, bill_row, *, pid, kind, **kw) -> bool:
    """File a frequency/type offer about an existing bill, stamped with the
    amount, due date and cadence the bill has NOW (read fresh: the pass's snapshot
    predates the due-date roll and any drift written this same pass), so
    approving it can tell whether the bill has moved since.

    A pinned amount still gets one: the pin is about the amount, the
    offer about the cadence, and approving it keeps the pinned figure
    (_kept_amount_on_new_cadence).
    An offer withdrawn because the bill moved past it is offered again with
    the current figures — its id names the cadence, not the figures, so a
    plain insert would leave it withdrawn for good. A rejected one stays
    rejected. Only a withdrawn row is reopened: an UPDATE on a pending row
    could wait on an approval that holds it and waits on a bill this pass
    has locked, and a withdrawn row is never held that way."""
    fresh = conn.execute(
        "SELECT b.amount, b.due_on, b.raw, b.active, "
        "COALESCE((SELECT jsonb_exists(s.config->'disabled_bills', b.payee) "
        "FROM tenant_settings s WHERE jsonb_typeof(s.config->'disabled_bills')"
        " = 'array'), false) AS budget_disabled FROM bills b WHERE b.id=%s",
        (bill_row["id"],)).fetchone()
    if not fresh or not fresh["active"] or fresh["budget_disabled"]:
        return False
    if kw.get("frequency") and cadence_too_long(kw["frequency"],
                                                kw.get("interval", 1)):
        return False
    ev = dict(kw.pop("evidence", None) or {})
    ev["old_amount"] = round(abs(float(fresh["amount"] or 0)), 2)
    ev["old_due"] = fresh["due_on"].isoformat() if fresh["due_on"] else None
    fresh_raw = as_dict(fresh["raw"])
    rule = fresh_raw.get("recurrence")
    ev["old_recurrence"] = {**_recurrence_stamp(fresh_raw),
                            "rule": dict(rule) if isinstance(rule, dict) else {}}
    if _insert_proposal(conn, pid=pid, kind=kind, evidence=ev, **kw):
        return True
    return conn.execute(
        "UPDATE bill_proposals SET status='pending', decided_at=NULL, "
        "payee=%s, amount=%s, bill_type=%s, frequency=%s, interval=%s, "
        "next_due=%s, evidence=%s, created_at=now() "
        "WHERE id=%s AND kind=%s AND status='superseded'",
        (kw["payee"], kw["amount"], kw.get("bill_type", "occurrence"),
         kw.get("frequency"), kw.get("interval", 1),
         as_date(kw.get("next_due")), jsonb(ev), pid, kind)).rowcount > 0


def _propose_for(conn, bill_row, **kw) -> bool:
    """`_insert_proposal` for a proposal about an existing bill, filed only
    while that bill is still watched."""
    if not _still_watched(conn, bill_row):
        return False
    return _insert_proposal(conn, **kw)


def _apply_drift(conn, bill_row, new_amt: float, evidence: dict, stats,
                 today: dt.date | None = None):
    """Auto-update a bill's amount (no approval needed) and
    leave an `auto` audit row for the email digest."""
    today = today or localtime.household_day(conn)
    # The drift was decided from a snapshot read before the pass took any
    # lock. A hand edit (a new amount, a pin, a fresh grace stamp) that
    # committed since must win: re-read the row under its lock and skip the
    # automatic write unless the amount and the protection flags are still
    # what the decision saw. Skipping also keeps the drift notice honest —
    # it is suppressed for bills edited on or after the drift's day, on the
    # premise that no drift lands on a bill edited that day.
    # A Disable tapped mid-pass writes tenant_settings, not the bill row,
    # so the row lock alone would not see it: the paused flag is read in
    # the same statement, as the pass's snapshot read it.
    fresh = conn.execute(_FRESH_BILL_SQL + " FOR UPDATE",
                         (bill_row["id"],)).fetchone()
    if fresh is None or not fresh["active"] or fresh["budget_disabled"]:
        return
    snap_raw, fresh_raw = as_dict(bill_row["raw"]), as_dict(fresh["raw"])
    if (abs(float(fresh["amount"] or 0) - float(bill_row["amount"] or 0)) > 0.005
            or fresh_raw.get("lock_amount")
            or in_manual_grace(fresh_raw, today)
            or fresh_raw.get("manual_edited_at") != snap_raw.get("manual_edited_at")):
        return
    bill_row = dict(bill_row, monthly_amount=fresh["monthly_amount"],
                    raw=fresh["raw"])
    old = abs(bill_row["amount"] or 0)
    # a $0 row must not flip to +amount (the income convention), which
    # would make it invisible everywhere; bills are negative unless the row
    # is genuinely income (strictly positive)
    sign = 1 if (bill_row["amount"] or 0) > 0 else -1
    if old:
        monthly = (bill_row["monthly_amount"] or 0) * (new_amt / old)
    else:
        # $0 legacy row: recompute from the recurrence instead of ratio
        rec = _recurrence.of(as_dict(bill_row["raw"]))
        monthly = sign * _monthly(new_amt, rec.get("frequency"),
                                  rec.get("interval") or 1)
    # the drift IS an amount-set: the next drift needs an occurrence after
    # today, not a re-read of the same three. The amount it replaces joins
    # the bill's amount history, as a hand edit's would.
    hist = budget.amount_history_of(fresh_raw)
    if old:
        hist.append({"amount": round(old, 2), "until": today.isoformat()})
    conn.execute(
        "UPDATE bills SET amount=%s, monthly_amount=%s, synced_at=now(), "
        "raw = COALESCE(raw, '{}'::jsonb) || %s::jsonb WHERE id=%s",
        (sign * new_amt, monthly,
         jsonb({"amount_set_on": today.isoformat(),
                "amount_history": hist[-budget.AMOUNT_HISTORY_MAX:]}),
         bill_row["id"]))
    evidence = dict(evidence, old=round(old, 2), new=round(new_amt, 2))
    pid = _sig("drift", bill_row["id"], round(new_amt, 2),
               today.isoformat())
    if _insert_proposal(conn, pid=pid, kind="amount_drift", payee=bill_row["payee"],
                        amount=new_amt, evidence=evidence, status="auto"):
        stats["drift_applied"] += 1
