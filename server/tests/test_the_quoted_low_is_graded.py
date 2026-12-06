"""The low the page quoted is graded too (specs/forecast-grading.md, "The
low the page quoted is graded too"): each kept night's cautious low
(`firm_min`) is compared with the lowest balance that really arrived over
the same 60 days; a night kept before the quoted low was, or a window with
a night missing, is skipped, never guessed. Figures are invented."""

import datetime as dt
import json
import math
import unittest

from oikonome.engine import forecast, forecast_score as fs
from oikonome.web import todayview

from .util import TODAY, make_db, write_config

D = dt.date
H = fs.HORIZONS
W = forecast.HORIZON_DAYS


def _night(d, start, *, quoted=None, fresh=True, checking="chk",
           restored=False):
    usual = {"at": [round(start * 100)] * len(H), "min": 0,
             "min_day": None, "neg_day": None}
    if quoted is not None:
        usual.update(firm_min=round(quoted * 100), firm_min_day=10,
                     firm_neg_day=None)
    return {"as_of": d, "model": forecast.FORECAST_MODEL,
            "checking_id": checking, "start_checking": start,
            "fresh": fresh, "restored": restored,
            "walks": {"usual": usual}}


def _nights(first, days, balance, quoted=None):
    """`days` consecutive nights from `first`; balance(k) the starting
    balance of night k, quoted(k) the low it quoted (None: kept before
    the quoted low was)."""
    return [_night(first + dt.timedelta(days=k), balance(k),
                   quoted=None if quoted is None else quoted(k))
            for k in range(days)]


class GradedLows(unittest.TestCase):
    def test_each_closed_window_is_graded_against_the_real_low(self):
        first = TODAY - dt.timedelta(days=W + 5)
        # the balance dips to 1,200 on night 30 and is 2,000 otherwise;
        # every night quoted a low of 1,000
        ns = _nights(first, W + 5,
                     lambda k: 1200.0 if k == 30 else 2000.0,
                     lambda k: 1000.0)
        lows, skips = fs.graded_lows(ns, TODAY)
        # windows that closed by yesterday: nights 0..4 (night k's window
        # ends on night k + 60, the last kept is night 64)
        self.assertEqual([x.as_of for x in lows],
                         [first + dt.timedelta(days=k) for k in range(5)])
        for x in lows:
            self.assertEqual(x.quoted, 1000.0)
            self.assertEqual(x.actual, 1200.0)
            self.assertEqual(x.actual_day, first + dt.timedelta(days=30))
            self.assertEqual(x.error, 200.0)
        self.assertEqual(skips["offline"], 0)

    def test_a_night_kept_before_the_quoted_low_is_skipped(self):
        first = TODAY - dt.timedelta(days=W + 5)
        ns = _nights(first, W + 5, lambda k: 2000.0,
                     lambda k: None if k < 3 else 1500.0)
        lows, skips = fs.graded_lows(ns, TODAY)
        self.assertEqual(len(lows), 2)
        self.assertEqual(skips["before"], 3)

    def test_a_window_with_a_night_missing_is_not_guessed(self):
        first = TODAY - dt.timedelta(days=W + 5)
        ns = _nights(first, W + 5, lambda k: 2000.0, lambda k: 1500.0)
        del ns[40]
        lows, skips = fs.graded_lows(ns, TODAY)
        self.assertEqual(lows, [])
        self.assertEqual(skips["offline"], 5)

    def test_a_stale_night_inside_the_window_skips_it(self):
        first = TODAY - dt.timedelta(days=W + 5)
        ns = _nights(first, W + 5, lambda k: 2000.0, lambda k: 1500.0)
        ns[2]["fresh"] = False
        lows, skips = fs.graded_lows(ns, TODAY)
        # night 2 itself and every window holding it (nights 0..2)
        self.assertEqual([x.as_of for x in lows],
                         [first + dt.timedelta(days=k) for k in (3, 4)])
        self.assertEqual(skips["stale"], 3)

    def test_another_account_or_a_restore_in_the_window_skips_it(self):
        first = TODAY - dt.timedelta(days=W + 2)
        ns = _nights(first, W + 2, lambda k: 2000.0, lambda k: 1500.0)
        # night 61 falls in night 1's window, not night 0's
        ns[W + 1]["checking_id"] = "chk2"
        lows, skips = fs.graded_lows(ns, TODAY)
        self.assertEqual([x.as_of for x in lows], [first])
        self.assertEqual(skips["account_changed"], 1)
        ns[W + 1]["checking_id"] = "chk"
        ns[W + 1]["restored"] = True
        lows, skips = fs.graded_lows(ns, TODAY)
        self.assertEqual(len(lows), 1)
        self.assertEqual(skips["restore"], 1)

    def test_a_malformed_quoted_low_is_no_quoted_low(self):
        first = TODAY - dt.timedelta(days=W + 2)
        ns = _nights(first, W + 2, lambda k: 2000.0, lambda k: 1500.0)
        ns[0]["walks"]["usual"]["firm_min"] = "x"
        ns[1]["walks"] = []
        lows, skips = fs.graded_lows(ns, TODAY)
        self.assertEqual(lows, [])
        self.assertEqual(skips["before"], 2)


