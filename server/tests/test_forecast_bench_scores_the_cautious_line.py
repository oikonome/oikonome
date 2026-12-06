"""The benchmark scores the cautious line too (specs/forecast-benchmark.md,
"The cautious line is scored too"): the path without the estimated income
(`firm`) is rebuilt from the reply (metrics.firm_series) and scored beside
the drawn line, so a rule change is judged on both. Figures and names are
invented."""

import datetime as dt
import unittest


from .forecast_bench import metrics
from .test_irregular_income_counts_a_slow_month import (MONDAYS, THURSDAYS,
                                                         _Base, _pay)
from .util import TODAY

D = dt.date
DAY0 = D(2026, 3, 2)
EST = "Irregular income (at its slow pace)"


class _World:
    """Just what metrics.sample reads: the true balance and the
    counterfactual, every day the same."""
    scale = 1000.0

    def __init__(self, truth):
        self.checking = truth

    def counterfactual(self, _day):
        return self.checking


def _reply(series_vals, events, estimated, firm_neg=None):
    days = [DAY0 + dt.timedelta(days=k) for k in range(len(series_vals))]
    series = [(d.isoformat(), v) for d, v in zip(days, series_vals)]
    walk = {"series": series, "negative_date": None,
            "firm": {"min": None, "negative_date": firm_neg}}
    return {"days": len(series_vals) - 1, "pace_usual": walk,
            "events": [(d.isoformat(), a, p) for d, a, p in events],
            "estimated": estimated}


class FirmSeries(unittest.TestCase):
    def test_the_line_less_each_estimate_from_its_day_on(self):
        fc = _reply([100.0] * 5,
                    [(DAY0 + dt.timedelta(days=2), 30.0, EST),
                     (DAY0 + dt.timedelta(days=3), 40.0, "Payroll"),
                     (DAY0 + dt.timedelta(days=4), -10.0, EST)],
                    [EST])
        got = metrics.firm_series(fc, fc["pace_usual"], DAY0)
        # money in only, and only what the engine calls an estimate
        self.assertEqual([v for _d, v in got],
                         [100.0, 100.0, 70.0, 70.0, 70.0])

    def test_a_walk_with_no_estimate_is_its_own_firm_path(self):
        fc = _reply([100.0, 90.0, 80.0], [], [])
        self.assertEqual(metrics.firm_series(fc, fc["pace_usual"], DAY0),
                         fc["pace_usual"]["series"])

    def test_sample_and_aggregate_score_the_firm_path(self):
        vals = [500.0 - 10 * k for k in range(61)]
        events = [(DAY0 + dt.timedelta(days=7 * k), 70.0, EST)
                  for k in range(1, 9)]
        # the drawn line holds the estimates; the truth is the firm path
        held = [sum(70.0 for d, _a, _p in events
                    if d <= DAY0 + dt.timedelta(days=k)) for k in range(61)]
        drawn = [v + h for v, h in zip(vals, held)]
        truth = {DAY0 + dt.timedelta(days=k): v for k, v in enumerate(vals)}
        fc = _reply(drawn, events, [EST])
        s = metrics.sample(_World(truth), fc, DAY0)
        self.assertIn("usual:firm", s["walks"])
        for h in metrics.HORIZONS:
            self.assertEqual(s["walks"]["usual:firm"][str(h)], 0.0)
            self.assertGreater(s["walks"]["usual"][str(h)], 0.0)
        self.assertEqual(s["firm_low_amt"], 0.0)
        self.assertEqual(s["firm_low_days"], 0)
        m = metrics.aggregate([s])["metrics"]
        self.assertEqual(m["firm_nmae_30"], 0.0)
        self.assertEqual(m["firm_bias_30"], 0.0)
        self.assertGreater(m["nmae_30"], 0.0)
        self.assertEqual(m["firm_low_amt"], 0.0)
        self.assertIn("firm_sf_recall", m)

    def test_the_firm_metrics_are_held_like_their_twins(self):
        self.assertGreater(metrics.worse_by("firm_nmae_30", 0.10, 0.20), 0)
        self.assertGreater(metrics.worse_by("firm_bias_30", 0.01, 0.10), 0)
        # a lean that grew while the error fell is not a regression
        got = metrics.compare({"firm_bias_30": 0.01, "firm_nmae_30": 0.30},
                              {"firm_bias_30": 0.05, "firm_nmae_30": 0.10})
        self.assertEqual(got["firm_bias_30"], 0.0)
        # the shortfall flags are reported, never held
        self.assertNotIn("firm_sf_recall", metrics.compare(
            {"firm_sf_recall": 1.0}, {"firm_sf_recall": 0.0}))


class TheRebuiltLowIsTheEngines(_Base):
    def test_the_rebuilt_firm_low_equals_the_engines(self):
        for k, d in enumerate(MONDAYS):
            _pay(self.conn, d, 250.0 if k % 2 else 350.0,
                 "PEBBLEBROOK DELIVERIES PAYOUT")
        for k, d in enumerate(THURSDAYS):
            _pay(self.conn, d, 100.0 if k % 2 else 200.0, "CORVID TUTORING")
        fc = self.build()
        self.assertTrue(fc["irregular_income"])
        for key in ("pace_usual", "pace_today", "pace_due", "pace_stmt"):
            w = fc[key]
            got = metrics.firm_series(fc, w, TODAY)
            self.assertNotEqual(got, w["series"])
            self.assertAlmostEqual(min(v for _d, v in got),
                                   w["firm"]["min"], delta=0.05)


if __name__ == "__main__":
    unittest.main()
