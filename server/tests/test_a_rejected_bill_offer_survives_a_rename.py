"""A bill offer the household turned down stays turned down after the bill
it is about is renamed.

A rename is a display change: the bill keeps its merchant, its charges and
its history. An offer's id is worked out from the bill's name, so a
renamed bill would otherwise read as a new question and the nightly pass
would ask it again — a fee the household said does not ride with the bill,
or a cadence they said is wrong, back on the Bills page the morning after
they renamed it."""

import datetime as dt
import unittest

from oikonome.engine import bills

from .util import TODAY, add_bill, add_txn, make_db, write_config


def _months_back(n: int, day: int) -> dt.date:
    y, m = TODAY.year, TODAY.month - n
    while m <= 0:
        y, m = y - 1, m + 12
    return dt.date(y, m, day)


class ARejectedOfferSurvivesARename(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _pending(self, kind):
        return self.conn.execute(
            "SELECT * FROM bill_proposals WHERE kind=%s AND status='pending'",
            (kind,)).fetchall()

    def test_a_rejected_fee_is_not_offered_again_after_the_bill_is_renamed(self):
        # a $60 internet bill on the 5th, and a small payment-processor
        # fee riding beside it every month
        for n in (5, 4, 3, 2, 1, 0):
            day = _months_back(n, 5)
            add_txn(self.conn, day, 60.00, "LAKESIDE FIBER")
            add_txn(self.conn, day, 2.95, "PAYSTREAM CONVENIENCE FEE")
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(-1, 5), merchant="Lakeside Fiber")
        bills.run(self.conn, TODAY)
        offers = self._pending("attach")
        self.assertEqual(len(offers), 1, offers)
        bills.apply_proposal(self.conn, offers[0]["id"], "reject")

        self.assertEqual(bills.rename_bill(
            self.conn, "Lakeside Fiber", "Lakeside Fiber Internet"), 1)
        bills.run(self.conn, TODAY)
        self.assertEqual(self._pending("attach"), [])

    def test_a_rejected_cadence_is_not_offered_again_after_the_bill_is_renamed(self):
        # stored monthly, but the store has charged every two weeks lately
        for d in (2, 16, 30, 44, 58, 72):
            add_txn(self.conn, TODAY - dt.timedelta(days=d), 60.00,
                    "LAKESIDE FIBER")
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=TODAY + dt.timedelta(days=20),
                 merchant="Lakeside Fiber")
        bills.run(self.conn, TODAY)
        offers = self._pending("frequency_change")
        self.assertEqual(len(offers), 1, offers)
        bills.apply_proposal(self.conn, offers[0]["id"], "reject")

        self.assertEqual(bills.rename_bill(
            self.conn, "Lakeside Fiber", "Home Internet"), 1)
        bills.run(self.conn, TODAY)
        self.assertEqual(self._pending("frequency_change"), [])

    def test_rejecting_twice_a_month_does_not_turn_down_once_a_month(self):
        # both are stored as monthly: a bill kept every two weeks whose
        # move to twice a month was turned down may still be offered once
        # a month when the store starts charging monthly
        for n in (5, 4, 3, 2, 1, 0):
            add_txn(self.conn, _months_back(n, 5), 60.00, "LAKESIDE FIBER")
        add_bill(self.conn, "Lakeside Fiber", 60.00, frequency="WEEKLY",
                 interval=2, next_due=TODAY + dt.timedelta(days=4),
                 merchant="Lakeside Fiber")
        bills._insert_proposal(
            self.conn, pid="prop:twice-a-month", kind="frequency_change",
            payee="Lakeside Fiber", amount=60.00, frequency="MONTHLY",
            interval=1, evidence={"old_cycle_days": 14, "cycle_days": 15},
            status="rejected")
        bills.run(self.conn, TODAY)
        offers = self._pending("frequency_change")
        self.assertEqual(len(offers), 1, offers)
        self.assertEqual(offers[0]["frequency"], "MONTHLY")


if __name__ == "__main__":
    unittest.main()
