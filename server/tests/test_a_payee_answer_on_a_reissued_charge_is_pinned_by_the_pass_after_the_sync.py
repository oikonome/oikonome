"""A feed that re-issues a charge under a new id sends the new row first
and withdraws the old one after, so the answer reaches the new row inside
the withdrawal's own transaction, where the pin cannot be written. The
pass that follows every sync files the row under the chosen payee before
any store is matched, and the answer door does the same for a repeated
answer (specs/payee-answers.md, "What an answer survives").
"""
import unittest

from oikonome.engine import llm_categorize
from oikonome.sync import adopt, base

from .payee_fixtures import BANK_NAME, MAILER, say, shown, signed_in_shop


class ReissuedChargeTests(unittest.TestCase):
    def setUp(self):
        self.client, self.conn, self.s = signed_in_shop(self)
        self.old = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.conn.execute(
            "UPDATE transactions SET date = current_date - 3"
            " WHERE id IN (%s, 'p1')", (self.old,))
        self.s.pin(self.old)
        # the new row arrives first, as a sync's page sends it
        self.new = "s1-again"
        self.s.fabrikam(self.new, "2026-11-16", 19.90)
        self.conn.execute(
            "UPDATE transactions SET date = current_date - 3 WHERE id = %s",
            (self.new,))
        self.s.resolve(txn_ids=[self.new])

    def _answer_of(self, txn_id):
        r = self.conn.execute(
            "SELECT verdict, payee_key FROM payee_answers WHERE txn_id = %s",
            (txn_id,)).fetchone()
        return (r["verdict"], r["payee_key"]) if r else None

    def _withdrawn(self):
        """The feed withdraws the old id; the answer follows the charge."""
        self.assertEqual(base.mark_removed(self.conn, [self.old]), 1)
        self.assertEqual(self._answer_of(self.new), ("other", MAILER))
        self.assertEqual(self.s.merchant(self.new), BANK_NAME)

    def test_the_pass_after_the_sync_files_the_new_row_under_the_payee(self):
        self._withdrawn()
        llm_categorize.categorize_new(self.conn)
        self.assertTrue(self.s.pinned(self.new))
        self.assertEqual(self.s.merchant(self.new), MAILER)

    def test_a_duplicate_retired_onto_its_twin_is_filed_the_same_way(self):
        adopt._retire_twin(self.conn, self.new, self.old)
        self.assertEqual(self._answer_of(self.new), ("other", MAILER))
        llm_categorize.categorize_new(self.conn)
        self.assertTrue(self.s.pinned(self.new))
        self.assertEqual(self.s.merchant(self.new), MAILER)

    def test_repeating_the_answer_files_the_row_and_writes_nothing(self):
        self._withdrawn()
        st = shown(self.client, self.new)
        self.assertEqual(st["state"], "other")
        r = say(self.client, self.new, "other", st["fp"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()["changed"])
        self.assertEqual(r.json()["payee"], MAILER)
        self.assertTrue(self.s.pinned(self.new))


if __name__ == "__main__":
    unittest.main()
