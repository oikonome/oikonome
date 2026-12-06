"""A seasonal bill's estimate reads one payment per occurrence
(specs/today-figures.md, "A seasonal bill is estimated from last year"):
each payment, with the bill's usual lag taken out, belongs to the
occurrence whose due date is nearest to it, across a month's edge, so
where a payment posted never changes the estimate; and whenever an occurrence the estimate reads does not hold
exactly one payment, the forecast walks the bill's plain amount. Figures
and names are invented."""

import calendar
import datetime as dt
import random
import unittest

from oikonome.engine import forecast

from . import props

D = dt.date
PLAIN = 140.0
TODAY = D(2026, 11, 20)
# Jul 2025 .. Oct 2026, one amount per occurrence; last December $170,
# Aug-Oct $100, $105, $115 a year ago and $108, $114, $126 this year
YEAR = [96, 100, 105, 115, 150, 170, 176, 162, 138, 118, 104, 98, 94, 108,
        114, 126]


def _bill(day: int, **rec) -> dict:
    return {"amount": PLAIN,
            "recurrence": {"frequency": "MONTHLY", "interval": 1,
                           "byMonthDay": [day], **rec}}


def _due(y: int, m: int, day: int) -> dt.date:
    """The bill's date in a month: the day held to the month's length, a
    negative day counted from its end."""
    last = calendar.monthrange(y, m)[1]
    return D(y, m, min(day, last) if day > 0 else max(last + 1 + day, 1))


def _paid(day: int, vals: list = YEAR, start: tuple = (2025, 7),
          moved: dict | None = None, skip: tuple = (), lag: int = 0) -> list:
    """One payment per occurrence from `start`, posted `lag` days from its
    due date, and `moved` gives an occurrence a further number of days to
    slide by; `skip` names occurrences never paid. Newest first."""
    y, m = start
    out = []
    for v in vals:
        if (y, m) not in skip:
            on = _due(y, m, day) + dt.timedelta(
                days=lag + (moved or {}).get((y, m), 0))
            out.append((on, float(v), "chk"))
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    return sorted(out, reverse=True)


