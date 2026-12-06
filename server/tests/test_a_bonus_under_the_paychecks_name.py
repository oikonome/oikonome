"""A bonus under the paycheck's own name (specs/today-figures.md, "A
quarterly bonus counts at half, a few days late"): a deposit from the
paycheck's payer that is not one of its regular checks and is clearly not
check-sized, three of them about a quarter apart, is walked like any
bonus — half its usual size, five days late, never in the firm walk — and
the regular checks are never mistaken for it, nor for it landing. A check
moved off its payday, a raise, and a biweekly payer's third check in a
month are never a bonus. Figures and names are invented."""

import datetime as dt
import unittest

from oikonome.engine import budget, forecast

from .forecast_bench import metrics
from .util import TODAY, add_bill, add_txn, make_db, write_config

D = dt.date
PAY = "HOLLOWAY WORKS PAYROLL"
PAYER = "Holloway Works Payroll"
LABEL = f"{PAYER}{forecast.BONUS_SUFFIX}"


def _dep(conn, day, amount, txn_id=None):
    add_txn(conn, day, -amount, PAY, account="chk", primary="INCOME",
            detailed="INCOME_WAGES", txn_id=txn_id)


def _months(day, upto=TODAY):
    """Each month's `day` over the year to `upto`."""
    out = []
    for k in range(13):
        y, m = (2025 + (6 + k) // 12, (6 + k) % 12 + 1)
        d = D(y, m, day)
        if d < upto:
            out.append(d)
    return out


class _Base(unittest.TestCase):
    CHECK = 3300.0

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=0, other_monthly=0)
        forecast.forget_learned()

    def tearDown(self):
        self.conn.close()

    def monthly(self, day, *, skip=(), amount=None):
        for d in _months(day):
            if d not in skip:
                _dep(self.conn, d, amount(d) if amount else self.CHECK)
        nxt = D(2026, 7, day) if D(2026, 7, day) >= TODAY else D(2026, 8, day)
        add_bill(self.conn, "Holloway Works Payroll", self.CHECK,
                 next_due=nxt, income=True,
                 last_seen=_months(day)[-1])

    def rule(self):
        forecast.forget_learned()
        return forecast.quarterly_bonus(
            self.conn, "chk", TODAY, budget._income_claimants(self.conn, []))

    def build(self):
        forecast.forget_learned()
        return forecast.build(self.conn, today=TODAY, days=60)

    def walked(self, f=None):
        f = f or self.build()
        return [(d, a) for d, a, p in f["events"] if p == LABEL]


class FromThePaychecksPayer(_Base):
    def test_it_is_walked_at_half_and_a_regular_check_is_not_it_landing(self):
        # paid on the 10th: the 07/10 check sits inside the 20 days before
        # the bonus's usual date, and is no sign of the bonus
        self.monthly(10)
        for d, a in zip([D(2025, 10, 20), D(2026, 1, 20), D(2026, 4, 21)],
                        [5200.0, 6000.0, 5600.0]):
            _dep(self.conn, d, a)
        # usual date: 04/21 + 92 (the median of 92 and 91 days, rounded)
        f = self.build()
        self.assertEqual(self.walked(f), [("2026-07-27", 2800.0)])
        rule = self.rule()
        self.assertEqual(rule["payer"], PAYER)
        self.assertEqual(rule["usual"], 5600.0)
        self.assertEqual(rule["checks"], [3300.0])
        # an estimate: the firm walk leaves it out
        usual = f["pace_usual"]
        firm = dict(metrics.firm_series(f, usual, TODAY))
        gap = {d: round(v - firm[d], 2) for d, v in usual["series"]}
        self.assertEqual(gap["2026-07-26"], 0.0)
        self.assertEqual(gap["2026-07-27"], 2800.0)

    def test_one_paid_on_the_payday_beside_the_check_is_told_apart(self):
        # the bank sends the bonus first each time: the check is still the
        # payday's, by its size
        for k, d in enumerate([D(2025, 11, 18), D(2026, 2, 18),
                               D(2026, 5, 18)]):
            _dep(self.conn, d, 5600.0, txn_id=f"a{k}")
        self.monthly(18)
        rule = self.rule()
        self.assertEqual(rule["usual"], 5600.0)
        self.assertEqual(rule["amount"], 2800.0)

    def test_a_check_sized_bonus_in_a_paid_period_counts(self):
        # the size of a check, but in a month whose check came on time
        self.monthly(28)
        for d in [D(2025, 11, 12), D(2026, 2, 11), D(2026, 5, 13)]:
            _dep(self.conn, d, self.CHECK)
        rule = self.rule()
        self.assertEqual(rule["usual"], self.CHECK)
        self.assertEqual(self.walked(), [("2026-08-17", 1650.0)])
        # ...and one landing today is it arriving, the check is not
        _dep(self.conn, TODAY, self.CHECK)
        self.assertEqual(self.walked(), [])

    def test_a_bonus_landing_just_before_a_payday_is_not_its_check(self):
        # paid on the 18th; July's check has not come, and the bonus lands
        # today, three days before that payday: it is the bonus, not the
        # check
        self.monthly(18, skip={D(2026, 7, 18)})
        for d, a in zip([D(2025, 10, 25), D(2026, 1, 25), D(2026, 4, 26)],
                        [5200.0, 6000.0, 5600.0]):
            _dep(self.conn, d, a)
        self.assertEqual(self.walked(), [("2026-08-01", 2800.0)])
        _dep(self.conn, TODAY, 5400.0)
        self.assertEqual(self.walked(), [])

    def test_a_raises_check_before_its_payday_is_not_the_bonus_landing(self):
        self.monthly(18, skip={D(2026, 7, 18)},
                     amount=lambda d: 4400.0 if d >= D(2025, 10, 1)
                     else self.CHECK)
        for d, a in zip([D(2025, 10, 25), D(2026, 1, 25), D(2026, 4, 26)],
                        [7200.0, 8000.0, 7600.0]):
            _dep(self.conn, d, a)
        _dep(self.conn, TODAY, 4400.0)
        self.assertEqual(self.walked(), [("2026-08-01", 3800.0)])

    def test_the_bonus_landing_still_stops_it(self):
        self.monthly(10)
        for d, a in zip([D(2025, 10, 20), D(2026, 1, 20), D(2026, 4, 21)],
                        [5200.0, 6000.0, 5600.0]):
            _dep(self.conn, d, a)
        _dep(self.conn, TODAY, 5800.0)
        self.assertEqual(self.walked(), [])


