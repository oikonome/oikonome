"""A bonus paid inside the regular check (specs/today-figures.md, "A
bonus under the paycheck's own name"): one deposit on the payday that
carries the check and a bonus together. The part of the check clearly
above the check's own size (forecast.check_overages) is beyond the
paycheck; three such a quarter apart are walked like any bonus — half
the usual, five days late, an estimate the firm walk leaves out — and
"why it missed" splits that deposit between the paycheck and the bonus to
the cent. A raise, a catch-up check after a missed payday, a last check
carrying a payout, a check paid as two deposits, and overtime weeks are
never a bonus. Figures and names are invented."""

import contextlib
import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import budget, forecast
from oikonome.engine import forecast_score as fs

from .forecast_bench import metrics
from .test_a_bonus_under_the_paychecks_name import (PAY, PAYER, _Base, _dep,
                                                    _months)
from .util import TODAY, add_bill, add_txn

D = dt.date
# the 3,300 check with 3,450 on top
QUARTER_CHECK = 6750.0


def _quarters(days, k=3, step=3, last=1):
    """Every `step`-th of `days` from the `last`-th from the end, `k` of
    them."""
    return {days[-last - step * i] for i in range(k)}


class ExpectedNextQuarter(_Base):
    def test_a_bonus_inside_the_check_is_expected_next_quarter(self):
        days = _months(28)
        q = _quarters(days, last=3)         # the latest in April
        self.monthly(28, amount=lambda d: QUARTER_CHECK if d in q
                     else self.CHECK)
        rule = self.rule()
        self.assertIsNotNone(rule)
        self.assertEqual(rule["payer"], PAYER)
        self.assertEqual(rule["usual"], 3450.0)
        self.assertEqual(rule["amount"], 1725.0)
        f = self.build()
        self.assertEqual(self.walked(f), [("2026-08-02", 1725.0)])
        # the regular check is still walked at its own size
        checks = [a for d, a, p in f["events"]
                  if p == PAYER and d == "2026-07-28"]
        self.assertEqual(checks, [self.CHECK])
        # an estimate: the firm walk leaves it out
        usual = f["pace_usual"]
        firm = dict(metrics.firm_series(f, usual, TODAY))
        gap = {d: round(v - firm[d], 2) for d, v in usual["series"]}
        self.assertEqual(gap["2026-08-01"], 0.0)
        self.assertEqual(gap["2026-08-02"], 1725.0)


class ABonusSeriesOfItsOwn(_Base):
    """The household also keeps the quarter's extra as an income series
    of its own, matching the same deposits: that series already walks it,
    so nothing is learned on top — whichever name sorts first."""

    def _with_series(self, payee):
        days = _months(28)
        q = _quarters(days, last=3)         # the latest in April
        self.monthly(28, amount=lambda d: QUARTER_CHECK if d in q
                     else self.CHECK)
        add_bill(self.conn, payee, 3450.0, interval=3,
                 next_due=D(2026, 7, 28), income=True,
                 last_seen=D(2026, 4, 28), merchant=PAYER)
        f = self.build()
        # its own series walks the quarter (once, in the horizon); no
        # estimate of it is added
        self.assertEqual(len([d for d, a, p in f["events"]
                              if p == payee]), 1)
        self.assertEqual(self.walked(f), [])
        self.assertIsNone(self.rule())

    def _projected_once(self, payee):
        f = self.build()
        own = [a for d, a, p in f["events"] if p == payee]
        # the series of its own walks the quarter, or nothing does; the
        # bonus is never walked a second time as an estimate
        self.assertLessEqual(len(own), 1)
        self.assertEqual(self.walked(f), [])
        self.assertIsNone(self.rule())

    def test_a_bonus_series_due_days_off_the_check_walks_it_once(self):
        days = _months(28)
        q = _quarters(days, last=3)         # the latest in April
        self.monthly(28, amount=lambda d: QUARTER_CHECK if d in q
                     else self.CHECK)
        payee = f"{PAYER} Bonus"
        add_bill(self.conn, payee, 3450.0, interval=3,
                 next_due=D(2026, 7, 20), income=True,
                 last_seen=D(2026, 4, 20), merchant=PAYER)
        self._projected_once(payee)

    def test_a_mid_month_bonus_series_with_old_deposits_walks_it_once(
            self):
        # the household's bonus series from when the bonus came on its
        # own, mid-month, under its own line; a year on, it is paid
        # inside the check
        days = _months(28)
        q = _quarters(days, last=3)
        self.monthly(28, amount=lambda d: QUARTER_CHECK if d in q
                     else self.CHECK)
        for d in (D(2025, 4, 15), D(2025, 7, 15)):
            add_txn(self.conn, d, -3450.0, PAY + " BONUS", account="chk",
                    primary="INCOME", detailed="INCOME_WAGES")
        payee = f"{PAYER} Bonus"
        add_bill(self.conn, payee, 3450.0, interval=3,
                 next_due=D(2026, 7, 15), income=True,
                 last_seen=D(2025, 7, 15))
        self._projected_once(payee)

    def test_a_bonus_series_named_after_the_payroll_walks_it_once(self):
        self._with_series(f"{PAYER} Bonus")

    def test_a_bonus_series_named_before_the_payroll_walks_it_once(self):
        self._with_series("Holloway Bonus")


