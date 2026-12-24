"""The Bills list reads the ledger's stored categories by an index, not by
reading every row.

Who a category-pool bill's money is for is decided by category rules, so
the Bills list reads which stored spellings of each pool's category the
ledger carries. A household has a few dozen distinct categories and tens
of thousands of rows; reading every live row to find those few dozen
grows with the ledger. An index on the category a row is filed under
(override, else the feed's) over live rows lets the list step from one
distinct category to the next, so the read grows with the number of
categories, not the number of rows.

Every name and figure here is invented.
"""
import unittest

from oikonome.db import tenancy
from oikonome.web import api_people

from .util import TEST_DB, _admin_dsn, make_db

INDEX = "transactions_live_category"
CATS = ["FOOD_AND_DRINK", "GENERAL_MERCHANDISE", "TRANSPORTATION",
        "Garden Supplies", "ENTERTAINMENT", "RENT_AND_UTILITIES"]
ROWS = 20_000


class TheStoredCategoriesAreReadByIndex(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        # many rows over a few categories, an override on some, a removed
        # row with a category nothing live carries, and rows with none
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name, "
            "category_primary, category_override, pending, removed, raw) "
            "SELECT 'bulk' || g, 'card', DATE '2026-01-01' + (g %% 300), "
            "10 + g %% 50, 'INVENTED SHOP ' || (g %% 40), "
            "(%s::text[])[1 + g %% 5], "
            "CASE WHEN g %% 97 = 0 THEN %s END, 0, 0, '{}' "
            "FROM generate_series(1, %s) g",
            (CATS[:5], CATS[5], ROWS))
        self.conn.execute(
            "INSERT INTO transactions (id, account_id, date, amount, name, "
            "category_primary, pending, removed, raw) VALUES "
            "('gone', 'card', '2026-02-02', 5, 'INVENTED GONE', "
            "'Retired Hobby', 0, 1, '{}'), "
            "('none', 'card', '2026-02-03', 5, 'INVENTED NONE', NULL, 0, 0, "
            "'{}')")
        self.conn.execute(
            "INSERT INTO transaction_splits (txn_id, line, category, amount) "
            "VALUES ('bulk7', 1, 'Pet Care', 4), ('bulk7', 2, 'FOOD_AND_DRINK', 3)")
        self.conn.commit()
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        try:
            admin.execute("ANALYZE transactions")
            admin.execute("ANALYZE transaction_splits")
            admin.commit()
        finally:
            admin.close()

    def test_the_read_steps_through_the_category_index(self):
        plan = "\n".join(r["QUERY PLAN"] for r in self.conn.execute(
            "EXPLAIN " + api_people._STORED_CATEGORIES).fetchall())
        self.assertIn(INDEX, plan)
        self.assertNotIn("Seq Scan on transactions", plan)

    def test_it_names_every_live_category_and_no_other(self):
        got = {r["c"] for r in self.conn.execute(
            api_people._STORED_CATEGORIES).fetchall()}
        want = {r["c"] for r in self.conn.execute(
            "SELECT COALESCE(t.category_override, t.category_primary) AS c "
            "FROM transactions t WHERE t.removed = 0 GROUP BY 1 "
            "UNION SELECT sp.category FROM transaction_splits sp "
            "JOIN transactions t ON t.id = sp.txn_id "
            "WHERE t.removed = 0").fetchall()} - {None}
        self.assertEqual(want, got - {None})
        self.assertIn("Pet Care", got)
        self.assertIn(CATS[5], got)
        self.assertNotIn("Retired Hobby", got)


if __name__ == "__main__":
    unittest.main()
