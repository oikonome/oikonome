"""A settled charge whose own hold named another payee is asked about.

The hold said NORTHWIND MAILER; the settled line reads FABRIKAM
MARKETPLACE and the feed resolves the entity "Fabrikam" for it. Nothing in
the ledger can say which is right, so `payee_check.asks` offers the
hold's payee (specs/payee-answers.md, rule "hold").
"""
import unittest

from oikonome.engine import payee_check

from .payee_fixtures import (ACCOUNT, BANK_LINE, BANK_NAME, MAILER, TODAY,
                             Shop)
from .util import make_db


class HoldDisagreesTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.early = self.s.misfiled(1, day="2026-09-16", amount=21.40)
        self.late = self.s.misfiled(2, day="2026-11-16", amount=19.90)
        # an ordinary charge of each payee, which nobody doubts
        self.s.fabrikam("f1", "2026-11-02", 48.20)
        self.s.resolve()

    def test_both_charges_are_asked_about_newest_first(self):
        got = payee_check.asks(self.conn, TODAY)
        self.assertEqual([q["txn_id"] for q in got], [self.late, self.early])
        for q in got:
            self.assertEqual(
                (q["rule"], q["bank_payee"], q["offered_payee"],
                 q["offered_key"], q["bank_line"], q["feed_name"],
                 q["account_id"]),
                ("hold", BANK_NAME, MAILER, MAILER, BANK_LINE, BANK_NAME,
                 ACCOUNT))
            self.assertRegex(q["fp"], r"^[0-9a-f]{16}$")
        self.assertEqual(got[0]["amount"], 19.90)
        self.assertEqual(str(got[0]["date"]), "2026-11-16")

    def test_one_charge_asked_alone_gets_the_same_answer(self):
        whole = {q["txn_id"]: q for q in payee_check.asks(self.conn, TODAY)}
        one = payee_check.asks(self.conn, TODAY, txn_ids=[self.early])
        self.assertEqual(one, [whole[self.early]])
        self.assertEqual(
            payee_check.asks(self.conn, TODAY, txn_ids=["f1", "own0"]), [])

    def test_the_client_payload_carries_the_question_and_no_key(self):
        st = payee_check.state(self.conn, [self.late, "f1"], today=TODAY)
        self.assertIsNone(st["f1"])
        self.assertEqual(
            {k: v for k, v in st[self.late].items() if k != "fp"},
            {"state": "ask", "rule": "hold", "bank_payee": BANK_NAME,
             "offered_payee": MAILER})
        self.assertRegex(st[self.late]["fp"], r"^[0-9a-f]{16}$")

    def test_an_answered_charge_is_not_asked_about_again(self):
        self.s.pin(self.late)
        self.s.answer(self.early, "bank")
        asked = [q["txn_id"] for q in payee_check.asks(self.conn, TODAY)]
        self.assertNotIn(self.late, asked)
        self.assertNotIn(self.early, asked)
        st = payee_check.state(self.conn, [self.late, self.early],
                               today=TODAY)
        self.assertEqual(
            (st[self.late]["state"], st[self.late]["offered_payee"],
             st[self.late]["bank_payee"]), ("other", MAILER, BANK_NAME))
        self.assertEqual(
            (st[self.early]["state"], st[self.early]["offered_payee"],
             st[self.early]["bank_payee"]), ("bank", MAILER, BANK_NAME))

    def test_a_charge_older_than_the_window_is_not_asked_about(self):
        old = self.s.misfiled(3, day="2026-03-10", amount=23.15)
        self.assertNotIn(old, [q["txn_id"]
                               for q in payee_check.asks(self.conn, TODAY)])


if __name__ == "__main__":
    unittest.main()