class LandingWithItsContext(_Base):
    """Paid on the 15th, the bonus due today: telling a landing quarter
    check from a regular one needs the checks of the months before it."""

    def setUp(self):
        super().setUp()
        days = _months(15, upto=TODAY)
        q = _quarters(days, last=3)          # April, January, October
        self.monthly(15, amount=lambda d: QUARTER_CHECK if d in q
                     else self.CHECK)

    def test_it_is_walked_before_the_quarter_check_lands(self):
        self.assertEqual(self.walked(), [("2026-07-20", 1725.0)])

    def test_the_quarter_check_landing_today_stops_it(self):
        # the check sized by the months before it, not by today's alone
        _dep(self.conn, TODAY, QUARTER_CHECK)
        self.assertEqual(self.walked(), [])

    def test_a_smaller_bonus_inside_the_check_reads_as_it_landing(self):
        # 1,700 on top of the check today: the bonus, smaller, landing
        _dep(self.conn, TODAY, 5000.0)
        self.assertEqual(self.walked(), [])

    def test_a_regular_check_today_is_not_it_landing(self):
        _dep(self.conn, TODAY, self.CHECK)
        self.assertEqual(self.walked(), [("2026-07-20", 1725.0)])


class TheDrill(_Base):
    def _night_then_landing(self, landing_amount, then=None,
                            drill_after=1, drill_in=contextlib.nullcontext):
        days = _months(20)
        q = _quarters(days, last=3)          # the latest in April
        self.monthly(20, amount=lambda d: QUARTER_CHECK if d in q
                     else self.CHECK)
        self.conn.execute("UPDATE accounts SET updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.assertTrue(fs.record(self.conn, TODAY))
        later = TODAY + dt.timedelta(days=30)
        _dep(self.conn, D(2026, 7, 20), landing_amount)
        self.conn.execute("UPDATE accounts SET balance_available = 9000, "
                          "balance_current = 9000, updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.conn._memo = None
        self.assertTrue(fs.record(self.conn, later))
        if then:
            then(later)
        with drill_in():
            out = fs.miss(self.conn, later, 30,
                          later + dt.timedelta(days=drill_after))
        self.assertIsNotNone(out)
        self.assertEqual(round(sum(p["diff"] for p in out["parts"]) * 100),
                         round(out["error"] * 100))
        return {p["kind"]: p for p in out["parts"]}

    def test_a_raises_first_check_in_the_drill_is_the_paycheck(self):
        # July's check is a third more and August's, after the graded
        # day, stayed there: a raise, so the paycheck arrived higher
        def after(later):
            _dep(self.conn, D(2026, 8, 20), 4400.0)
        parts = self._night_then_landing(4400.0, then=after,
                                         drill_after=7)
        self.assertEqual(parts["bonus"]["actual"], 0.0)
        self.assertEqual(parts["paychecks"]["actual"], 4400.0)

    def test_a_stopped_series_payout_in_the_drill_is_the_paycheck(self):
        # today's stopped series: the job ended, the last check carried
        # a payout — not the bonus landing
        parts = self._night_then_landing(
            QUARTER_CHECK, drill_in=lambda: mock.patch.object(
                forecast, "stopped_paychecks",
                lambda *a, **k: {PAYER: D(2026, 7, 20)}))
        self.assertEqual(parts["bonus"]["actual"], 0.0)
        self.assertEqual(parts["paychecks"]["actual"], QUARTER_CHECK)

    def test_the_drill_splits_the_check_from_the_bonus_inside_it(self):
        parts = self._night_then_landing(QUARTER_CHECK)
        self.assertEqual(parts["bonus"]["predicted"], 1725.0)
        self.assertEqual(parts["bonus"]["actual"], 3450.0)
        self.assertEqual(parts["paychecks"]["actual"], self.CHECK)


    def test_an_unclaimed_check_with_the_bonus_inside_still_splits(self):
        # no income series claims the landing row in the window (the
        # owners the drill reads come back without it): the part above
        # the check is still the bonus's, the rest unexpected income,
        # never the whole row the bonus's
        real = fs.matched_owners

        def without_paychecks(*a, **k):
            return {i: o for i, o in real(*a, **k).items()
                    if o[0] != "paychecks"}
        with mock.patch.object(fs, "matched_owners", without_paychecks):
            parts = self._night_then_landing(QUARTER_CHECK)
        self.assertEqual(parts["bonus"]["actual"], 3450.0)
        self.assertEqual(parts["paychecks"]["actual"], self.CHECK)


class NeverABonus(_Base):
    def test_a_raise_inside_the_check_is_never_a_bonus(self):
        # a third more from January on, the series still at the old check
        self.monthly(28, amount=lambda d: 4400.0 if d >= D(2026, 1, 1)
                     else self.CHECK)
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_a_raises_first_check_a_quarter_after_two_bonuses_is_pay(
            self):
        # bonuses in the November and February checks, then a third more
        # from the May check on: May's check is pay, since June's stayed
        # up with it
        q = {D(2025, 11, 28), D(2026, 2, 28)}
        self.monthly(28, amount=lambda d: 4400.0 if d >= D(2026, 5, 1)
                     else QUARTER_CHECK if d in q else self.CHECK)
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_a_raises_second_check_a_quarter_after_two_bonuses_is_pay(
            self):
        # bonuses in the December and March checks, then a third more
        # from the May check on: June's check is pay, since May's was up
        # there before it
        q = {D(2025, 12, 28), D(2026, 3, 28)}
        self.monthly(28, amount=lambda d: 4400.0 if d >= D(2026, 5, 1)
                     else QUARTER_CHECK if d in q else self.CHECK)
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_a_catch_up_check_is_never_a_bonus(self):
        # bonuses in the December and March checks; May's check did not
        # come and June's was two checks
        q = {D(2025, 12, 28), D(2026, 3, 28)}
        self.monthly(28, skip={D(2026, 5, 28)},
                     amount=lambda d: 2 * self.CHECK if d == D(2026, 6, 28)
                     else QUARTER_CHECK if d in q else self.CHECK)
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_a_final_payout_teaches_no_bonus(self):
        # bonuses in the November and February checks; the May check
        # carried a payout and no check came in June: the job ended
        q = {D(2025, 11, 28), D(2026, 2, 28)}
        self.monthly(28, skip={D(2026, 6, 28)},
                     amount=lambda d: 8650.0 if d == D(2026, 5, 28)
                     else QUARTER_CHECK if d in q else self.CHECK)
        self.assertIsNone(self.rule())

    def test_a_stopped_series_teaches_no_bonus(self):
        days = _months(28)
        q = _quarters(days, last=1)
        self.monthly(28, amount=lambda d: QUARTER_CHECK if d in q
                     else self.CHECK)
        claimants = budget._income_claimants(self.conn, [])
        forecast.forget_learned()
        self.assertIsNotNone(forecast.quarterly_bonus(
            self.conn, "chk", TODAY, claimants))
        forecast.forget_learned()
        self.assertIsNone(forecast.quarterly_bonus(
            self.conn, "chk", TODAY, claimants,
            stopped=frozenset({PAYER})))

    def test_a_check_split_in_two_deposits_is_never_a_bonus(self):
        d = D(2025, 6, 6)
        while d < TODAY:
            _dep(self.conn, d, 1300.0)
            _dep(self.conn, d, 300.0)
            d += dt.timedelta(days=14)
        add_bill(self.conn, PAYER, 1600.0, frequency="WEEKLY", interval=2,
                 next_due=d, income=True,
                 last_seen=d - dt.timedelta(days=14))
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_a_varying_check_with_three_strong_months_is_never_a_bonus(
            self):
        # a monthly check that moves with the month (commission, hours):
        # its ordinary months alone spread a tenth and more around their
        # middle, and three of its strong months fall a quarter apart.
        # A check that varies this much has no size of its own for a
        # bonus to sit on top of
        days = _months(28)
        q = _quarters(days, last=3)
        swing = [3300.0, 3600.0, 2950.0, 3500.0, 3050.0, 3550.0]
        self.monthly(28, amount=lambda d: 4900.0 if d in q
                     else swing[days.index(d) % len(swing)])
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_quarter_end_overtime_is_never_a_bonus(self):
        # weekly hours, and weeks of overtime around every quarter-end
        d = D(2025, 6, 6)
        k = 0
        while d < TODAY:
            busy = (d.month in (3, 6, 9, 12) and d.day >= 10) or (
                d.month in (1, 4, 7, 10) and d.day <= 15)
            amt = 900.0 + (40.0 if k % 2 else -30.0)
            if busy:
                amt += 250.0 + 40.0 * (k % 3)
            add_txn(self.conn, d, -amt, PAY, account="chk",
                    primary="INCOME", detailed="INCOME_WAGES")
            d += dt.timedelta(days=7)
            k += 1
        add_bill(self.conn, PAYER, 900.0, frequency="WEEKLY", interval=1,
                 next_due=d, income=True,
                 last_seen=d - dt.timedelta(days=7))
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])


