"""Reconnecting a bank gives a restored charge the id the new link uses.
The row is copied to the new id and everything that points at it by a
declared foreign key follows; an answer about the charge's payee is one
of those, so it must be declared (specs/payee-answers.md, "What an answer
survives").
"""
import unittest

from oikonome.engine import payee_check
from oikonome.sync import adopt

from .payee_fixtures import MAILER, TODAY, Shop
from .util import make_db


class BankReconnectTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.old = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.s.pin(self.old)

    def test_the_answer_is_one_of_the_things_that_follow_a_row(self):
        _cols, refs = adopt._txn_shape(self.conn)
        self.assertIn(("payee_answers", "txn_id"), adopt._txn_children(refs))

    def test_the_answer_and_the_pin_arrive_on_the_new_id(self):
        self.assertEqual(
            adopt.rewrite_txn_ids(self.conn, [(self.old, "relinked-1")]),
            [True])
        rows = self.conn.execute(
            "SELECT txn_id, verdict, payee_key FROM payee_answers").fetchall()
        self.assertEqual([(r["txn_id"], r["verdict"], r["payee_key"])
                          for r in rows], [("relinked-1", "other", MAILER)])
        self.assertTrue(self.s.pinned("relinked-1"))
        self.assertEqual(self.s.merchant("relinked-1"), MAILER)
        st = payee_check.state(self.conn, ["relinked-1"], today=TODAY)
        self.assertEqual(st["relinked-1"]["state"], "other")
        self.assertEqual(payee_check.asks(self.conn, TODAY), [])
        # nothing for the next pass to do
        self.assertEqual(payee_check.apply(self.conn),
                         {"pinned": 0, "unpinned": 0, "unfiled": 0})


if __name__ == "__main__":
    unittest.main()
