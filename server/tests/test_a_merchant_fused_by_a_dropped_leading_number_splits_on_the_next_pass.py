"""Two businesses an older clean fused by dropping their leading number come
apart on the next nightly pass, without re-filing a single charge.

An older clean read "2ND STREET CAFE" and "4TH STREET CAFE" as one merchant
"Street Cafe", and the household taught that merchant a category, named it
on a bill and wrote notes on its charges. The clean now keeps the number,
so the nightly re-derive moves each line's rows to its own merchant. Each
part must keep everything the fused merchant carried: the person's category
rule (or the other part's charges would be filed differently from last
month), the bill (or half its payments stop matching), the notes (they
belong to the rows). Every moved line is journalled, so the Merchants page
can undo the split.

What a person decided is never recomputed: two lines the household renamed
together by hand stay together, and the next charge of either keeps
following that name.

Every name and figure here is invented.
"""
import unittest

from oikonome.engine import bills, budget, merchant_dedup, merchant_identity

from .util import add_txn, make_db

A_RAW = "2ND STREET CAFE"
B_RAW = "4TH STREET CAFE #12"
OLD = "Street Cafe"
A = "2nd Street Cafe"
B = "4th Street Cafe"
KEPT_RAWS = ("1ST CHOICE AUTO", "2ND CHOICE AUTO")
KEPT = "Choice Auto Group"


class FusedByALeadingNumberTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        rows = ((A_RAW, "a1", 18.0), (A_RAW, "a2", 22.0),
                (B_RAW, "b1", 31.0), (KEPT_RAWS[0], "k1", 140.0),
                (KEPT_RAWS[1], "k2", 260.0))
        for i, (raw, tid, amt) in enumerate(rows):
            add_txn(self.conn, f"2026-07-{i + 10}", amt, raw,
                    primary="FOOD_AND_DRINK", txn_id=tid)
        # the older clean's answers, and a person's rename of two lines
        for raw in (A_RAW, B_RAW):
            self._map(raw, OLD, "layer1")
        for raw in KEPT_RAWS:
            self._map(raw, KEPT, "manual")
        merchant_identity.resolve(self.conn)
        self.old = self._id(OLD)
        self.conn.execute(
            "INSERT INTO merchant_categories (merchant, category_primary, "
            "source) VALUES (%s,'ENTERTAINMENT','user')", (OLD,))
        bills.save_bill(self.conn, payee="Coffee club", amount=40,
                        frequency="monthly", merchants=[OLD])
        self.conn.execute(
            "INSERT INTO transaction_notes (txn_id, note) VALUES "
            "('b1', 'team breakfast')")
        self.filed = self._filed()

    def tearDown(self):
        self.conn.close()

    def _map(self, raw, canon, method):
        self.conn.execute(
            "INSERT INTO merchant_canonical (raw_merchant, canonical, method) "
            "VALUES (%s,%s,%s)", (raw, canon, method))

    def _id(self, name):
        row = self.conn.execute(
            "SELECT id::text AS id FROM merchants WHERE name = %s "
            "AND merged_into IS NULL", (name,)).fetchone()
        return row and row["id"]

    def _merchant_of(self, tid):
        return self.conn.execute(
            "SELECT m.name FROM transactions t JOIN merchants m "
            "ON m.id = t.merchant_id WHERE t.id = %s",
            (tid,)).fetchone()["name"]

    def _filed(self):
        return {r["id"]: (r["category_primary"], r["category_override"])
                for r in self.conn.execute(
                    "SELECT id, category_primary, category_override "
                    "FROM transactions").fetchall()}

    def _rule(self, name):
        return self.conn.execute(
            "SELECT category_primary, source FROM merchant_categories "
            "WHERE merchant = %s", (name,)).fetchone()

    def _bill_ids(self):
        row = self.conn.execute(
            "SELECT payee, raw FROM bills WHERE payee = 'Coffee club'"
        ).fetchone()
        return set(budget.bill_merchant_ids(self.conn, [row])["Coffee club"])

    def test_the_fused_merchant_splits_into_its_two_businesses(self):
        merchant_dedup.apply(self.conn)
        self.assertEqual({self._merchant_of(t) for t in ("a1", "a2")}, {A})
        self.assertEqual(self._merchant_of("b1"), B)
        self.assertIsNone(self._id(OLD))
        self.assertEqual(merchant_dedup.apply(self.conn), 0)

    def test_both_parts_keep_the_rule_the_bill_and_the_notes(self):
        merchant_dedup.apply(self.conn)
        for name in (A, B):
            self.assertEqual(self._rule(name),
                             {"category_primary": "ENTERTAINMENT",
                              "source": "user"})
        self.assertEqual(self._bill_ids(), {self._id(A), self._id(B)})
        self.assertEqual(self.conn.execute(
            "SELECT note FROM transaction_notes WHERE txn_id = 'b1'"
        ).fetchone()["note"], "team breakfast")

    def test_no_charge_is_filed_differently(self):
        merchant_dedup.apply(self.conn)
        self.assertEqual(self._filed(), self.filed)

    def test_each_moved_line_is_journalled_and_undoing_rejoins_them(self):
        merchant_dedup.apply(self.conn)
        moved = self.conn.execute(
            "SELECT id, raw_merchant, from_canonical, to_canonical "
            "FROM merchant_renames ORDER BY id").fetchall()
        self.assertEqual({(r["raw_merchant"], r["from_canonical"],
                           r["to_canonical"]) for r in moved},
                         {(A_RAW, OLD, A), (B_RAW, OLD, B)})
        for r in moved:
            with self.conn.transaction():
                merchant_dedup.undo(self.conn, r["id"])
        merchant_identity.resolve(self.conn)
        self.assertEqual({self._merchant_of(t) for t in ("a1", "a2", "b1")},
                         {OLD})
        self.assertEqual(self._rule(OLD), {"category_primary": "ENTERTAINMENT",
                                           "source": "user"})
        self.assertEqual(self._filed(), self.filed)

    def test_a_persons_rename_of_both_lines_stays_one_merchant(self):
        merchant_dedup.apply(self.conn)
        self.assertEqual({self._merchant_of(t) for t in ("k1", "k2")},
                         {KEPT})
        # the next charge of either line keeps following the person's name
        add_txn(self.conn, "2026-08-02", 90.0, "2ND CHOICE AUTO #7",
                primary="FOOD_AND_DRINK", txn_id="k3")
        merchant_dedup.apply(self.conn)
        merchant_identity.resolve(self.conn)
        self.assertEqual(self._merchant_of("k3"), KEPT)


if __name__ == "__main__":
    unittest.main()
