"""An answer belongs to its charge. When the charge is deleted outright
(its account is deleted, the household is erased) the answer goes with
it. A feed withdrawing a charge deletes nothing: the row stays, marked
removed, and keeps its answer for the day the feed sends it again
(specs/payee-answers.md, "What ends an answer").
"""
import unittest

from oikonome.db import tenancy
from oikonome.engine import payee_check
from oikonome.sync import base

from .payee_fixtures import ACCOUNT, BANK_LINE, BANK_NAME, MAILER, TODAY, Shop
from .payee_fixtures import entity
from .util import make_db


class DeletesAndRemovalsTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.s = Shop(self.conn)
        self.t = self.s.misfiled(1, day="2026-11-16", amount=19.90)
        self.s.pin(self.t)
        self.s.hold("pc", "2026-11-12", 27.35, account="card")
        self.card = self.s.settle("pc", "sc", "2026-11-12", 27.35,
                                  account="card")
        self.s.answer(self.card, "bank")

    def _answered(self):
        return {r["txn_id"] for r in self.conn.execute(
            "SELECT txn_id FROM payee_answers").fetchall()}

    def test_deleting_the_account_deletes_its_answers_only(self):
        base.purge_account_data(self.conn, ACCOUNT)
        self.assertEqual(self._answered(), {self.card})

    def test_a_feed_removal_keeps_the_answer(self):
        self.assertEqual(base.mark_removed(self.conn, [self.t]), 1)
        self.assertEqual(self._answered(), {self.t, self.card})
        # a removed charge is not shown and not asked about
        self.assertIsNone(
            payee_check.state(self.conn, [self.t], today=TODAY)[self.t])
        self.assertEqual(payee_check.asks(self.conn, TODAY), [])

    def test_the_same_id_sent_again_finds_its_answer_where_it_left_it(self):
        base.mark_removed(self.conn, [self.t])
        import datetime as dt
        base.upsert_transactions(self.conn, [base.Transaction(
            id=self.t, account_id=ACCOUNT, date=dt.date(2026, 11, 16),
            amount=19.90, name=BANK_LINE, merchant_name=BANK_NAME,
            raw=entity())])
        self.assertTrue(self.s.pinned(self.t))
        self.assertEqual(self.s.merchant(self.t), MAILER)

    def test_erasing_the_household_leaves_no_answer(self):
        tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        self.conn.commit()
        admin = tenancy.admin_connect()
        try:
            self.assertEqual(admin.execute(
                "SELECT count(*) AS n FROM payee_answers WHERE tenant_id = %s",
                (tid,)).fetchone()["n"], 2)
            tenancy.delete_tenant_rows(admin, tid)
            admin.commit()
            self.assertEqual(admin.execute(
                "SELECT count(*) AS n FROM payee_answers WHERE tenant_id = %s",
                (tid,)).fetchone()["n"], 0)
        finally:
            admin.close()


if __name__ == "__main__":
    unittest.main()
