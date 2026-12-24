"""An answer is about the two strings a charge carried. A feed that
restates one of them ends it; a feed that later restores both finds the
answer holding again, and the sync that restores them pins the row again
(specs/payee-answers.md, "What ends an answer").
"""
import datetime as dt
import unittest

from oikonome.sync import base

from .payee_fixtures import (ACCOUNT, BANK_LINE, BANK_NAME, MAILER, Shop,
                             entity)
from .util import make_db

RESTATED = "Fabrikam Outlet Shops"


class RestateThenRestoreTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled()
        self.s.pin(self.t)

    def _sync(self, name, line=BANK_LINE):
        base.upsert_transactions(self.conn, [base.Transaction(
            id=self.t, account_id=ACCOUNT, date=dt.date(2026, 11, 16),
            amount=16.75, name=line, merchant_name=name,
            raw=entity(name))])

    def test_a_restated_name_unpins_the_charge(self):
        self._sync(RESTATED)
        c = self.s.cells(self.t)
        self.assertEqual((c["name"], c["aside"]), (RESTATED, None))
        self.assertNotEqual(c["merchant"], MAILER)
        # the answer is kept, inert
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM payee_answers").fetchone()["n"], 1)

    def test_a_restated_line_unpins_the_charge(self):
        self._sync(BANK_NAME, line="FABRIKAM MARKETPLACE WEB")
        self.assertFalse(self.s.pinned(self.t))
        self.assertNotEqual(self.s.merchant(self.t), MAILER)

    def test_the_sync_that_restores_the_name_pins_it_again(self):
        self._sync(RESTATED)
        self.assertFalse(self.s.pinned(self.t))
        self._sync(BANK_NAME)
        c = self.s.cells(self.t)
        self.assertEqual((c["name"], c["aside"], c["merchant"]),
                         (MAILER, BANK_NAME, MAILER))


if __name__ == "__main__":
    unittest.main()
