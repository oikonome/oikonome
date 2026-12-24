"""The store matcher picks its rows by a pattern over the bank line, and a
pinned charge still carries the line the person overruled. It gets no
stamp and takes no order record, and a record it had wrongly taken goes to
the real charge on the next run. A charge answered "the bank is right"
stays the matcher's (specs/payee-answers.md, "What follows the answer").
"""
import dataclasses
import re
import unittest

from oikonome.engine import payee_check, store_match
from oikonome.engine.compat import as_date

from .payee_fixtures import Shop
from .util import make_db

# the product's store, reading the invented payee's line
STORE = dataclasses.replace(store_match.AMAZON,
                            name_re=re.compile(r"fabrikam", re.IGNORECASE))
STAMP = f"{STORE.label} - "


def add_order(conn, key, day, amount, category):
    conn.execute(
        """INSERT INTO amazon_orders (dedup_key, account, date, amount, payee,
               category, is_refund)
           VALUES (%s, 'acct', %s, %s, 'Fabrikam', %s, 0)""",
        (key, as_date(day), amount, category))


class StoreMatcherAndPinnedChargeTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled(day="2026-11-16", amount=16.75)

    def _match(self):
        return store_match.run_match(self.conn, STORE)

    def _order_of(self, txn_id):
        r = self.conn.execute(
            "SELECT dedup_key FROM amazon_matches WHERE transaction_id = %s",
            (txn_id,)).fetchone()
        return r["dedup_key"] if r else None

    def test_an_unanswered_charge_is_stamped_as_before(self):
        self._match()
        self.assertEqual(self.s.cells(self.t)["override"], STAMP + "Unmatched")

    def test_the_answer_clears_the_stamp_and_it_does_not_come_back(self):
        self._match()
        self.s.pin(self.t)
        c = self.s.cells(self.t)
        self.assertEqual((c["override"], c["source"]), (None, None))
        self._match()
        c = self.s.cells(self.t)
        self.assertEqual((c["override"], c["source"]), (None, None))

    def test_the_order_it_held_goes_to_the_real_charge(self):
        add_order(self.conn, "o1", "2026-11-15", -16.75, "Household")
        real = self.s.fabrikam("real", "2026-11-17", 16.75)
        self._match()
        self.assertEqual(self._order_of(self.t), "o1")
        self.assertIsNone(self._order_of(real))
        self.s.pin(self.t)
        self._match()
        self.assertIsNone(self._order_of(self.t))
        self.assertEqual(self._order_of(real), "o1")
        self.assertEqual(self.s.cells(real)["override"], STAMP + "Household")

    def test_a_persons_own_category_on_the_charge_is_kept(self):
        self.conn.execute(
            "UPDATE transactions SET category_override = 'Office',"
            " override_source = 'user' WHERE id = %s", (self.t,))
        self.s.pin(self.t)
        c = self.s.cells(self.t)
        self.assertEqual((c["override"], c["source"]), ("Office", "user"))

    def test_a_charge_answered_the_bank_is_right_stays_the_matchers(self):
        self.s.answer(self.t, "bank")
        payee_check.apply(self.conn, txn_ids=[self.t])
        self._match()
        self.assertEqual(self.s.cells(self.t)["override"], STAMP + "Unmatched")


if __name__ == "__main__":
    unittest.main()
