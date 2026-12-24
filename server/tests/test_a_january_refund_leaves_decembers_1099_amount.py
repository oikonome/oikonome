"""A 1099 reports one calendar year's payments to a payee. Money the payee
sent back comes off that amount only when it came back in the same year:
a January refund of a December payment did not change what was paid in
December's year, whether or not the two rows are linked as a
reimbursement. Taken off the earlier year, it can drop a contractor under
the line for a year they were paid in full."""
import datetime as dt
import unittest
import uuid

from oikonome.db import tenancy
from oikonome.engine import entities, selfemploy
from oikonome.web import data

from .util import _admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts

PAYEE = "ROWAN TILE WORK"


class YearEdgeVendorRefundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"yev-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,balance_current)"
            " VALUES ('biz','it1','Biz Checking','depository','checking',1000)")
        self.eid = entities.create_entity(
            self.conn, name="Example Works LLC", structure="sole_prop",
            business_start_date="2024-01-01")["id"]
        entities.assign_account(self.conn, "biz", self.eid)
        self.paid = self._txn(dt.date(2024, 12, 18), 900.0)

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _txn(self, day, amount):
        return add_txn(self.conn, day, amount, PAYEE, account="biz",
                       primary="GENERAL_SERVICES")

    def _amounts(self, year):
        return {v["merchant"]: v["paid"]
                for v in selfemploy.vendor_totals(self.conn, self.eid, year)}

    def test_a_linked_refund_in_the_next_year_leaves_the_payment_whole(self):
        back = self._txn(dt.date(2025, 1, 9), -350.0)
        self.assertEqual(self._amounts(2024), {PAYEE: 900.0})
        data.link_reimbursements(self.conn, self.paid, [back], partial=True)
        self.assertEqual(self._amounts(2024), {PAYEE: 900.0})
        self.assertEqual(self._amounts(2025), {})

    def test_a_full_pair_in_the_next_year_leaves_the_payment_whole(self):
        back = self._txn(dt.date(2025, 1, 9), -900.0)
        data.link_reimbursements(self.conn, self.paid, [back])
        self.assertEqual(self._amounts(2024), {PAYEE: 900.0})

    def test_a_linked_refund_in_the_same_year_comes_off(self):
        back = self._txn(dt.date(2024, 12, 30), -350.0)
        data.link_reimbursements(self.conn, self.paid, [back], partial=True)
        self.assertEqual(self._amounts(2024), {PAYEE: 550.0})


if __name__ == "__main__":
    unittest.main()
