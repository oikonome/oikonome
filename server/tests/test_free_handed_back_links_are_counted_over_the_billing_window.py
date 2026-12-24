"""A repeat link of a login the household already holds, and a bank a
several-bank session brought past the cap, are handed back holding no
place under the institution cap — but each is an Item the aggregator bills
for the whole month it existed in. Their free allowances must therefore
be counted over the same window the hold uses (RELEASED_HOLD_DAYS), not a
rolling day: otherwise a client relinking the same bank a few times a day
mints billed Items without end while the cap never moves."""

import unittest
import uuid

from oikonome.db import tenancy
from oikonome.sync import base as sync_base
from oikonome.sync import plaid

from .util import _admin_dsn, TEST_DB, make_db


class FreeAllowanceWindowTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]

    def tearDown(self):
        self.conn.close()

    def _ledger(self, reason, days_ago):
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        try:
            admin.execute(
                "INSERT INTO plaid_item_ledger (item_id, environment, "
                "credential_source, tenant, removed_reason, created_at, "
                "removed_at) VALUES (%s,'production','platform',%s,%s, "
                "now() - make_interval(days => %s), "
                "now() - make_interval(days => %s))",
                (f"pl-{uuid.uuid4().hex[:10]}", self.tid, reason,
                 days_ago, days_ago))
        finally:
            admin.close()

    def test_repeats_on_separate_days_use_up_the_allowance(self):
        for day in range(plaid.REPEAT_LIMIT):
            self._ledger(plaid.REPEAT_LEDGER_REASON, day * 2 + 1)
        self.assertTrue(plaid.repeats_exhausted(self.conn, self.tid))

    def test_repeats_older_than_the_hold_free_the_allowance(self):
        for _ in range(plaid.REPEAT_LIMIT):
            self._ledger(plaid.REPEAT_LEDGER_REASON,
                         sync_base.RELEASED_HOLD_DAYS + 1)
        self.assertFalse(plaid.repeats_exhausted(self.conn, self.tid))

    def test_overshoots_on_separate_days_use_up_the_allowance(self):
        for day in range(plaid.OVERSHOOT_FREE_LIMIT):
            self._ledger(plaid.OVERSHOOT_LEDGER_REASON, day * 3 + 2)
        self.assertFalse(plaid._overshoot_free(self.conn, self.tid))

    def test_overshoots_older_than_the_hold_free_the_allowance(self):
        for _ in range(plaid.OVERSHOOT_FREE_LIMIT):
            self._ledger(plaid.OVERSHOOT_LEDGER_REASON,
                         sync_base.RELEASED_HOLD_DAYS + 1)
        self.assertTrue(plaid._overshoot_free(self.conn, self.tid))


if __name__ == "__main__":
    unittest.main()
