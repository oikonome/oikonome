"""What a bill's recurrence rule can hold — the one definition.

A rule is stored in `bills.raw->'recurrence'`: {"frequency", "interval",
"byMonthDay", "byMonth", "byDay", "bySetPos", "endOn", "dueOn"}. The save
door writes it in shape, but a restore, an older build or a hand edit can
store anything, and the occurrence expansion runs over every bill for every
month a page, an email or the nightly pass looks at. So every field is held
here to what the expansion can mean:

- `frequency` one of FREQUENCIES (upper-cased; anything else is no
  frequency, a one-time bill);
- `interval` a whole count from 1 to the longest cycle the engine accepts
  for that frequency (MAX_CYCLE_DAYS);
- `byDay` distinct weekday codes MO..SU; `bySetPos` distinct week positions
  -5..5 except 0; `byMonthDay` distinct days 1..31 or -1..-31 (counted from
  the month's end); `byMonth` distinct months 1..12;
- `endOn` / `dueOn` ISO dates.

`clean` is the writers' form (the save door, restore, a frozen month's
copy, the readers that build the engine's bill list); the accessors below
are the expansion's, and read a stored list once, through a bounded prefix,
so a row stored before this rule existed cannot stall a page either. Keys
the rule does not know are kept as they are: nothing expands them.
"""

from __future__ import annotations

from .compat import as_date

FREQUENCIES = ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")

# Days a unit of each frequency spans, as the cycle bound counts them.
UNIT_DAYS = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 30, "YEARLY": 365}

# The longest cycle a bill may repeat on: twenty years. Past it a bill's
# next due date rolls past the dates the rest of the product can read,
# and every night's bill maintenance would fail on that one row.
MAX_CYCLE_DAYS = 7305

WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}

# How far into a stored list the accessors look. No writer stores more than
# a handful of entries (the save door two days, a yearly rule one month); a
# longer list is read by its head, so its length never sets the cost.
SCAN_LIMIT = 64

_DATE_KEYS = ("endOn", "dueOn")


def max_interval(frequency: str | None) -> int:
    """The largest interval `frequency` may repeat on within MAX_CYCLE_DAYS
    (a missing or unknown frequency is counted as monthly, as the cycle
    bound counts it)."""
    unit = UNIT_DAYS.get(str(frequency or "MONTHLY").upper(), 30)
    return max(1, MAX_CYCLE_DAYS // unit)


def frequency(rec) -> str | None:
    """The rule's frequency, upper-cased, or None (no rule: a one-time
    bill) when it is missing or not one the engine expands."""
    f = rec.get("frequency") if isinstance(rec, dict) else None
    if not isinstance(f, str):
        return None
    f = f.upper()
    return f if f in FREQUENCIES else None


def _count(v) -> int | None:
    """A stored number as a whole count, or None. A bool is not a count, a
    parsed JSON number can be Infinity or NaN, and a long digit string is
    never a calendar value."""
    if isinstance(v, bool):
        return None
    if isinstance(v, str) and len(v) > 16:
        return None
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):
        return None


def interval(rec) -> int:
    """The rule's interval, from 1 to max_interval of its frequency; 1 when
    it is missing or does not read as a count."""
    raw = rec.get("interval") if isinstance(rec, dict) else None
    n = _count(raw or 1)
    if n is None or n < 1:
        return 1
    return min(n, max_interval(frequency(rec)))


def _distinct(seq, keep, limit: int) -> list:
    """The first `limit` distinct values of a stored list that `keep` maps
    to something (None drops a value), in their stored order."""
    if not isinstance(seq, (list, tuple)):
        return []
    out: dict = {}
    for v in seq[:SCAN_LIMIT]:
        k = keep(v)
        if k is not None:
            out.setdefault(k, None)
            if len(out) >= limit:
                break
    return list(out)


def _in(lo: int, hi: int, zero: bool = False):
    def keep(v):
        n = _count(v)
        if n is None or not lo <= n <= hi or (n == 0 and not zero):
            return None
        return n
    return keep


def week_days(rec) -> list[str]:
    """byDay as distinct weekday codes (MO..SU)."""
    seq = rec.get("byDay") if isinstance(rec, dict) else None
    return _distinct(seq, lambda c: c if isinstance(c, str)
                     and c in WEEKDAYS else None, len(WEEKDAYS))


def set_positions(rec) -> list[int]:
    """bySetPos as distinct week positions: 1..5 from the month's start,
    -1..-5 from its end."""
    seq = rec.get("bySetPos") if isinstance(rec, dict) else None
    return _distinct(seq, _in(-5, 5), 10)


def month_days(rec) -> list[int]:
    """byMonthDay as distinct days: 1..31, or -1..-31 counted from the
    month's last day."""
    seq = rec.get("byMonthDay") if isinstance(rec, dict) else None
    return _distinct(seq, _in(-31, 31), 62)


def months(rec) -> list[int]:
    """byMonth as distinct months 1..12."""
    seq = rec.get("byMonth") if isinstance(rec, dict) else None
    return _distinct(seq, _in(1, 12), 12)


_LISTS = (("byDay", week_days), ("bySetPos", set_positions),
          ("byMonthDay", month_days), ("byMonth", months))


def clean(rec) -> dict:
    """`rec` held to what the engine can mean (see the module note): a new
    dict, `rec` is not changed. A field that does not read is dropped, never
    the rule; anything not a dict is no rule ({})."""
    if not isinstance(rec, dict):
        return {}
    out = dict(rec)
    if "frequency" in out:
        f = frequency(out)
        if f is None:
            out.pop("frequency")
        else:
            out["frequency"] = f
    if "interval" in out:
        if _count(out["interval"]) is None:
            out.pop("interval")
        else:
            out["interval"] = interval(out)
    for key, read in _LISTS:
        if key in out:
            vals = read(out)
            if vals:
                out[key] = vals
            else:
                out.pop(key)
    for key in _DATE_KEYS:
        if key in out:
            try:
                if not isinstance(out[key], str):
                    raise ValueError
                as_date(out[key])
            except (TypeError, ValueError, OverflowError):
                out.pop(key)
    return out


def of(raw) -> dict:
    """The clean rule of a bill's raw config ({} when it has none)."""
    return clean(raw.get("recurrence") if isinstance(raw, dict) else None)