class TheNextCheckOfAVaryingSeries(_Base):
    def test_a_strong_latest_check_still_sizes_the_next_at_the_ordinary(
            self):
        # a biweekly check that moves with the hours, its latest a strong
        # one: the check still due this month is expected at the ordinary
        # size, never at the strong one, even though a check that varies
        # this much carries no bonus a quarter could repeat
        swing = [1700.0, 2000.0, 2300.0]
        d = D(2026, 7, 10)
        days = []
        while d > D(2025, 7, 1):
            days.append(d)
            d -= dt.timedelta(days=14)
        days.reverse()
        # ... 1700, 2000, 2300, then the strong 3500
        first = len(days) - 4
        for k, day in enumerate(days[:-1]):
            _dep(self.conn, day, swing[(k - first) % 3])
        _dep(self.conn, days[-1], 3500.0)
        add_bill(self.conn, PAYER, 2000.0, frequency="WEEKLY", interval=2,
                 next_due=D(2026, 7, 24), income=True, last_seen=days[-1])
        self.assertAlmostEqual(budget.expected_income_remaining(
            self.conn, budget.load_config(self.conn), TODAY), 2000.0,
            places=2)
        # and the check itself is still never a bonus to walk
        self.assertIsNone(self.rule())


if __name__ == "__main__":
    unittest.main()
