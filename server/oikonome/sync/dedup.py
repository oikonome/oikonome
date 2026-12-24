"""One-to-one, name-aware cross-source dedup shared by the file importers.

A file import overlapping an aggregator's window must not double-count a
charge. A per-row rule (`amount = %s` within ±3 days, LIMIT 1, matched row
never consumed) is not enough: one existing row would absorb unlimited
import rows, and with no merchant check $100 at merchant X would suppress
an unrelated $100 at merchant Y. So:

  * candidates (other-source rows on the account, around the batch's
    dates) are fetched ONCE per import;
  * the batch is matched as a whole: every row first looks for its own
    day, and only what is left over looks a day, two or three away. Row by
    row, a fare on the 28th would take the 27th's copy before the 27th's
    own row came;
  * name-token overlap is REQUIRED unless the dates are identical (bank
    descriptors can be opaque — "POS DEBIT 4417" — so a same-day
    exact-amount hit is trusted when a side carries no substantive name
    tokens). When BOTH sides carry real merchant tokens and they
    conflict outright, a same-day exact-amount coincidence is two
    different purchases (two $4.50 coffees), not a duplicate;
  * each existing row consumes at most one import row;
  * a match on ANOTHER day also needs the other side to cover the row's
    own day, or the charge to be alone on both sides (`may_drift`). Past
    its last day, or before its first, the other side says nothing about
    that day, and a daily fare there is a new charge, not a late copy.
    Repeats that cannot be told apart are kept: a double can be seen and
    removed, a charge left out is never noticed.

Skipped rows are still reported as skipped_duplicates by the callers.
"""

from __future__ import annotations

import datetime as dt
import re

WINDOW_DAYS = 3

# generic merchant-string filler that must not count as a name signal
# ("PETCO STORE" vs "SAFEWAY STORE" is NOT an overlap)
_STOPWORDS = {
    "store", "stores", "shop", "inc", "llc", "ltd", "corp", "company",
    "the", "and", "com", "www", "pos", "online", "web", "payment",
    "purchase", "debit", "credit", "card", "ach", "check", "transaction",
}


def _tokens(*names: str | None) -> set[str]:
    """Lowercase alpha-ish tokens (len >= 3, not pure digits, no generic
    filler) — the overlap test unit. 'SAFEWAY STORE 123' vs 'Safeway'
    share {'safeway'}."""
    toks: set[str] = set()
    for n in names:
        if not n:
            continue
        for t in re.split(r"[^a-z0-9]+", n.lower()):
            if len(t) >= 3 and not t.isdigit() and t not in _STOPWORDS:
                toks.add(t)
    return toks


def _distinct_names(a: set[str], b: set[str]) -> bool:
    """True when both sides carry substantive merchant tokens that share
    NOTHING — not even a squished-name substring ('burgerking' vs
    {'burger','king'}). That's positive evidence of two different
    merchants; an empty side (opaque bank descriptor) is no evidence."""
    if not a or not b or (a & b):
        return False
    return not any(x in y or y in x for x in a for y in b)


# How close to the edge of what the other side covers a match on another day
# still needs the charge to be a lone one, and how far around it a second
# charge of the same shop and amount says it is not.
LONE_DAYS = 7


class Cover:
    """The days another source speaks for, as merged (first, last) spans.
    A feed is one source; each imported file is its own, so the months
    between two files are not taken as covered."""

    def __init__(self, spans):
        merged: list[list] = []
        for lo, hi in sorted(spans):
            if merged and lo <= merged[-1][1] + dt.timedelta(days=1):
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        self.spans = [(lo, hi) for lo, hi in merged]

    def holds(self, day: dt.date, margin: int = 0) -> bool:
        m = dt.timedelta(days=margin)
        return any(lo + m <= day <= hi - m for lo, hi in self.spans)


def read_cover(conn, account_id: str, *, exclude_prefix: str = "",
               files_only: bool = False,
               max_date: dt.date | None = None) -> Cover:
    """What the account's rows from other sources cover. Rows a script
    pushes are one source per script format, however many pushes brought
    them: each push only restates the newest days."""
    from .base import FILE_IMPORT_ID_PREFIXES, TOKEN_PUSHED_KEY
    files = [p + "%" for p in FILE_IMPORT_ID_PREFIXES]
    rows = conn.execute(
        """SELECT min(date) AS lo, max(date) AS hi FROM (
             SELECT date, CASE
                 WHEN NOT id LIKE ANY(%(files)s) THEN ''
                 WHEN jsonb_typeof(raw) = 'object'
                      AND NOT raw @> jsonb_build_object(%(pushed)s::text, true)
                   THEN COALESCE(raw->>'_batch', split_part(id, ':', 1))
                 ELSE split_part(id, ':', 1) END AS source
               FROM transactions
              WHERE account_id = %(account)s AND removed = 0
                AND date IS NOT NULL
                AND (%(own)s = '' OR id NOT LIKE %(own)s || ':%%')
                AND (NOT %(only)s OR id LIKE ANY(%(files)s))
                AND (%(until)s::date IS NULL OR date <= %(until)s::date)) s
            GROUP BY source""",
        {"files": files, "pushed": TOKEN_PUSHED_KEY, "account": account_id,
         "own": exclude_prefix, "only": files_only,
         "until": max_date}).fetchall()
    return Cover((r["lo"], r["hi"]) for r in rows)


