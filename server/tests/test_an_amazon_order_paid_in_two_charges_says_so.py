"""An Amazon order paid in more than one charge says so. The store keeps
one order record per payment, each carrying the WHOLE order's items, so
both charges of a two-shipment order read the same items; each one's
item summary adds "one of 2 charges for this order" so they do not look
like a duplicate. A refund of the same order is a different sign and is
not one of its charges."""

import datetime as dt
import unittest

from oikonome.web import data

from .util import add_txn, make_db, write_config

DAY = dt.date(2026, 3, 9)


def _order(conn, key, order_number, amount, txn_id, *, account="main",
           summary="Garden gloves · Seed tray"):
    """An order record (negative = a purchase) matched to `txn_id`."""
    conn.execute(
        "INSERT INTO amazon_orders (dedup_key, account, date, amount, "
        "order_number, is_refund) VALUES (%s, %s, %s, %s, %s, %s)",
        (key, account, DAY, amount, order_number, 1 if amount > 0 else 0))
    conn.execute("INSERT INTO amazon_matches (transaction_id, dedup_key) "
                 "VALUES (%s, %s)", (txn_id, key))
    conn.execute("INSERT INTO amazon_summaries (dedup_key, summary) "
                 "VALUES (%s, %s)", (key, summary))


class SplitOrderSummaryTests(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.a = add_txn(c, DAY, 34.0, "AMAZON.COM", account="card")
        self.b = add_txn(c, DAY + dt.timedelta(days=2), 21.0, "AMAZON.COM",
                         account="card")
        self.solo = add_txn(c, DAY, 15.0, "AMAZON.COM", account="card")
        self.back = add_txn(c, DAY + dt.timedelta(days=5), -21.0,
                            "AMAZON.COM", account="card")
        _order(c, "k-a", "111-0000001-0000001", -34.0, self.a)
        _order(c, "k-b", "111-0000001-0000001", -21.0, self.b)
        _order(c, "k-solo", "111-0000002-0000002", -15.0, self.solo,
               summary="Desk lamp")
        # a refund of the two-charge order: other sign, not one of its
        # charges, and itself the order's only refund
        _order(c, "k-back", "111-0000001-0000001", 21.0, self.back,
               summary="Seed tray")
        c.commit()

    def _summaries(self):
        rows = data.transactions_by_ids(
            self.conn, [self.a, self.b, self.solo, self.back])
        return {r["id"]: r["item_summary"] for r in rows}

    def test_each_charge_of_a_two_charge_order_says_so(self):
        got = self._summaries()
        for t in (self.a, self.b):
            self.assertEqual(got[t], "Garden gloves · Seed tray"
                                     " · one of 2 charges for this order")

    def test_a_one_charge_order_and_its_refund_read_unchanged(self):
        got = self._summaries()
        self.assertEqual(got[self.solo], "Desk lamp")
        self.assertEqual(got[self.back], "Seed tray")

    def test_the_month_and_the_search_read_the_same_words(self):
        import oikonome.web.app  # noqa: F401
        from oikonome.web import api_ledger
        for page in (api_ledger._transactions_payload(self.conn, y=2026, m=3),
                     api_ledger._transactions_payload(self.conn, q="amazon")):
            by = {r["id"]: r.get("item_summary") for r in page["rows"]}
            self.assertTrue(by[self.a].endswith(
                " · one of 2 charges for this order"), by[self.a])
            self.assertEqual(by[self.solo], "Desk lamp")

    def test_two_partial_refunds_of_a_one_charge_order_say_nothing(self):
        c = self.conn
        paid = add_txn(c, DAY, 50.0, "AMAZON.COM", account="card")
        back1 = add_txn(c, DAY + dt.timedelta(days=3), -10.0, "AMAZON.COM",
                        account="card")
        back2 = add_txn(c, DAY + dt.timedelta(days=6), -15.0, "AMAZON.COM",
                        account="card")
        _order(c, "k-p", "111-0000003-0000003", -50.0, paid,
               summary="Rain boots · Umbrella")
        _order(c, "k-r1", "111-0000003-0000003", 10.0, back1,
               summary="Umbrella")
        _order(c, "k-r2", "111-0000003-0000003", 15.0, back2,
               summary="Rain boots")
        c.commit()
        got = {r["id"]: r["item_summary"] for r in
               data.transactions_by_ids(c, [paid, back1, back2])}
        self.assertEqual(got, {paid: "Rain boots · Umbrella",
                               back1: "Umbrella", back2: "Rain boots"})

    def test_another_amazon_account_with_the_same_number_is_not_counted(self):
        other = add_txn(self.conn, DAY, 12.0, "AMAZON.COM", account="card")
        _order(self.conn, "k-x", "111-0000002-0000002", -12.0, other,
               account="second", summary="Notebook")
        self.conn.commit()
        rows = {r["id"]: r["item_summary"] for r in
                data.transactions_by_ids(self.conn, [self.solo, other])}
        self.assertEqual(rows[self.solo], "Desk lamp")
        self.assertEqual(rows[other], "Notebook")


if __name__ == "__main__":
    unittest.main()