class OnePaymentPerOccurrence(unittest.TestCase):
    amount = staticmethod(forecast.occurrence_amount)

    def test_a_payment_that_posted_after_the_months_end_is_its_own_months(
            self):
        # November's payment, due the 30th, posted December 2: December
        # then holds two payments and November none
        on_time = self.amount(_bill(30), _paid(30), D(2026, 12, 30), TODAY)
        slid = self.amount(_bill(30), _paid(30, moved={(2025, 11): 2}),
                           D(2026, 12, 30), TODAY)
        self.assertTrue(on_time[1])
        self.assertEqual(slid, on_time)
        # 170 x (108 + 114 + 126) / (100 + 105 + 115)
        self.assertEqual(slid, (184.87, True))
        # and November's occurrence still has its own payment to read
        self.assertEqual(
            self.amount(_bill(30), _paid(30, moved={(2025, 11): 2}),
                        D(2026, 11, 30), TODAY),
            self.amount(_bill(30), _paid(30), D(2026, 11, 30), TODAY))

    def test_a_payment_taken_a_day_early_is_the_next_months(self):
        # due the 1st; January's was taken December 31
        on_time = self.amount(_bill(1), _paid(1), D(2026, 12, 1), TODAY)
        early = self.amount(_bill(1), _paid(1, moved={(2026, 1): -1}),
                            D(2026, 12, 1), TODAY)
        self.assertEqual(on_time, (184.87, True))
        self.assertEqual(early, on_time)

    def test_a_slid_payment_in_the_trend_months_leaves_the_trend_alone(self):
        # September's payment posted October 2: the trend's three months
        # and their twins each still hold their own
        moved = {(2026, 9): 2, (2025, 8): 3}
        self.assertEqual(
            self.amount(_bill(30), _paid(30, moved=moved), D(2026, 12, 30),
                        TODAY), (184.87, True))

    def test_a_skipped_month_is_not_filled_from_an_older_payment(self):
        # a bill steady for the last twelve months, one of them skipped,
        # with one large payment thirteen months back: the year that is
        # measured for variation is twelve months, not twelve payments
        steady = [PLAIN, PLAIN, PLAIN, 300.0] + [PLAIN + (i % 2)
                                                 for i in range(12)]
        got = self.amount(_bill(10), _paid(10, steady, skip=((2026, 3),)),
                          D(2026, 12, 10), TODAY)
        self.assertEqual(got, (PLAIN, False))

    def test_a_skipped_month_the_estimate_does_not_read_still_estimates(
            self):
        got = self.amount(_bill(10), _paid(10, skip=((2026, 3),)),
                          D(2026, 12, 10), TODAY)
        self.assertEqual(got, (184.87, True))

    def test_a_skipped_month_the_estimate_reads_walks_the_plain_amount(self):
        for gone in ((2025, 12), (2025, 9), (2026, 10)):
            got = self.amount(_bill(10), _paid(10, skip=(gone,)),
                              D(2026, 12, 10), TODAY)
            self.assertEqual(got, (PLAIN, False), gone)

    def test_a_second_payment_in_one_occurrence_walks_the_plain_amount(self):
        # a genuine extra payment two days after last December's
        for when in (D(2025, 12, 12), D(2025, 9, 14), D(2026, 4, 8)):
            hist = sorted(_paid(10) + [(when, 60.0, "chk")], reverse=True)
            got = self.amount(_bill(10), hist, D(2026, 12, 10), TODAY)
            self.assertEqual(got, (PLAIN, False), when)

    def test_a_bill_that_is_not_once_a_month_walks_its_plain_amount(self):
        hist = _paid(10)
        for rec in ({"frequency": "MONTHLY", "interval": 2,
                     "byMonthDay": [10]},
                    {"frequency": "MONTHLY", "interval": 1,
                     "byMonthDay": [1, 15]},
                    {"frequency": "WEEKLY", "interval": 2},
                    {"frequency": "YEARLY", "interval": 1}):
            got = self.amount({"amount": PLAIN, "recurrence": rec}, hist,
                              D(2026, 12, 10), TODAY)
            self.assertEqual(got, (PLAIN, False), rec)

    def test_the_order_the_payments_arrive_in_does_not_matter(self):
        hist = _paid(30, moved={(2025, 11): 2})
        want = self.amount(_bill(30), hist, D(2026, 12, 30), TODAY)
        self.assertTrue(want[1])
        for seed in props.seeds(10):
            mixed = list(hist)
            random.Random(seed).shuffle(mixed)
            self.assertEqual(self.amount(_bill(30), mixed, D(2026, 12, 30),
                                         TODAY), want)

    def test_a_bill_due_on_the_months_last_day_is_keyed_to_that_day(self):
        # byMonthDay -1: February's payment posted March 2
        last = _bill(-1)
        on_time = self.amount(last, _paid(-1), D(2026, 12, 31), TODAY)
        slid = self.amount(last, _paid(-1, moved={(2026, 2): 2}),
                           D(2026, 12, 31), TODAY)
        self.assertEqual(on_time, (184.87, True))
        self.assertEqual(slid, on_time)

    def test_where_payments_posted_never_changes_the_estimate(self):
        """Generated: any payments sliding a few days either way — over a
        month's edge or not — give the estimate of the same payments made
        on their due dates; and the answer is the plain amount or inside
        the clamps on the occurrence's own payment a year ago."""
        lo, hi = forecast.SEASONAL_AMOUNT_CLAMP
        rlo, rhi = forecast.SEASONAL_RATIO_CLAMP
        months = []
        y, m = 2025, 7
        for _ in range(16):
            months.append((y, m))
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        for seed in props.seeds(40):
            rng = random.Random(seed)
            day = rng.choice([1, 2, 10, 28, 30, 31, -1])
            vals = [rng.randint(70, 260) for _ in range(16)]
            moved = {k: rng.randint(-4, 6)
                     for k in rng.sample(months, rng.randint(1, 6))}
            due = _due(2026, 12, day)
            want = self.amount(_bill(day), _paid(day, vals), due, TODAY)
            got = self.amount(_bill(day), _paid(day, vals, moved=moved),
                              due, TODAY)
            self.assertEqual(got, want, (seed, day, moved))
            if got[1]:
                last = vals[months.index((2025, 12))]
                self.assertTrue(
                    max(last * rlo, PLAIN * lo) - 0.01 <= got[0]
                    <= min(last * rhi, PLAIN * hi) + 0.01
                    or got[0] in (round(PLAIN * lo, 2), round(PLAIN * hi, 2)),
                    (seed, got, last))
            else:
                self.assertEqual(got[0], PLAIN)