def may_drift(cover: Cover, day: dt.date, lone, lone_in_batch) -> bool:
    """Whether a row dated `day` may be the copy of a row the other side
    holds on another day.

    Well inside what the other side covers it may: that side holds the
    charge, on this day or a few away. Within WINDOW_DAYS of an edge its
    copy could lie just past it, so there only a lone charge matches, never
    one of a run of the same fare. Past the edge it must be alone on both
    sides: one charge here and one there, with no other of that shop and
    amount near, is a charge the two sides date differently far more often
    than two charges that happen to straddle the edge."""
    if cover.holds(day, WINDOW_DAYS):
        return True
    return lone() and (cover.holds(day) or lone_in_batch())


def is_lone(day: dt.date, same_on, ceiling: int) -> bool:
    """Whether at most one row like this one lies within LONE_DAYS of
    `day`; `same_on(day)` says, for each row of the amount that day,
    whether it is of the same shop. Too many to look through reads as
    not alone."""
    seen = scanned = 0
    for off in range(-LONE_DAYS, LONE_DAYS + 1):
        for same in same_on(day + dt.timedelta(days=off)):
            scanned += 1
            seen += bool(same)
            if seen > 1 or scanned > ceiling:
                return False
    return True


def pair_rows(rows: list[tuple], cell, drift_ok, ceiling: int,
              allowed=lambda i, c: True) -> list[dict | None]:
    """The candidate each row is a copy of, or None; each candidate is
    given to one row and marked used.

    `rows` are (cents, date, tokens); `cell(cents, date)` lists the
    candidates of that amount and day; `drift_ok(i, c, day)` judges a match
    on another day, by the row and the account `c` stands on alone. Same-day
    matches come first over all rows, by name and then on the amount alone,
    then one day away, two, three. A row left over may still make room by
    moving others within the same rules: in a run of the same fare posted a
    day or two late, taking the nearest copy each time leaves rows without
    one that all have one."""
    got: list[dict | None] = [None] * len(rows)
    owner: dict[int, int] = {}
    # (cents, date) -> {position of a used candidate: where to look next}. A
    # used one is never free again, so it is walked past once and not once
    # per row: a run of thousands of one fare is all used by its first half.
    skips: dict[tuple, dict[int, int]] = {}

    def unused(cents, d):
        cands, skip = cell(cents, d), skips.setdefault((cents, d), {})
        k = 0
        while True:
            at = k
            while at in skip:
                at = skip[at]
            while k != at:                  # shorten the way for the next row
                skip[k], k = at, skip[k]
            if k >= len(cands):
                return
            if cands[k]["used"]:
                skip[k] = k + 1
                continue
            yield cands[k]
            k += 1

    # whether a row may be matched on another day is asked once for each
    # account a candidate stands on, not once for each candidate
    drifts: dict[tuple, bool] = {}

    def drifts_ok(i, c, d):
        key = (i, c.get("account"))
        if key not in drifts:
            drifts[key] = drift_ok(i, c, d)
        return drifts[key]

    def options(i, gap, named=None, free=False):
        cents, day, toks = rows[i]
        step = dt.timedelta(days=gap)
        for d in ((day,) if not gap else (day - step, day + step)):
            for c in (unused if free else cell)(cents, d):
                if not allowed(i, c):
                    continue
                overlap = bool(toks & c["tokens"])
                if gap:
                    ok = overlap and drifts_ok(i, c, d)
                elif named is None:
                    ok = overlap or not _distinct_names(toks, c["tokens"])
                else:
                    ok = (overlap if named else not overlap
                          and not _distinct_names(toks, c["tokens"]))
                yield c, ok

    def take(i, c):
        c["used"] = True
        got[i] = c
        owner[id(c)] = i

    for gap, named in ((0, True), (0, False),
                       *((g, None) for g in range(1, WINDOW_DAYS + 1))):
        for i in range(len(rows)):
            if got[i] is not None:
                continue
            scanned = 0
            for c, ok in options(i, gap, named, free=True):
                scanned += 1
                if scanned > ceiling:
                    break           # bounded work beats a perfect match
                if ok:
                    take(i, c)
                    break

    def make_room(start) -> bool:
        came: dict[int, tuple[int, dict]] = {}     # candidate -> its asker
        queue, scanned = [start], 0
        for i in queue:
            for gap in range(WINDOW_DAYS + 1):
                for c, ok in options(i, gap):
                    scanned += 1
                    if scanned > ceiling:
                        return False
                    if not ok or id(c) in came:
                        continue
                    came[id(c)] = (i, c)
                    if c["used"]:
                        # one an earlier page took stays taken
                        if id(c) in owner:
                            queue.append(owner[id(c)])
                        continue
                    while True:
                        asker, c = came[id(c)]
                        left = got[asker]
                        take(asker, c)
                        if left is None:
                            return True
                        c = left
        return False

    for i in range(len(rows)):
        if got[i] is None:
            make_room(i)
    return got


