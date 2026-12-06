"""A business cost nobody has classified is marked on its row, so the
Books list and the Overview's "N unclassified transactions" agree: the
row still counts in the bucket the books default it to, but it says the
bucket was not chosen (specs/business-books.md, "What a row is")."""
import datetime as dt
import unittest
import uuid

from oikonome.db import tenancy
from oikonome.engine import books, entities

from .util import _admin_dsn, _ensure_db, TEST_DB, add_txn, seed_accounts

DAY = dt.date(2026, 4, 7)


class AnUndecidedRowSaysSoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.conn = tenancy.tenant_connect(str(tenancy.create_tenant(
            self.admin, f"und-{uuid.uuid4().hex[:8]}")))
        seed_accounts(self.conn)
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('bchk','it1','Ops Checking',"
            "'depository','checking',0)")
        self.ent = entities.create_entity(
            self.conn, name="Example Works LLC",
            structure="single_member_llc",
            business_start_date="2026-01-01")["id"]
        entities.assign_account(self.conn, "bchk", self.ent)

    def tearDown(self):
        self.conn.close()
        self.admin.close()

    def _cost(self, name, amount=40.0, primary="GENERAL_SERVICES"):
        return add_txn(self.conn, DAY, amount, name, account="bchk",
                       primary=primary)

    def test_the_rows_marked_are_the_rows_the_overview_counts(self):
        none = self._cost("Example Hosting")
        lined = self._cost("Example Mail")
        books.classify(self.conn, lined, "operating",
                       sched_c_line="Office expense")
        no_line = self._cost("Example Phone")
        books.classify(self.conn, no_line, "operating")
        startup = self._cost("Example Counsel")
        books.classify(self.conn, startup, "startup_195")
        self._cost("To savings", 25.0, "TRANSFER_OUT")
        add_txn(self.conn, DAY, -90.0, "Example Client", account="bchk",
                primary="INCOME")
        rows = {t["id"]: t for t in
                books.entity_transactions(self.conn, self.ent)}
        marked = {i for i, t in rows.items() if t["undecided"]}
        self.assertEqual(marked, {none, no_line})
        self.assertEqual(len(marked),
                         books.unclassified_count(self.conn, self.ent))
        # the books still count it where they always did
        self.assertEqual((rows[none]["bucket"],
                          rows[none]["effective_bucket"]),
                         (None, "operating"))
        books.classify(self.conn, none, "operating",
                       sched_c_line="Office expense")
        rows = books.entity_transactions(self.conn, self.ent)
        self.assertEqual(sum(t["undecided"] for t in rows),
                         books.unclassified_count(self.conn, self.ent))
        self.assertEqual(books.unclassified_count(self.conn, self.ent), 1)


if __name__ == "__main__":
    unittest.main()