class TheDrill(_Base):
    def test_the_regular_check_stays_the_paychecks_in_the_drill(self):
        from oikonome.engine import forecast_score as fs
        # paid on the 20th; the bonus is expected 07/29, walked 08/03
        self.monthly(20)
        for d, a in zip([D(2025, 10, 27), D(2026, 1, 27), D(2026, 4, 28)],
                        [5200.0, 6000.0, 5600.0]):
            _dep(self.conn, d, a)
        self.conn.execute("UPDATE accounts SET updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.assertTrue(fs.record(self.conn, TODAY))
        later = TODAY + dt.timedelta(days=30)
        _dep(self.conn, D(2026, 7, 20), self.CHECK)
        self.conn.execute("UPDATE accounts SET balance_available = 8300, "
                          "balance_current = 8300, updated_at = now() "
                          "WHERE id = 'chk'")
        forecast.forget_learned()
        self.conn._memo = None
        self.assertTrue(fs.record(self.conn, later))
        out = fs.miss(self.conn, later, 30, later + dt.timedelta(days=1))
        self.assertIsNotNone(out)
        parts = {p["kind"]: p for p in out["parts"]}
        self.assertEqual(parts["bonus"]["predicted"], 2800.0)
        self.assertEqual(parts["bonus"]["actual"], 0.0)
        self.assertEqual(parts["paychecks"]["actual"], self.CHECK)
        self.assertEqual(round(sum(p["diff"] for p in out["parts"]) * 100),
                         round(out["error"] * 100))


class NeverACheck(_Base):
    def test_a_regular_check_moved_off_its_payday_is_never_a_bonus(self):
        # three times a quarter apart the check came eight days early
        moved = [D(2025, 11, 20), D(2026, 2, 20), D(2026, 5, 20)]
        self.monthly(28, skip={d.replace(day=28) for d in moved})
        for d in moved:
            _dep(self.conn, d, self.CHECK)
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_a_raise_is_never_a_bonus(self):
        # a third more from October, the series still at the old check,
        # and the new check moved off its payday three times
        moved = [D(2025, 10, 20), D(2026, 1, 20), D(2026, 4, 20)]
        self.monthly(28, skip={d.replace(day=28) for d in moved},
                     amount=lambda d: 4400.0 if d >= D(2025, 10, 1)
                     else self.CHECK)
        for d in moved:
            _dep(self.conn, d, 4400.0)
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])

    def test_a_biweekly_payers_third_check_is_never_a_bonus(self):
        first = D(2025, 6, 6)
        d = first
        while d < TODAY:
            _dep(self.conn, d, 1600.0)
            d += dt.timedelta(days=14)
        add_bill(self.conn, "Holloway Works Payroll", 1600.0,
                 frequency="WEEKLY", interval=2, next_due=d, income=True,
                 last_seen=d - dt.timedelta(days=14))
        # the months that held three checks are about half a year apart,
        # and every check is a scheduled payday's
        threes = {}
        x = first
        while x < TODAY:
            threes[(x.year, x.month)] = threes.get((x.year, x.month), 0) + 1
            x += dt.timedelta(days=14)
        self.assertTrue(any(n == 3 for n in threes.values()))
        self.assertIsNone(self.rule())
        self.assertEqual(self.walked(), [])


class _Counted(list):
    """The deposits, counting every full read of them."""
    reads = 0

    def __iter__(self):
        type(self).reads += 1
        return super().__iter__()


class ManyDeposits(_Base):
    def test_telling_checks_apart_reads_the_deposits_a_few_times(self):
        # a weekly series and a check-sized deposit from its payer every
        # day for a year: each day off the payday asks whether its payday
        # had its check, which must not re-read the whole ledger each time
        add_bill(self.conn, "Holloway Works Payroll", 300.0,
                 frequency="WEEKLY", next_due=D(2026, 7, 17), income=True,
                 last_seen=D(2026, 7, 10))
        claimants = budget._income_claimants(self.conn, [])
        since = TODAY - dt.timedelta(days=365)
        deps = _Counted(forecast._deposit({
            "id": f"d{k}", "date": since + dt.timedelta(days=k),
            "amount": -(300.0 + k % 5), "name": PAY, "merchant_name": None,
            "merchant_id": None, "payee": PAY}) for k in range(1, 365))
        _Counted.reads = 0
        extra, owners, _s = forecast._beyond_paycheck(
            deps, claimants, since, TODAY - dt.timedelta(days=1))
        self.assertEqual(len(owners), len(deps))
        self.assertLessEqual(_Counted.reads, 12)


if __name__ == "__main__":
    unittest.main()
