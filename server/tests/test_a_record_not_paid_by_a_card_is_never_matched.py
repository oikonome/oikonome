"""A store record paid from a store balance, with points or with rewards
is money no bank feed ever carries. Matched by its cents alone it would
take an unrelated card charge and show another purchase's items on it, so
such a record takes no part in matching, in the exact pass or the split
pass. Records paid by a card, and records that do not say how they were
paid, match as they always have (specs/store-orders-by-order.md, "Records
not paid by a card").
"""
import unittest

from oikonome.engine import amazon_match, costco_match, store_match
from oikonome.engine.compat import as_date

from .util import add_txn, make_db

NOT_CARD = sorted(store_match.NOT_ON_A_CARD)


def add_order(conn, key, day, amount, category, method="", is_refund=0):
    conn.execute(
        """INSERT INTO amazon_orders (dedup_key, account, date, amount, payee,
               category, is_refund, payment_method)
           VALUES (%s, 'main', %s, %s, 'Amazon', %s, %s, %s)""",
        (key, as_date(day), amount, category, is_refund, method))


def add_receipt(conn, key, day, amount, category, method="", rtype="online"):
    conn.execute(
        """INSERT INTO costco_receipts (dedup_key, account, date, amount,
               receipt_type, category, summary, is_refund, payment_method)
           VALUES (%s, 'main', %s, %s, %s, %s, '', 0, %s)""",
        (key, as_date(day), amount, rtype, category, method))


def cells(conn, txn_id):
    return conn.execute(
        "SELECT category_override AS o, override_source AS s "
        "FROM transactions WHERE id = %s", (txn_id,)).fetchone()


def order_of(conn, txn_id):
    r = conn.execute("SELECT dedup_key FROM amazon_matches "
                     "WHERE transaction_id = %s", (txn_id,)).fetchone()
    return r["dedup_key"] if r else None


class RecordsNotPaidByACardTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def test_the_named_values(self):
        self.assertIn("Gift card", store_match.NOT_ON_A_CARD)
        self.assertEqual(len(NOT_CARD), 5)

    def test_a_gift_card_record_does_not_take_a_card_charge_of_equal_cents(self):
        """A record paid from a balance is never matched to a bank charge.
        Matched, the charge would show an unrelated purchase's items."""
        for n, method in enumerate(NOT_CARD):
            add_order(self.conn, f"g{n}", "2025-07-08", -31.40 - n,
                      "Apparel", method)
            t = add_txn(self.conn, "2025-07-09", 31.40 + n, "AMZN Mktp US")
            amazon_match.run_match(self.conn)
            self.assertIsNone(order_of(self.conn, t), method)
            self.assertEqual(cells(self.conn, t)["o"], "Amazon - Unmatched",
                             method)
        # a refund to a balance never reaches the bank either
        add_order(self.conn, "gr", "2025-07-08", 14.0, "Refunds",
                  "Gift card", is_refund=1)
        r = add_txn(self.conn, "2025-07-09", -14.0, "AMZN Mktp US")
        amazon_match.run_match(self.conn)
        self.assertIsNone(order_of(self.conn, r))

    def test_an_existing_match_of_such_a_record_is_released_and_the_charge_reads_unmatched(self):
        """A match made before the rule does not outlive the next run: the
        charge goes back to "no record", and the category parts the match
        gave it go with the match."""
        add_order(self.conn, "g1", "2025-07-08", -52.0, "Apparel", "Gift card")
        t = add_txn(self.conn, "2025-07-09", 52.0, "AMZN Mktp US")
        self.conn.execute(
            "INSERT INTO amazon_matches (transaction_id, dedup_key) "
            "VALUES (%s, 'g1')", (t,))
        self.conn.execute(
            "UPDATE transactions SET category_override = 'Amazon - Apparel', "
            "override_source = 'amazon' WHERE id = %s", (t,))
        for line, (cat, amt) in enumerate(
                (("Amazon - Apparel", 40.0), ("Amazon - Toys", 12.0)), 1):
            self.conn.execute(
                "INSERT INTO transaction_splits (txn_id, line, category, "
                "amount, source) VALUES (%s, %s, %s, %s, 'amazon')",
                (t, line, cat, amt))
        res = amazon_match.run_match(self.conn)
        self.assertEqual(res["matched"], 0)
        self.assertIsNone(order_of(self.conn, t))
        c = cells(self.conn, t)
        self.assertEqual((c["o"], c["s"]), ("Amazon - Unmatched", "amazon"))
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM transaction_splits WHERE txn_id = %s",
            (t,)).fetchone()["n"], 0)
        # the record itself is untouched
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM amazon_orders").fetchone()["n"], 1)

    def test_a_pinned_charge_keeps_its_pin_when_the_match_is_released(self):
        add_order(self.conn, "g1", "2025-07-08", -52.0, "Apparel", "Gift card")
        t = add_txn(self.conn, "2025-07-09", 52.0, "AMZN Mktp US")
        self.conn.execute(
            "INSERT INTO manual_categories (transaction_id, category) "
            "VALUES (%s, 'Office')", (t,))
        amazon_match.run_match(self.conn)
        c = cells(self.conn, t)
        self.assertEqual((c["o"], c["s"]), ("Office", "user"))

    def test_the_charge_goes_to_a_card_record_when_one_fits(self):
        """With the balance record out of the way the card's own record
        takes the charge, even when the balance record is nearer in date."""
        add_order(self.conn, "gift", "2025-07-09", -27.0, "Apparel",
                  "Gift card")
        add_order(self.conn, "card", "2025-07-06", -27.0, "Tools",
                  "Visa - 1234")
        t = add_txn(self.conn, "2025-07-09", 27.0, "AMZN Mktp US")
        amazon_match.run_match(self.conn)
        self.assertEqual(order_of(self.conn, t), "card")
        self.assertEqual(cells(self.conn, t)["o"], "Amazon - Tools")

    def test_card_records_and_digitless_methods_match_as_before(self):
        """Only the exact named values are left out. A card, a card type
        without digits, no method, an unknown method, and a method that
        names a balance AND a card (part of it is on the card) all match."""
        methods = ("Visa - 1234", "Visa ****1234", "Visa", "", "unknown",
                   "Not Available", "gift card", "Gift card ",
                   "Gift card and Visa - 1234")
        for n, method in enumerate(methods):
            add_order(self.conn, f"c{n}", "2025-07-08", -61.0 - n, "Tools",
                      method)
            t = add_txn(self.conn, "2025-07-09", 61.0 + n, "AMZN Mktp US")
            amazon_match.run_match(self.conn)
            self.assertEqual(order_of(self.conn, t), f"c{n}", method)

    def test_a_non_card_record_takes_no_part_in_a_split_match(self):
        """The split pass sums several charges to one record; a balance
        record must not be explained by card charges that way either."""
        add_receipt(self.conn, "o1", "2025-07-01", -140.0, "Home",
                    "Gift card")
        a = add_txn(self.conn, "2025-07-03", 60.0, "COSTCO.COM")
        b = add_txn(self.conn, "2025-07-09", 80.0, "COSTCO.COM")
        res = costco_match.run_match(self.conn)
        self.assertEqual(res["matched"], 0)
        self.assertIsNone(cells(self.conn, a)["o"])
        self.assertIsNone(cells(self.conn, b)["o"])
        # the same record on a card is matched by its two charges
        self.conn.execute("UPDATE costco_receipts SET payment_method = "
                          "'Visa - 1234' WHERE dedup_key = 'o1'")
        res = costco_match.run_match(self.conn)
        self.assertEqual(res["matched"], 2)


if __name__ == "__main__":
    unittest.main()
