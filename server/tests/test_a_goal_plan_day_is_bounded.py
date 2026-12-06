"""A savings goal's stored plan day is held to a span the pace can replay.

A dated goal's on-pace verdict replays its plan day by day from the plan's
day to today, on every Today load and every email build. The nightly only
ever draws a plan from tonight or a few weeks back, but a restored record
could carry any day: year 1 is about 740 thousand steps per goal, every
read, for good, because the nightly keeps a plan made for the goal's terms.
The restore cleaner drops a plan whose day or saved amount the pace cannot
use (the nightly starts a fresh one), and the reader treats one stored
before that rule as no plan.
"""

import datetime as dt
import time
import unittest

from oikonome.engine import savings
from oikonome.sync import restore

from .test_a_restore_replaces_household_named_maps_whole import _settings_zip
from .util import make_db, write_config

TODAY = dt.date.today()
GOAL = {"name": "Canoe", "target": 1200.0,
        "target_date": (TODAY + dt.timedelta(days=200)).isoformat()}


def _plan(day: str, saved=0.0) -> dict:
    return {"day": day, "saved": saved, "for": savings._plan_terms(GOAL)}


class APlanDayIsBounded(unittest.TestCase):
    def test_the_restore_drops_a_plan_the_pace_cannot_replay(self):
        good = (TODAY - dt.timedelta(days=30)).isoformat()
        state = {
            "ancient": {"milestone": 0, "plan": _plan("0001-01-01")},
            "unreadable": {"milestone": 0, "plan": _plan("not a day")},
            "infinite": {"milestone": 0, "plan": _plan(good, float("inf"))},
            "words": {"milestone": 0, "plan": _plan(good, "lots")},
            "fine": {"milestone": 10, "plan": _plan(good, 40.0)},
        }
        cfg = {"savings_goal_state": state}
        restore.clean_config_shapes(cfg)
        got = cfg["savings_goal_state"]
        for name in ("ancient", "unreadable", "infinite", "words"):
            self.assertIsNone(got[name].get("plan"), name)
            self.assertEqual(got[name]["milestone"], 0)
        self.assertEqual(got["fine"]["plan"], _plan(good, 40.0))

    def test_a_real_restore_lands_the_goal_without_the_ancient_plan(self):
        from oikonome.engine import budget
        good = (TODAY - dt.timedelta(days=30)).isoformat()
        conn = make_db()
        try:
            write_config(conn)
            restore.restore_zip(conn, _settings_zip({
                "savings_goals": [GOAL],
                "savings_goal_state": {
                    "Canoe": {"milestone": 20, "plan": _plan("0001-01-01")},
                    "Kayak": {"milestone": 0, "plan": _plan(good, 40.0)}}}))
            state = budget.load_config(conn).get("savings_goal_state") or {}
        finally:
            conn.close()
        self.assertEqual(state["Canoe"], {"milestone": 20})
        self.assertEqual(state["Kayak"]["plan"], _plan(good, 40.0))

    def test_the_reader_does_not_replay_an_ancient_plan(self):
        conn = make_db()
        try:
            write_config(conn)
            t0 = time.perf_counter()
            out = savings._schedule_on_pace(conn, {}, GOAL,
                                            _plan("0001-01-01"), TODAY)
            spent = time.perf_counter() - t0
        finally:
            conn.close()
        self.assertLess(spent, 0.05)
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()
