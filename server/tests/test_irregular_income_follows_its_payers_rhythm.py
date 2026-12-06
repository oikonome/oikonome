"""Irregular income follows each payer's own rhythm (specs/today-figures.md,
"Irregular income counts a slow month", "The payer's own rhythm"): a payer
counts while the days since its latest deposit are within its reach — its
longest gap over the 16 weeks, at least twice its median gap, at most 28
days (forecast.irregular_reach) — so one skipped payout never silences it,
and a payer silent past its own rhythm stops. A salaried household's
forecast does not move. Figures and names are invented."""

import datetime as dt
import json
import unittest
from unittest import mock

from oikonome.engine import forecast

from .test_irregular_income_counts_a_slow_month import (LABEL, MONDAYS,
                                                         THURSDAYS, _Base,
                                                         _pay)
from .forecast_bench import metrics
from .util import TODAY, add_bill, add_txn, write_config

D = dt.date
# the Fridays of the 16 weeks to yesterday (07/14/26)
FRIDAYS = [D(2026, 7, 10) - dt.timedelta(days=7 * i) for i in range(16)]


class TheReach(unittest.TestCase):
    def test_weekly_reaches_two_weeks(self):
        self.assertEqual(forecast.irregular_reach(FRIDAYS), 14)

    def test_a_dry_spell_widens_it(self):
        days = FRIDAYS[:5] + FRIDAYS[8:]
        self.assertEqual(forecast.irregular_reach(days), 28)

    def test_twice_a_week_reaches_about_a_week(self):
        days = sorted(MONDAYS + THURSDAYS)
        # gaps of 3 and 4 days: the longest is 4, twice the median 8
        self.assertEqual(forecast.irregular_reach(days), 8)

    def test_it_never_reaches_past_four_weeks(self):
        days = [D(2026, 3, 2) + dt.timedelta(days=40 * k) for k in range(3)]
        self.assertEqual(forecast.irregular_reach(days),
                         forecast.IRREGULAR_REACH_CAP)


class ThePayersRhythm(_Base):
    def test_a_weekly_payer_that_skipped_a_week_still_counts(self):
        # every Friday but the last (07/10): twelve days of quiet
        for k, d in enumerate(FRIDAYS[1:]):
            _pay(self.conn, d, 300.0 if k % 2 else 420.0,
                 "WILLOWMERE COURIER PAYOUT")
        f = self.build()
        self.assertIsNotNone(f["irregular_income"])
        walked = self.walked(f)
        self.assertTrue(walked)
        # an estimate: the firm walk leaves it out
        usual = f["pace_usual"]
        firm = metrics.firm_series(f, usual, TODAY)
        self.assertEqual(round(usual["series"][-1][1] - firm[-1][1], 2),
                         round(sum(a for _d, a in walked), 2))

    def test_a_payer_silent_past_its_own_rhythm_stops(self):
        # twice a week until Monday 07/06: nine days of quiet is more than
        # it ever went without paying
        for k, d in enumerate(sorted(MONDAYS[1:] + THURSDAYS[1:])):
            _pay(self.conn, d, 140.0 if k % 2 else 210.0,
                 "WILLOWMERE COURIER PAYOUT")
        f = self.build()
        self.assertIsNone(f["irregular_income"])
        self.assertEqual(self.walked(f), [])

    def test_a_payer_that_went_this_quiet_before_is_not_dropped_yet(self):
        # weekly, with three dry weeks in May, and quiet again since 06/26
        days = FRIDAYS[2:5] + FRIDAYS[8:]
        for k, d in enumerate(days):
            _pay(self.conn, d, 300.0 if k % 2 else 420.0,
                 "WILLOWMERE COURIER PAYOUT")
        self.assertEqual(forecast.irregular_reach(days), 28)
        self.assertIsNotNone(self.build()["irregular_income"])


class ASalariedHousehold(_Base):
    def setUp(self):
        super().setUp()
        write_config(self.conn, food_monthly=600, other_monthly=300)
        for k in range(13):
            y, m = (2025 + (6 + k) // 12, (6 + k) % 12 + 1)
            d = D(y, m, 28)
            if d < TODAY:
                add_txn(self.conn, d, -3300.0, "ACME PAYROLL DIRECT DEP",
                        account="chk", primary="INCOME",
                        detailed="INCOME_WAGES")
        add_bill(self.conn, "Acme Payroll", 3300.0,
                 next_due=D(2026, 7, 28), income=True,
                 last_seen=D(2026, 6, 28))
        add_bill(self.conn, "RIVERBEND POWER", 85.0, next_due=D(2026, 7, 21),
                 last_seen=D(2026, 6, 21))

    def test_its_forecast_does_not_move(self):
        def payload():
            forecast.forget_learned()
            self.conn._memo = None
            return json.dumps(forecast.build(self.conn, today=TODAY,
                                             days=60),
                              default=str, sort_keys=True)
        now = payload()
        # baseline: a fixed ten-day reach
        with mock.patch.object(forecast, "irregular_reach",
                               lambda days: 10):
            fixed = payload()
        self.assertEqual(now, fixed)
        self.assertNotIn(LABEL, now)


if __name__ == "__main__":
    unittest.main()
