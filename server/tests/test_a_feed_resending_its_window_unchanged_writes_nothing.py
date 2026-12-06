"""A feed that re-sends rows it already sent, unchanged, writes nothing.

SimpleFIN and MX pull their whole recent window every hour, and Plaid
re-sends rows on a re-link or a cursor reset. Everything keyed on "the
ledger changed" — the forecast's learned history stamp, the Cash Flow
closed-month stamps and the ledger-writes probe — reads row versions or
the transactions that wrote them. An upsert that rewrote an identical row
would move all of them every hour, so each would recompute what nothing
changed. The upsert therefore skips a row whose stored values would come
out the same, reports only the rows it wrote, and a real change still
lands and still moves them.
"""

import copy
import datetime as dt
import unittest

from oikonome.engine import budget, forecast, reporting
from oikonome.sync import base as sync_base

from .test_simplefin import PAYLOAD, _transport
from .util import make_db, write_config

from oikonome.sync import simplefin


class FeedResendingItsWindowUnchangedWritesNothingTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _sync(self, payload=PAYLOAD):
        simplefin.sync(self.conn, "sfin-demo",
                       "https://u:p@bridge.test/simplefin",
                       transport=_transport(payload))

    def _versions(self):
        return {r["id"]: r["v"] for r in self.conn.execute(
            "SELECT id, xmin::text AS v FROM transactions "
            "WHERE id LIKE 'sfin:%'").fetchall()}

    def _stamps(self):
        today = dt.date.today()
        return (forecast.history_stamp(self.conn,
                                       budget.load_config(self.conn), today),
                reporting._fixed_month_probe(self.conn),
                reporting._fixed_month_stamps_pass(self.conn))

    def test_a_second_identical_pull_changes_no_row_and_no_stamp(self):
        self._sync()
        versions, stamps = self._versions(), self._stamps()
        self.assertEqual(len(versions), 3)
        self._sync()
        self.assertEqual(self._versions(), versions)
        self.assertEqual(self._stamps(), stamps)

    def test_the_upsert_counts_only_the_rows_it_wrote(self):
        self._sync()
        rows = [sync_base.Transaction(
                    id=r["id"], account_id=r["account_id"], date=r["date"],
                    amount=r["amount"], name=r["name"],
                    merchant_name=r["merchant_name"],
                    pending=bool(r["pending"]), raw=r["raw"])
                for r in self.conn.execute(
                    "SELECT id, account_id, date, amount, name, "
                    "merchant_name, pending, raw FROM transactions "
                    "WHERE id LIKE 'sfin:%' ORDER BY id").fetchall()]
        self.assertEqual(sync_base.upsert_transactions(self.conn, rows), 0)
        moved = [rows[0].__class__(**{**rows[0].__dict__,
                                     "amount": rows[0].amount - 1.0})]
        self.assertEqual(sync_base.upsert_transactions(self.conn, moved), 1)

    def test_a_changed_row_still_lands_and_moves_the_stamps(self):
        self._sync()
        versions, stamps = self._versions(), self._stamps()
        changed = copy.deepcopy(PAYLOAD)
        changed["accounts"][0]["transactions"][0]["amount"] = "-43.75"
        self._sync(changed)
        after = self._versions()
        row = "sfin:acc-chk:t1"
        self.assertNotEqual(after[row], versions[row])
        self.assertEqual(
            {k: v for k, v in after.items() if k != row},
            {k: v for k, v in versions.items() if k != row})
        self.assertEqual(self.conn.execute(
            "SELECT amount FROM transactions WHERE id=%s",
            (row,)).fetchone()["amount"], 43.75)
        now = self._stamps()
        self.assertNotEqual(now[0], stamps[0])
        self.assertNotEqual(now[1], stamps[1])


if __name__ == "__main__":
    unittest.main()
