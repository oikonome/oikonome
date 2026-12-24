"""A store's order explains the charge closest to it in days, whichever of
two same-price charges is older, and an order with no category leaves the
charge's category alone.

Every order and amount is invented.
"""
import datetime as dt
import unittest

from oikonome.engine import amazon_match, costco_match

from .util import TODAY, add_txn, make_db, write_config

D = TODAY - dt.timedelta(days=12)


class AStoreOrderGoesToTheClosestCharge(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.addCleanup(self.conn.close)

    def _order(self, key, day, category="Books", method=""):
        self.conn.execute(
            "INSERT INTO amazon_orders (dedup_key, account, date, amount,"
            " category, payment_method, is_refund)"
            " VALUES (%s, 'main', %s, -18.40, %s, %s, 0)",
            (key, day, category, method))

    def _charge(self, tid, gap):
        add_txn(self.conn, D + dt.timedelta(days=gap), 18.40, "AMAZON",
                txn_id=tid)

    def _matched(self):
        amazon_match.run_match(self.conn)
        return {r["transaction_id"]: r["dedup_key"] for r in self.conn.execute(
            "SELECT transaction_id, dedup_key FROM amazon_matches").fetchall()}

    def test_the_closest_charge_wins_over_an_older_one(self):
        self._order("o1", D)
        self._charge("before", -2)
        self._charge("after", 1)
        self.assertEqual(self._matched(), {"after": "o1"})

    def test_two_orders_each_take_their_own_day(self):
        self._order("o1", D)
        self._order("o2", D + dt.timedelta(days=2), "Garden")
        self._charge("c2", 2)
        self._charge("c1", 0)
        self.assertEqual(self._matched(), {"c1": "o1", "c2": "o2"})

    def test_the_orders_own_card_still_comes_before_the_day(self):
        self.conn.execute("UPDATE accounts SET mask = '4417' WHERE id='chk'")
        self._order("o1", D, method="Visa 4417")
        self._charge("near", 0)
        add_txn(self.conn, D + dt.timedelta(days=3), 18.40, "AMAZON",
                txn_id="own-card", account="chk")
        self.assertEqual(self._matched(), {"own-card": "o1"})

    def test_an_order_with_no_category_writes_none(self):
        self._order("o1", D, category="")
        self._charge("c1", 0)
        self.conn.execute(
            "INSERT INTO costco_receipts (dedup_key, date, amount)"
            " VALUES ('w1', %s, -80)", (D,))
        add_txn(self.conn, D, 80.0, "COSTCO WHSE", txn_id="w",
                primary="FOOD_AND_DRINK")
        self.assertEqual(self._matched(), {"c1": "o1"})
        costco_match.run_match(self.conn)
        rows = self.conn.execute(
            "SELECT category_override, override_source FROM transactions"
        ).fetchall()
        self.assertEqual([tuple(r.values()) for r in rows], [(None, None)] * 2)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM costco_matches").fetchone()["n"], 1)


if __name__ == "__main__":
    unittest.main()
