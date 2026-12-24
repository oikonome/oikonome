"""A pinned charge still carries the raw record the person overruled. The
resolver must not read it: read once, the entity in it would file the
charge back under the bank's payee, or lend that entity to every row of
the chosen payee's key. A whole-ledger pass and a row-at-a-time pass must
agree (specs/merchant-identity.md, "A person's answer for one charge").
"""
import unittest

from .payee_fixtures import BANK_ENTITY, BANK_NAME, MAILER, Shop
from .util import make_db


class PinnedChargeKeepsItsPayeeTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled()
        self.other = self.s.fabrikam("f1", "2026-11-02", 48.20)
        self.s.resolve()
        self.s.pin(self.t)
        self.home = self.s.mid("own0")

    def _entity_of(self, mid):
        return self.conn.execute(
            "SELECT plaid_entity_id FROM merchants WHERE id = %s",
            (mid,)).fetchone()["plaid_entity_id"]

    def _holds(self):
        self.assertEqual(self.s.mid(self.t), self.home)
        self.assertEqual(self.s.merchant("own0"), MAILER)
        self.assertIsNone(self._entity_of(self.home))
        # the bank's own payee keeps its charges and its entity
        self.assertEqual(self.s.merchant(self.other), BANK_NAME)
        self.assertEqual(self._entity_of(self.s.mid(self.other)), BANK_ENTITY)

    def test_a_whole_ledger_pass_leaves_it_under_the_chosen_payee(self):
        self.s.resolve(only_unresolved=False)
        self._holds()

    def test_a_pass_over_that_row_alone_agrees(self):
        self.s.resolve(txn_ids=[self.t], only_unresolved=False)
        self._holds()

    def test_a_pass_over_the_payees_other_rows_agrees(self):
        self.s.resolve(txn_ids=["own0"], only_unresolved=False)
        self._holds()

    def test_a_pinned_row_that_lost_its_merchant_is_filed_by_its_key(self):
        self.conn.execute(
            "UPDATE transactions SET merchant_id = NULL WHERE id = %s",
            (self.t,))
        self.s.resolve()
        self._holds()


if __name__ == "__main__":
    unittest.main()
