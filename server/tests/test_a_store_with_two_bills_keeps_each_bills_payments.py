"""When one store has two bills — one paid around the 5th, the other
around the 19th — each payment belongs to the bill whose due date it
pays, the same way the month's bill matching decides it. The nightly
pass must not read both bills' payments as one bill's: four charges two
weeks apart are two monthly bills, not one bill that moved to every two
weeks."""

import datetime as dt
import unittest

from oikonome.engine import bills

from .util import TODAY, add_bill, add_txn, make_db, write_config


def _months_back(n: int, day: int) -> dt.date:
    y, m = TODAY.year, TODAY.month - n
    while m <= 0:
        y, m = y - 1, m + 12
    return dt.date(y, m, day)


class AStoreWithTwoBills(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        # one internet provider, two monthly plans of about the same price
        for n in (4, 3, 2, 1):
            add_txn(self.conn, _months_back(n, 5), 60.00, "LAKESIDE FIBER")
            add_txn(self.conn, _months_back(n, 19), 58.00, "LAKESIDE FIBER")
        add_txn(self.conn, _months_back(0, 5), 60.00, "LAKESIDE FIBER")

    def tearDown(self):
        self.conn.close()

    def _pending(self, kind):
        return self.conn.execute(
            "SELECT * FROM bill_proposals WHERE kind=%s AND status='pending'",
            (kind,)).fetchall()

    def test_the_sibling_bills_payments_are_not_this_bills_cadence(self):
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(-1, 5), merchant="Lakeside Fiber")
        add_bill(self.conn, "Lakeside Fiber Phone", 58.00,
                 next_due=_months_back(0, 19), merchant="Lakeside Fiber")
        bills.run(self.conn, TODAY)
        self.assertEqual(self._pending("frequency_change"), [])
        self.assertEqual(self._pending("type_change"), [])

    def test_a_lone_bill_on_the_same_charges_is_still_offered_a_cadence(self):
        # the control: with no second bill to own the 19th's charges, they
        # are this bill's, and its cadence really is in question
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(-1, 5), merchant="Lakeside Fiber")
        bills.run(self.conn, TODAY)
        self.assertEqual(len(self._pending("frequency_change")), 1)

    def test_a_payment_only_one_bill_accepts_stays_that_bills(self):
        # the sibling may take only a payment its own rule accepts: one the
        # month's matching would hand it, but the nightly's rule for it
        # turns down, stays with the one bill that does accept it
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(-1, 5), merchant="Lakeside Fiber")
        add_bill(self.conn, "Lakeside Fiber Phone", 58.00,
                 next_due=_months_back(0, 19), merchant="Lakeside Fiber")
        rows = bills._ledger_rows(self.conn, TODAY)
        only_a = next(r for r in rows if r["date"] == _months_back(1, 19))
        all_bills = self.conn.execute(
            "SELECT *, false AS budget_disabled FROM bills").fetchall()
        claims = bills._sibling_claims(self.conn, all_bills, {
            "Lakeside Fiber": rows,
            "Lakeside Fiber Phone": [r for r in rows if r is not only_a]},
            TODAY)
        self.assertNotEqual(claims.get(id(only_a)), "Lakeside Fiber Phone")

    def test_an_envelope_on_a_shared_store_keeps_its_charges(self):
        # a pool on the same store is not one of the occurrence bills: the
        # payments they divide between them still fill it
        add_bill(self.conn, "Lakeside Fiber", 60.00,
                 next_due=_months_back(-1, 5), merchant="Lakeside Fiber")
        add_bill(self.conn, "Lakeside Fiber Phone", 58.00,
                 next_due=_months_back(0, 19), merchant="Lakeside Fiber")
        add_bill(self.conn, "Lakeside Fiber Pool", 50.00,
                 bill_type="envelope", merchant="Lakeside Fiber")
        bills.run(self.conn, TODAY)
        pool = bills.get_bill(self.conn, "Lakeside Fiber Pool")
        self.assertAlmostEqual(abs(pool["amount"]), 118.00)


if __name__ == "__main__":
    unittest.main()
