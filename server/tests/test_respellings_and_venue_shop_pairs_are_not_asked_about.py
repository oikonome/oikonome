"""Most charges that sit under another merchant than their hold are the
same payee spelled twice, or a venue and its shop. None of those is asked
about, and neither is anything outside the rule's narrow reach: a refund,
a pending row, an outlet, a hold of another amount, a merchant the feed
has no entity for (specs/payee-answers.md, "The one function that
decides").
"""
import unittest

from oikonome.engine import payee_check

from .payee_fixtures import (BANK_LINE, BANK_NAME, HOLD_LINE, MAILER, TODAY,
                             Shop, entity)
from .util import make_db

DAY = "2026-11-16"


class NotAskedAboutTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.s.mailer("own0", "2026-08-16")
        self.s.resolve()

    def _asked(self):
        return [q["txn_id"] for q in payee_check.asks(self.conn, TODAY)]

    def _settled(self, hold, txn_id="s1", amount=16.75, line=BANK_LINE,
                 name=BANK_NAME, raw=None, **kw):
        self.conn.execute(
            "UPDATE transactions SET removed = 1 WHERE id = %s", (hold,))
        self.s.row(txn_id, DAY, amount, line, name,
                   raw=entity(name) if raw is None else raw, hold=hold, **kw)
        self.s.resolve()
        return txn_id

    def test_the_plain_case_is_asked_about(self):
        # the control: everything below differs from this in one respect
        self.s.hold("p1", DAY, 16.75)
        charge = self._settled("p1")
        self.assertEqual(self._asked(), [charge])

    def test_two_lines_that_share_a_word(self):
        self.s.hold("p1", DAY, 16.75, line="NORTHWIND MAILER AT FABRIKAM")
        self._settled("p1")
        self.assertEqual(self._asked(), [])

    def test_a_name_that_reads_as_the_other(self):
        self.s.hold("p1", DAY, 16.75)
        self._settled("p1", line="NW ORDER DESK", name="Northwind",
                      raw=entity("Northwind", "ent-northwind", "merchant"))
        self.assertNotEqual(self.s.mid("s1"), self.s.mid("own0"))
        self.assertEqual(self._asked(), [])

    def test_a_settled_line_that_reads_as_the_holds_payee(self):
        self.s.hold("p1", DAY, 16.75)
        self._settled("p1", line="NORTHWIND MAIL WEB")
        self.assertEqual(self._asked(), [])

    def test_a_merchant_the_feed_has_no_entity_for(self):
        self.s.hold("p1", DAY, 16.75)
        self._settled("p1", raw={})
        self.assertEqual(self.s.merchant("s1"), BANK_NAME)
        self.assertEqual(self._asked(), [])

    def test_a_hold_of_another_amount(self):
        self.s.hold("p1", DAY, 16.75)
        self._settled("p1", amount=18.75)
        self.assertEqual(self._asked(), [])

    def test_a_refund(self):
        self.s.hold("p1", DAY, -16.75)
        self._settled("p1", amount=-16.75)
        self.assertEqual(self._asked(), [])

    def test_a_charge_that_is_still_pending(self):
        self.s.hold("p1", DAY, 16.75)
        self._settled("p1", pending=1)
        self.assertEqual(self._asked(), [])

    def test_an_outlet(self):
        self.s.hold("p1", DAY, 16.75)
        self._settled("p1", outlet="Fabrikam Fuel")
        self.assertEqual(self._asked(), [])

    def test_a_transfer(self):
        self.s.hold("p1", DAY, 16.75)
        self._settled("p1", primary="TRANSFER_OUT")
        self.assertEqual(self._asked(), [])

    def test_a_hold_on_another_account(self):
        self.s.hold("p1", DAY, 16.75, account="card")
        self._settled("p1")
        self.assertEqual(self._asked(), [])

    def test_a_hold_whose_line_does_not_name_its_payee(self):
        self.s.hold("p1", DAY, 16.75, line="CARD HOLD 7Q2 TERMINAL")
        self._settled("p1")
        self.assertEqual(self._asked(), [])

    def test_a_corrected_line_whose_own_hold_agrees_with_the_bank(self):
        self.s.hold("p1", "2026-10-16", 16.75)
        self.conn.execute(
            "UPDATE transactions SET removed = 1 WHERE id = 'p1'")
        first = self.s.fabrikam("s0", "2026-10-16", 16.75, hold="p1")
        self.s.resolve()
        self.s.pin(first)
        # the next charge under the line had a hold that said Fabrikam
        self.s.hold("p2", DAY, 52.30, line="FABRIKAM MARKETPLACE HOLD",
                    feed_name=BANK_NAME, raw=entity())
        agreed = self._settled("p2", txn_id="s2", amount=52.30)
        # and one beside it had no hold at all
        bare = self.s.fabrikam("s3", DAY, 9.15)
        self.s.resolve()
        self.assertEqual(self._asked(), [bare])
        self.assertNotIn(agreed, self._asked())
        self.assertEqual(HOLD_LINE.split()[-1], MAILER.split()[-1].upper())


if __name__ == "__main__":
    unittest.main()
