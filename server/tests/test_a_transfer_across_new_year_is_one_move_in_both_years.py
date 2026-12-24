"""A year's books say the same thing about a row as all the years' books.

A transfer between two of the business's accounts that leaves on
December 31 and lands on January 2 is one internal move. Judged on one
year's rows alone each leg has lost the other, and the two years' packages
print it as the owner's money going out and coming in. The leg in the
other year decides the role and nothing else: it is in no list and no sum
of this one."""
import datetime as dt
import unittest
import uuid

from oikonome.db import tenancy
from oikonome.engine import books, entities

from .util import _admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts


class YearEdgeTransferTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.tid = str(tenancy.create_tenant(
            self.admin, f"yet-{uuid.uuid4().hex[:8]}"))
        self.conn = tenancy.tenant_connect(self.tid)
        seed_accounts(self.conn)
        self.eid = entities.create_entity(
            self.conn, name="Example Works LLC", structure="sole_prop",
            business_start_date="2023-01-01")["id"]
        for aid in ("bchk", "bsav"):
            self.conn.execute(
                "INSERT INTO accounts (id,item_id,name,type,subtype,"
                "balance_current) VALUES (%s,'it1',%s,'depository',"
                "'checking',100)", (aid, aid))
            entities.assign_account(self.conn, aid, self.eid)

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _move(self, day, amount, account):
        return add_txn(
            self.conn, day, amount, "ONLINE TRANSFER", account=account,
            primary="TRANSFER_OUT" if amount > 0 else "TRANSFER_IN")

    def _roles(self, year=None):
        return {t["id"]: t["role"] for t in
                books.entity_transactions(self.conn, self.eid, year)}

    def test_both_years_call_it_a_transfer_between_accounts(self):
        out = self._move(dt.date(2024, 12, 31), 640.0, "bchk")
        back = self._move(dt.date(2025, 1, 2), -640.0, "bsav")
        self.assertEqual(self._roles(2024), {out: "internal"})
        self.assertEqual(self._roles(2025), {back: "internal"})
        for y in (2024, 2025):
            row = books.entity_transactions(self.conn, self.eid, y)[0]
            self.assertEqual(row["ledger_line"],
                             "Transfer between business accounts")
            p = books.pnl(self.conn, self.eid, y)
            self.assertEqual((p["revenue"], p["operating_expenses"]), (0, 0))

    def test_a_leg_another_transfer_takes_first_is_taken_in_the_year_too(self):
        """Three legs around the new year: the year agrees with the whole
        history about which two are the pair, however far past the edge
        the third one lies."""
        first = self._move(dt.date(2024, 12, 31), 640.0, "bchk")
        self._move(dt.date(2025, 1, 3), -640.0, "bsav")
        self._move(dt.date(2025, 1, 7), 640.0, "bchk")
        whole = self._roles()
        self.assertEqual(self._roles(2024), {first: whole[first]})
        self.assertEqual(self._roles(2025),
                         {k: v for k, v in whole.items() if k != first})

    def test_a_transfer_with_no_other_leg_is_still_the_owners(self):
        out = self._move(dt.date(2024, 12, 31), 640.0, "bchk")
        self._move(dt.date(2025, 1, 9), -640.0, "bsav")
        self.assertEqual(self._roles(2024), {out: "owner_out"})


if __name__ == "__main__":
    unittest.main()
