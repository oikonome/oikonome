"""An investment account the household holds but whose feed sends no
ledger rows is in every month of the net-worth trend, not only the last.

What breaks if these fail: a typed-in 401k or a holdings-only brokerage
counted $0 in every past month and its whole balance in the newest one,
so the chart jumped by it, the headline's change for the month read it
as gained, and every Over-time window reported it as growth that never
happened (specs/counted-figures.md, "An account with no ledger rows is in
every month of the trend")."""

import unittest

from oikonome.engine import reporting

from .test_reporting import (add_account, add_holding, add_item, add_raw_txn,
                             months_ago)
from .util import make_db


class AccountWithoutRows(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        add_item(self.conn, "brk-it", "Example Brokerage")
        add_account(self.conn, "brk", "Brokerage", "investment", "brokerage",
                    52000, item="brk-it")
        add_raw_txn(self.conn, months_ago(14), 4000, "BUY VTI", "brk",
                    {"units": 20, "ticker": "VTI", "unitprice": 200,
                     "type": "buy"})
        add_holding(self.conn, "brk", "VTI", 20, 2600, 52000)

    def tearDown(self):
        self.conn.close()

    def _nw(self):
        return reporting.compute_networth(self.conn)

    def _check(self):
        before = self._nw()
        add_item(self.conn, "plan-it", "Example Plan")
        add_account(self.conn, "plan", "401k", "investment", "401k",
                    185000, item="plan-it")
        return before, self._nw()

    def test_a_balance_only_account_is_flat_through_the_whole_series(self):
        before, after = self._check()
        self.assertEqual(len(after["trend"]), len(before["trend"]))
        for (m, a), (_m, b) in zip(after["trend"], before["trend"]):
            self.assertEqual(round(a - b, 2), 185000.0, m)
        self.assertEqual(after["financial_month_change"],
                         before["financial_month_change"])
        for k in ("1y", "all"):
            self.assertEqual(after["trend_windows"][k]["gain"],
                             before["trend_windows"][k]["gain"], k)

    def test_a_holdings_only_account_is_in_every_month(self):
        add_holding(self.conn, "plan", "FXAIX", 1000, 185, 185000)
        before, after = self._check()
        for (m, a), (_m, b) in zip(after["trend"][:-1], before["trend"][:-1]):
            self.assertGreater(a - b, 0, m)
        self.assertEqual(round(after["trend"][-1][1] - before["trend"][-1][1],
                               2), 185000.0)
        self.assertEqual(after["financial_month_change"],
                         before["financial_month_change"])


if __name__ == "__main__":
    unittest.main()
