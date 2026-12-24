"""A charge with no hold to disagree with it is asked about once the
household has corrected the same bank line on the same account
(specs/payee-answers.md, rule "repeat"). The same line on another account
is the bank's payee as far as anyone has said, and is never asked.
"""
import unittest

from oikonome.engine import payee_check

from .payee_fixtures import BANK_NAME, MAILER, TODAY, Shop
from .util import make_db


class CorrectedLineTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.first = self.s.misfiled(1, day="2026-09-16", amount=21.40)
        # the same line a month later, with no hold linked and a new price
        self.bare = self.s.fabrikam("b1", "2026-10-16", 24.05)
        # real purchases from the bank's payee, on the household's card
        for n, day in enumerate(("2026-09-20", "2026-10-21", "2026-11-12")):
            self.s.fabrikam(f"c{n}", day, 60.0 + n, account="card")
        self.s.resolve()

    def _asked(self):
        return {q["txn_id"]: q for q in payee_check.asks(self.conn, TODAY)}

    def test_before_any_answer_only_the_hold_rule_asks(self):
        self.assertEqual(set(self._asked()), {self.first})

    def test_after_the_answer_the_charge_with_no_hold_is_asked_about(self):
        self.s.pin(self.first)
        got = self._asked()
        self.assertEqual(set(got), {self.bare})
        q = got[self.bare]
        self.assertEqual((q["rule"], q["bank_payee"], q["offered_payee"],
                          q["offered_key"]),
                         ("repeat", BANK_NAME, MAILER, MAILER))

    def test_a_correction_on_a_charge_the_feed_withdrew_asks_nothing(self):
        self.s.pin(self.first)
        self.assertEqual(set(self._asked()), {self.bare})
        self.conn.execute(
            "UPDATE transactions SET removed = 1 WHERE id = %s",
            (self.first,))
        self.assertEqual(self._asked(), {})

    def test_an_answer_the_bank_is_right_corrects_nothing(self):
        self.s.answer(self.first, "bank")
        self.assertEqual(self._asked(), {})

    def test_answering_the_second_charge_leaves_nothing_to_ask(self):
        self.s.pin(self.first)
        self.s.answer(self.bare, "other", rule="repeat")
        payee_check.apply(self.conn, txn_ids=[self.bare])
        self.assertEqual(self._asked(), {})
        self.assertEqual(self.s.merchant(self.bare), MAILER)
        # the card's charges were never in question
        self.assertEqual(self.s.merchant("c0"), BANK_NAME)

    def test_the_latest_answer_on_the_line_is_the_one_offered(self):
        self.s.row("o1", "2026-10-02", 11.80, "TAILSPIN POST OFFICE",
                   "Tailspin Post")
        self.s.resolve()
        self.s.pin(self.first)
        second = self.s.misfiled(2, day="2026-11-10", amount=19.90)
        self.s.answer(second, "other", key="Tailspin Post",
                      when="2099-01-01T00:00:00+00:00")
        payee_check.apply(self.conn, txn_ids=[second])
        q = self._asked()[self.bare]
        self.assertEqual((q["offered_key"], q["offered_payee"]),
                         ("Tailspin Post", "Tailspin Post"))


if __name__ == "__main__":
    unittest.main()