class AUsualLagIsTakenOutFirst(unittest.TestCase):
    """A bill whose typed day is far from the day it is really paid: the
    bill's usual lag comes out before a payment is given its occurrence,
    so a steady lag of any size inside the window reads as the same
    payments made on the day itself."""
    amount = staticmethod(forecast.occurrence_amount)

    def _months(self) -> list:
        out, (y, m) = [], (2025, 7)
        for _ in range(len(YEAR)):
            out.append((y, m))
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        return out

    def test_a_bill_paid_half_a_month_after_its_day_reads_its_own_months(
            self):
        for day in (10, 15):
            on_day = self.amount(_bill(day), _paid(day), D(2026, 12, day),
                                 TODAY)
            self.assertEqual(on_day, (184.87, True))
            for lag in (14, 15, 16, 17):
                got = self.amount(_bill(day), _paid(day, lag=lag),
                                  D(2026, 12, day), TODAY)
                self.assertEqual(got, on_day, (day, lag))

    def test_a_steady_lag_with_weekend_jitter_reads_as_paid_on_the_day(self):
        """Generated: every payment `lag` days from its date, each a few
        days either way of that, for every lag the window names."""
        # the window less the jitter at each end, where a payment is on
        # a neighbouring occurrence's date
        lo = forecast.SEASONAL_LAG_EARLIEST + 3
        hi = lo + 24
        months = self._months()
        for day in (1, 5, 10, 15, 20, 28, 31, -1):
            due = _due(2026, 12, day)
            on_day = self.amount(_bill(day), _paid(day), due, TODAY)
            self.assertEqual(on_day, (184.87, True))
            for lag in range(lo, hi + 1):
                for seed in props.seeds(6):
                    rng = random.Random(seed * 1000 + lag)
                    moved = {k: rng.randint(-3, 3) for k in months}
                    got = self.amount(
                        _bill(day), _paid(day, lag=lag, moved=moved), due,
                        TODAY)
                    self.assertEqual(got, on_day, (day, lag, seed))

    def test_a_lag_past_the_window_is_one_occurrence_over_never_a_muddle(
            self):
        """A payment 15 days early is on the date of one 15 days late for
        the occurrence before, so a lag outside the window is read as the
        neighbouring occurrence's — the whole history together, never some
        payments one way and some the other."""
        months = self._months()
        for day in (1, 10, 15, 28, -1):
            due = _due(2026, 12, day)
            whole = {self.amount(_bill(day), _paid(day, start=start), due,
                                 TODAY)
                     for start in ((2025, 6), (2025, 7), (2025, 8))}
            for lag in range(-15, 26):
                for seed in props.seeds(4):
                    rng = random.Random(seed * 1000 + lag)
                    moved = {k: rng.randint(-3, 3) for k in months}
                    got = self.amount(
                        _bill(day), _paid(day, lag=lag, moved=moved), due,
                        TODAY)
                    self.assertIn(got, whole, (day, lag, seed))

    def test_payments_on_no_usual_day_walk_the_plain_amount(self):
        # one payment a month, on days all over it
        rng = random.Random(7)
        moved = {k: rng.choice([-13, -9, -5, 0, 4, 9, 13])
                 for k in self._months()}
        hist = _paid(15, moved=moved)
        spread = sorted(abs(v) for v in moved.values())
        self.assertGreater(spread[len(spread) // 2],
                           forecast.SEASONAL_LAG_SCATTER_DAYS)
        self.assertEqual(self.amount(_bill(15), hist, D(2026, 12, 15),
                                     TODAY), (PLAIN, False))