# The candidate fetch and the per-row scan both run synchronously inside
# the request handler, so both need hard bounds (rowcap.py caps the import
# file's rows; these cap the other side of the product). The fetch ceiling
# is far past any real account's history, so only a pathological account
# refuses.
# The per-row ceiling bounds the worst case where thousands of existing
# rows share one (amount, date) cell: past it the row is treated as new
# (a possible duplicate imports; nothing real is lost).
MAX_CANDIDATES = 200_000
SCAN_CEILING = 400


class Deduper:
    """Per-import matcher. Build it with the batch's dates (one candidate
    fetch), then ask `covered()` once for all the import's rows.

    Candidates are indexed by (cents, date) so a row only ever examines
    rows that could actually match — a flat list makes every row scan the
    account's whole fetched history, an O(rows × candidates) product that
    pins a worker for hours on one big import."""

    def __init__(self, conn, account_id: str, exclude_prefix: str,
                 dates: list[dt.date], *,
                 max_candidates: int | None = None,
                 scan_ceiling: int | None = None,
                 max_date: dt.date | None = None):
        self._by_cell: dict[tuple[int, dt.date], list[dict]] = {}
        self._scan_ceiling = scan_ceiling or SCAN_CEILING
        self._read_cover = lambda: read_cover(
            conn, account_id, exclude_prefix=exclude_prefix,
            max_date=max_date)
        self._cover: Cover | None = None
        if not dates:
            return
        limit = max_candidates or MAX_CANDIDATES
        lo, hi = min(dates), max(dates)
        # max_date caps the candidate pool at a caller-known boundary —
        # the reconnect guard passes its restore cutoff so rows the
        # in-flight backfill itself inserted can never absorb later pages.
        cand_hi = hi + dt.timedelta(days=LONE_DAYS)
        if max_date is not None and max_date < cand_hi:
            cand_hi = max_date
        rows = conn.execute(
            """SELECT date, amount, name, merchant_name FROM transactions
               WHERE removed = 0 AND account_id = %s
                 AND amount IS NOT NULL   -- never a same-amount twin
                 AND id NOT LIKE %s
                 AND date BETWEEN %s AND %s
               LIMIT %s""",
            (account_id, exclude_prefix + ":%",
             lo - dt.timedelta(days=LONE_DAYS), cand_hi, limit + 1)).fetchall()
        if len(rows) > limit:
            raise ValueError(
                "this account has too much existing history in the file's "
                "date range to check for duplicates — split the file into "
                "smaller date ranges and import them one at a time")
        for r in rows:
            cell = (round(float(r["amount"]) * 100), r["date"])
            self._by_cell.setdefault(cell, []).append({
                "tokens": _tokens(r["name"], r["merchant_name"]),
                "used": False,
            })

    def covered(self, rows) -> list[bool]:
        """For each (date, amount, *names) row of the import, whether an
        existing other-source row already is that charge. Matched rows are
        consumed and can't absorb another."""
        mine = [(round(r[1] * 100), r[0], _tokens(*r[2:])) for r in rows]
        batch: dict[tuple[int, dt.date], list[int]] = {}
        for i, (cents, day, _) in enumerate(mine):
            batch.setdefault((cents, day), []).append(i)

        def lone(i):
            cents, day, toks = mine[i]
            return is_lone(day, lambda d: (
                toks & c["tokens"] for c in self._by_cell.get((cents, d), ())),
                self._scan_ceiling)

        def lone_in_batch(i):
            cents, day, toks = mine[i]
            return is_lone(day, lambda d: (
                toks & mine[j][2] for j in batch.get((cents, d), ())),
                self._scan_ceiling)

        def drift_ok(i, c, d):
            if self._cover is None:
                self._cover = self._read_cover()
            return may_drift(self._cover, mine[i][1], lambda: lone(i),
                             lambda: lone_in_batch(i))

        return [c is not None for c in pair_rows(
            mine, lambda cents, d: self._by_cell.get((cents, d), ()),
            drift_ok, self._scan_ceiling)]

    def claim(self, date: dt.date, amount: float, *names: str | None) -> bool:
        """`covered` for a single row."""
        return self.covered([(date, amount, *names)])[0]
