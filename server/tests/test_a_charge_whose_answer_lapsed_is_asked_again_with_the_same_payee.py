"""An answer ends when the feed restates the charge's line or name. There
is no manual door, so the charge is asked about again, offering the payee
the person already chose: without that the answer would be lost for good
(specs/payee-answers.md, rule "repeat", second arm).
"""
import datetime as dt
import unittest

from oikonome.engine import payee_check
from oikonome.sync import base

from .payee_fixtures import (ACCOUNT, BANK_ENTITY, BANK_LINE, BANK_NAME,
                             MAILER, MAILER_LINE, TODAY, Shop, entity)
from .util import make_db

RESTATED = "Fabrikam Outlet Shops"


class LapsedAnswerTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.s.mailer("own0", "2026-08-16")
        self.t = self.s.fabrikam("b1", "2026-10-16", 24.05)
        self.s.resolve()
        self.s.pin(self.t)

    def _restate(self, name=RESTATED, line=BANK_LINE, day=dt.date(2026, 10, 16),
                 raw=None, txn_id=None):
        base.upsert_transactions(self.conn, [base.Transaction(
            id=txn_id or self.t, account_id=ACCOUNT, date=day, amount=24.05,
            name=line, merchant_name=name,
            raw=entity(name, BANK_ENTITY) if raw is None else raw)])

    def _asked(self):
        return {q["txn_id"]: q for q in payee_check.asks(self.conn, TODAY)}

    def test_while_the_answer_holds_nothing_is_asked(self):
        self.assertEqual(self._asked(), {})

    def test_the_restated_charge_is_asked_about_with_the_same_payee(self):
        self._restate()
        self.assertFalse(self.s.pinned(self.t))
        q = self._asked()[self.t]
        self.assertEqual((q["rule"], q["offered_key"], q["offered_payee"],
                          q["bank_payee"], q["feed_name"]),
                         ("repeat", MAILER, MAILER, BANK_NAME, RESTATED))

    def test_a_restated_charge_with_no_entity_left_is_still_asked(self):
        self._restate(raw={})
        q = self._asked()[self.t]
        self.assertEqual((q["rule"], q["offered_payee"]), ("repeat", MAILER))

    def test_answering_again_replaces_the_lapsed_answer(self):
        self._restate()
        self.s.answer(self.t, "other", rule="repeat")
        payee_check.apply(self.conn, txn_ids=[self.t])
        self.assertEqual(self._asked(), {})
        self.assertEqual(self.s.merchant(self.t), MAILER)

    def test_a_charge_the_feed_now_files_under_that_payee_is_not_asked(self):
        self._restate(name=MAILER, line=MAILER_LINE, raw={})
        self.assertEqual(self.s.merchant(self.t), MAILER)
        self.assertEqual(self._asked(), {})

    def test_a_lapsed_answer_older_than_the_window_is_still_asked_again(self):
        old = self.s.fabrikam("old1", "2026-03-10", 24.05)
        self.s.resolve()
        self.s.pin(old)
        self.assertEqual(self._asked(), {})
        self._restate(txn_id=old, day=dt.date(2026, 3, 10))
        q = self._asked()[old]
        self.assertEqual((q["rule"], q["offered_key"]), ("repeat", MAILER))

    def test_an_old_charge_nobody_answered_stays_outside_the_window(self):
        self.s.fabrikam("old2", "2026-03-11", 24.05)
        self.s.resolve()
        self.assertNotIn("old2", self._asked())


if __name__ == "__main__":
    unittest.main()
