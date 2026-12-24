"""The pin is a key, so a rename, a merge and an undo of the chosen payee
carry the charge like any other row of that payee, and none of them hands
it back to the bank's payee (specs/payee-answers.md, "What an answer
survives").
"""
import unittest

from oikonome.engine import merchant_dedup

from .payee_fixtures import BANK_NAME, MAILER, Shop
from .util import make_db

RENAMED = "Northwind Mail Service"
OTHER = "Tailspin Post"


class PinnedChargeFollowsItsPayeeTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled()
        self.other = self.s.fabrikam("f1", "2026-11-02", 48.20)
        self.s.row("o1", "2026-10-09", 22.60, "TAILSPIN POST OFFICE", OTHER)
        self.s.resolve()
        self.s.pin(self.t)

    def _rename(self, was, to):
        with self.conn.transaction():
            merchant_dedup.rename(self.conn, was, to)
        return [r["id"] for r in self.conn.execute(
            "SELECT id FROM merchant_renames ORDER BY id DESC").fetchall()]

    def _undo(self, ids):
        for cid in ids:
            with self.conn.transaction():
                merchant_dedup.undo(self.conn, cid)

    def _together(self, name):
        self.assertEqual(self.s.merchant(self.t), name)
        self.assertEqual(self.s.mid(self.t), self.s.mid("own0"))
        self.assertTrue(self.s.pinned(self.t))
        self.assertEqual(self.s.merchant(self.other), BANK_NAME)

    def test_a_rename_carries_the_charge(self):
        self._rename(MAILER, RENAMED)
        self._together(RENAMED)

    def test_a_merge_carries_the_charge_and_its_undo_brings_it_back(self):
        ids = self._rename(MAILER, OTHER)
        self._together(OTHER)
        self.assertEqual(self.s.mid(self.t), self.s.mid("o1"))
        self._undo(ids)
        self._together(MAILER)
        self.assertNotEqual(self.s.mid(self.t), self.s.mid("o1"))

    def test_renaming_the_banks_payee_leaves_the_charge_where_it_is(self):
        self._rename(BANK_NAME, "Fabrikam Stores")
        self.assertEqual(self.s.merchant(self.t), MAILER)
        self.assertEqual(self.s.merchant(self.other), "Fabrikam Stores")

    def test_a_whole_ledger_resolve_after_the_merge_agrees(self):
        self._rename(MAILER, OTHER)
        self.s.resolve(only_unresolved=False)
        self._together(OTHER)


if __name__ == "__main__":
    unittest.main()
