"""A charge a person pinned to another payee stays there while the feed
keeps re-sending the same two strings (specs/payee-answers.md).

Every hourly sync re-sends its window. The upsert must keep the chosen
payee's key in `merchant_name` for as long as the feed repeats the line
and the name the answer was given under; a rule that handed back NULL, as
for a name the resolver set aside, would drop the key on the first sync.
"""
import datetime as dt
import unittest

from oikonome.sync import base

from .payee_fixtures import (ACCOUNT, BANK_LINE, BANK_NAME, MAILER, Shop,
                             entity)
from .util import make_db


class PinnedPayeeSurvivesResendTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled()
        self.s.pin(self.t)
        self.assertEqual(self.s.merchant(self.t), MAILER)

    def _resend(self):
        base.upsert_transactions(self.conn, [base.Transaction(
            id=self.t, account_id=ACCOUNT, date=dt.date(2026, 11, 16),
            amount=16.75, name=BANK_LINE, merchant_name=BANK_NAME,
            raw=entity())])

    def test_the_same_two_strings_change_nothing(self):
        for _ in range(2):
            self._resend()
            c = self.s.cells(self.t)
            self.assertEqual((c["name"], c["aside"], c["merchant"]),
                             (MAILER, BANK_NAME, MAILER))

    def test_the_resent_row_is_not_given_back_to_the_feeds_entity(self):
        self._resend()
        self.s.resolve(only_unresolved=False)
        self.assertEqual(self.s.merchant(self.t), MAILER)
        # the payee's merchant never takes the overruled entity
        self.assertIsNone(self.conn.execute(
            "SELECT plaid_entity_id FROM merchants WHERE id = %s",
            (self.s.mid(self.t),)).fetchone()["plaid_entity_id"])


if __name__ == "__main__":
    unittest.main()
