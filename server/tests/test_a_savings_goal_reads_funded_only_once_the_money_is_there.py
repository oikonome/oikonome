"""A savings goal reads 100% funded only when what is saved reaches the
target to the cent, and a milestone is crossed only when the money has
crossed it.

The percentage is a display of the money, so it never rounds UP into a
claim: a goal a few dollars short must not print "100% funded", send its
100% milestone mail, and then stay silent when it really gets there; the
same holds at 25, 50 and 75.
"""

import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import budget, savings

from .util import make_db, write_config


class FundedIsTheMoneyTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.today = dt.date(2026, 6, 15)

    def tearDown(self):
        self.conn.close()

    def _progress(self, target, saved):
        cfg = budget.load_config(self.conn)
        cfg["savings_goals"] = [
            {"name": "Boat", "target": target, "account_id": "chk"}]
        with mock.patch.object(savings, "matched_net", return_value=saved):
            return savings.progress(self.conn, cfg, self.today)[0], cfg

    def test_a_goal_short_of_its_target_never_reads_100(self):
        for target, saved in ((8_000, 7_997.0), (400_000, 399_820.0),
                              (8_000, 7_999.99)):
            p, _ = self._progress(target, saved)
            self.assertLess(p["pct"], 100, (target, saved))

    def test_a_goal_at_its_target_reads_100(self):
        p, _ = self._progress(8_000, 8_000.0)
        self.assertEqual(p["pct"], 100.0)
        p, _ = self._progress(8_000, 8_100.0)
        self.assertEqual(p["pct"], 100.0)

    def test_a_milestone_fires_only_once_the_money_crosses_it(self):
        # 24.96% is not a quarter, 99.96% is not funded
        for saved, want in ((1_996.8, 0), (7_996.8, 75), (8_000.0, 100)):
            cfg = budget.load_config(self.conn)
            cfg["savings_goals"] = [
                {"name": "Boat", "target": 8_000, "account_id": "chk"}]
            with mock.patch.object(savings, "matched_net",
                                   return_value=saved):
                msgs, state = savings.check_milestones(
                    self.conn, cfg, self.today)
            self.assertEqual(state["Boat"]["milestone"], want, saved)
            if want == 0:
                self.assertEqual(msgs, [])


if __name__ == "__main__":
    unittest.main()
