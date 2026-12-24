"""A feed can withdraw a charge and send it again under a new id. What a
person said about the charge's payee follows it to the new row, which is
then filed under the chosen payee; an answer the new row already has is
never overwritten (specs/payee-answers.md, "What an answer survives").
"""
import unittest

from oikonome.engine import payee_check
from oikonome.sync import reanchor

from .payee_fixtures import BANK_NAME, MAILER, TODAY, Shop
from .util import make_db

DAY = "2026-11-16"


class RenumberedChargeTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.old = self.s.misfiled(1, day=DAY, amount=19.90)

    def _renumber(self, new="s1-again"):
        """The feed withdraws the charge and re-adds it under a new id."""
        self.conn.execute(
            "UPDATE transactions SET removed = 1 WHERE id = %s", (self.old,))
        self.s.fabrikam(new, DAY, 19.90)
        self.s.resolve(txn_ids=[new])
        return new

    def _answer_of(self, txn_id):
        r = self.conn.execute(
            "SELECT verdict, payee_key FROM payee_answers WHERE txn_id = %s",
            (txn_id,)).fetchone()
        return (r["verdict"], r["payee_key"]) if r else None

    def test_the_answer_and_the_pin_move_to_the_new_row(self):
        self.s.pin(self.old)
        new = self._renumber()
        self.assertEqual(self.s.merchant(new), BANK_NAME)
        got = reanchor.reanchor_stranded(self.conn)
        self.assertEqual(got["tables"].get("payee_answers"), 1)
        self.assertEqual(self._answer_of(new), ("other", MAILER))
        self.assertIsNone(self._answer_of(self.old))
        self.assertTrue(self.s.pinned(new))
        self.assertEqual(self.s.merchant(new), MAILER)
        st = payee_check.state(self.conn, [new], today=TODAY)[new]
        self.assertEqual((st["state"], st["offered_payee"]), ("other", MAILER))
        self.assertEqual(payee_check.asks(self.conn, TODAY), [])

    def test_an_answer_that_the_bank_is_right_moves_too(self):
        self.s.answer(self.old, "bank")
        new = self._renumber()
        reanchor.reanchor_stranded(self.conn)
        self.assertEqual(self._answer_of(new), ("bank", MAILER))
        self.assertFalse(self.s.pinned(new))
        self.assertEqual(self.s.merchant(new), BANK_NAME)

    def test_the_new_rows_own_answer_is_never_overwritten(self):
        self.s.pin(self.old)
        new = self._renumber()
        self.s.answer(new, "bank", rule="repeat")
        got = reanchor.reanchor_stranded(self.conn)
        self.assertEqual(self._answer_of(new), ("bank", MAILER))
        # the retired row keeps the answer the live one refused
        self.assertEqual(self._answer_of(self.old), ("other", MAILER))
        self.assertEqual(got["left"], 1)
        self.assertEqual(self.s.merchant(new), BANK_NAME)

    def test_a_copy_of_the_same_answer_does_not_stay_behind(self):
        self.s.pin(self.old)
        new = self._renumber()
        self.s.pin(new)
        reanchor.reanchor_stranded(self.conn)
        self.assertEqual(self._answer_of(new), ("other", MAILER))
        self.assertIsNone(self._answer_of(self.old))

    def test_a_sweep_inside_a_callers_transaction_leaves_the_pin_to_the_next_pass(self):
        self.s.pin(self.old)
        new = self._renumber()
        with self.conn.transaction():
            reanchor.reanchor_stranded(self.conn)
        self.assertEqual(self._answer_of(new), ("other", MAILER))
        # the answer is there; the pass every sync and every night runs
        # makes the row agree
        self.assertEqual(payee_check.apply(self.conn)["pinned"], 1)
        self.assertEqual(self.s.merchant(new), MAILER)


if __name__ == "__main__":
    unittest.main()
