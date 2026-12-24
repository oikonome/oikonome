"""The recent window's everyday spending is the part of each charge the
verdict counts (todayview.recent_variable): a charge split between an
envelope and everyday spending counts with its everyday part, a purchase
past an envelope's cap with the part past it, and one an envelope took
whole not at all. The Today page's figure and list, the mail's subject and
both its renders say the same. Figures and names are invented."""

import datetime as dt
import unittest

from oikonome.engine import splits
from oikonome.web import report, todayview

from .util import TODAY, add_bill, add_txn, make_db, write_config

YESTERDAY = TODAY - dt.timedelta(days=1)


class RecentEverydaySpending(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, food_monthly=600, other_monthly=600)
        add_txn(self.conn, TODAY - dt.timedelta(days=150), 20.0,
                "PINE OUTFITTERS")
        add_bill(self.conn, "Fun money", 100.0, bill_type="envelope",
                 category="ENTERTAINMENT", match_category=True)

    def figures(self):
        st = report.gather(self.conn, TODAY)
        day = todayview.build_context(st)["day"]
        subject, plain, html = report.build(st)
        return st, day, subject, plain, html

    def assert_everywhere(self, dollars, rows):
        st, day, subject, plain, html = self.figures()
        self.assertEqual(day["recent_var_total"], dollars)
        self.assertIn(f"${dollars:,.0f} since yesterday", subject)
        self.assertIn(f"Recent transactions (${dollars:,.0f} variable)",
                      plain)
        self.assertEqual([(r["txn_id"], r["payee"], r["amount"])
                          for r in day["recent_var"]], rows)
        # the verdict's own figure: nothing else was spent this month
        self.assertAlmostEqual(st["variable_actual"], dollars, places=2)
        for _t, payee, _a in rows:
            self.assertIn(payee, html)

    def test_a_split_charge_counts_with_its_everyday_part(self):
        add_txn(self.conn, YESTERDAY, 210.0, "BRAMBLE MARKET", txn_id="s1")
        splits.set_split(self.conn, "s1", [
            {"category": "FOOD_AND_DRINK", "amount": 140.0},
            {"category": "ENTERTAINMENT", "amount": 70.0}])
        self.assert_everywhere(140.0, [("s1", "BRAMBLE MARKET", 140.0)])

    def test_a_purchase_past_the_cap_counts_with_the_part_past_it(self):
        add_txn(self.conn, YESTERDAY, 130.0, "RIVERBEND ARCADE", txn_id="o1",
                primary="ENTERTAINMENT")
        self.assert_everywhere(30.0, [("o1", "RIVERBEND ARCADE", 30.0)])

    def test_one_the_envelope_took_whole_is_not_everyday_spending(self):
        add_txn(self.conn, YESTERDAY, 60.0, "RIVERBEND ARCADE", txn_id="w1",
                primary="ENTERTAINMENT")
        self.assert_everywhere(0.0, [])

    def test_the_part_past_the_cap_of_a_split_charge(self):
        add_txn(self.conn, YESTERDAY, 260.0, "BRAMBLE MARKET", txn_id="b1")
        splits.set_split(self.conn, "b1", [
            {"category": "FOOD_AND_DRINK", "amount": 115.0},
            {"category": "ENTERTAINMENT", "amount": 145.0}])
        self.assert_everywhere(160.0, [("b1", "BRAMBLE MARKET", 115.0),
                                       ("b1", "BRAMBLE MARKET", 45.0)])


if __name__ == "__main__":
    unittest.main()