class SummariseLows(unittest.TestCase):
    def _lows(self, errors, first=TODAY - dt.timedelta(days=W + 80)):
        return [fs.LowPair(first + dt.timedelta(days=k),
                           first + dt.timedelta(days=k + W), 1000.0,
                           1000.0 + e, e, first + dt.timedelta(days=k + 10),
                           first + dt.timedelta(days=k + 12),
                           forecast.FORECAST_MODEL)
                for k, e in enumerate(errors)]

    def test_the_figures_in_the_gradings_own_shape(self):
        errs = [40.0 + 10 * (k % 5) for k in range(60)] + [-90.0] * 15
        out = fs.summarise_lows(self._lows(errs), TODAY)
        self.assertEqual(out["n"], 75)
        self.assertEqual(out["span_days"], 74)
        self.assertEqual(out["independent"], round((74 + W) / W, 1))
        # |miss| 80th percentile 80 → $80; median 70 → $70
        self.assertEqual(out["within"], 80.0)
        self.assertEqual(out["typical"], 70.0)
        self.assertEqual(out["held"], round(60 / 75, 3))
        self.assertEqual(out["bias"], 50.0)

    def test_a_gap_in_the_nights_still_counts_the_period_from_today(self):
        # 200 nights with one missing 40 days ago: every window holding
        # it is skipped, so the windows graded closed 6 to 13 weeks ago,
        # and the period said is counted back from today, not the
        # spread between the oldest and the newest window
        first = TODAY - dt.timedelta(days=200)
        gap = TODAY - dt.timedelta(days=40)
        ns = [n for n in _nights(first, 200, lambda k: 2000.0,
                                 lambda k: 1850.0)
              if n["as_of"] != gap]
        out = fs.summarise_lows(*fs.graded_lows(ns, TODAY)[:1], TODAY)
        self.assertIsNotNone(out["typical"])
        self.assertLess(math.ceil((out["span_days"] + 1) / 7), 13)
        self.assertEqual(out["age_days"], 89)
        sc = {"first_night": first.isoformat(), "low": out}
        self.assertTrue(todayview.score_sentences(sc, TODAY)[
            "low_text"].startswith("Over your last 13 weeks, "))

    def test_too_few_windows_give_no_figures(self):
        out = fs.summarise_lows(self._lows([50.0] * 10), TODAY)
        self.assertEqual(out["n"], 10)
        for k in ("within", "typical", "held", "bias"):
            self.assertIsNone(out[k])

    def test_only_windows_that_closed_lately_count(self):
        old = self._lows([50.0] * 40,
                         first=TODAY - dt.timedelta(days=W + 200))
        self.assertEqual(fs.summarise_lows(old, TODAY)["n"], 0)


class StoredAndServed(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, food_monthly=0, other_monthly=0)

    def tearDown(self):
        self.conn.close()

    def _plant(self, days, quoted):
        first = TODAY - dt.timedelta(days=days)
        for k in range(days):
            n = _night(first + dt.timedelta(days=k),
                       1500.0 if k % 20 == 7 else 2500.0,
                       quoted=quoted(k))
            self.conn.execute(
                "INSERT INTO forecast_nights (as_of, model, checking_id, "
                "start_checking, fresh, walks, pace) VALUES "
                "(%s, %s, 'chk', %s, true, %s::jsonb, '{}')",
                (n["as_of"], n["model"], n["start_checking"],
                 json.dumps(n["walks"])))

    def test_the_score_and_the_panel_carry_the_low_grade(self):
        self._plant(W + 100, lambda k: 1400.0)
        forecast.forget_learned()
        sc = fs.compute_score(self.conn, TODAY)
        low = sc["low"]
        # the windows that closed in the last 90 days
        self.assertEqual(low["n"], 89)
        self.assertEqual(low["held"], 1.0)
        self.assertEqual(low["bias"], 100.0)
        panel = fs.panel(self.conn, TODAY)
        self.assertEqual(panel["low"], {k: low[k] for k in (
            "n", "span_days", "independent", "within", "typical", "held",
            "bias")})

    def test_nights_before_the_quoted_low_give_no_grade(self):
        self._plant(W + 100, lambda k: None)
        forecast.forget_learned()
        low = fs.compute_score(self.conn, TODAY)["low"]
        self.assertEqual(low["n"], 0)
        # every window that has closed
        self.assertEqual(low["skips"]["before"], 100)
        self.assertIsNone(low["within"])


if __name__ == "__main__":
    unittest.main()
