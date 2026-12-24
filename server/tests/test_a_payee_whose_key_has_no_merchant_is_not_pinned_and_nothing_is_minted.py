"""An answer travels as a key, and an instance may not know that key's
payee yet. Then the charge is left as the feed filed it, the answer waits,
and no merchant is minted for it: a merchant is never named after a key
nobody here has seen (specs/payee-answers.md, "The stored form").
"""
import unittest

from oikonome.engine import payee_check

from .payee_fixtures import BANK_NAME, Shop
from .util import make_db

UNSEEN = "Contoso Courier"


class KeyWithNoMerchantTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled()
        self.s.answer(self.t, "other", key=UNSEEN)
        self.before = self.s.live_merchants()

    def test_the_charge_is_left_as_the_feed_filed_it(self):
        got = payee_check.apply(self.conn)
        self.assertEqual((got["pinned"], got["unfiled"]), (0, 1))
        self.assertFalse(self.s.pinned(self.t))
        self.assertEqual(self.s.merchant(self.t), BANK_NAME)
        self.assertEqual(self.s.live_merchants(), self.before)
        self.assertEqual(self.s.merchants_named(UNSEEN), 0)

    def test_a_later_run_pins_it_once_the_payee_is_known(self):
        payee_check.apply(self.conn)
        self.s.row("c1", "2026-11-18", 9.40, "CONTOSO COURIER DEPOT", UNSEEN)
        self.s.resolve()
        got = payee_check.apply(self.conn)
        self.assertEqual((got["pinned"], got["unfiled"]), (1, 0))
        self.assertEqual(self.s.merchant(self.t), UNSEEN)
        self.assertEqual(self.s.merchants_named(UNSEEN), 1)

    def test_a_whole_ledger_resolve_mints_nothing_for_the_waiting_answer(self):
        payee_check.apply(self.conn)
        self.s.resolve(only_unresolved=False)
        self.assertEqual(self.s.merchants_named(UNSEEN), 0)
        self.assertEqual(self.s.merchant(self.t), BANK_NAME)


if __name__ == "__main__":
    unittest.main()
